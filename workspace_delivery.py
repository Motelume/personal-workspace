"""Publish and check versioned local files without executing project code."""
from contextlib import ExitStack, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import ntpath
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import tempfile
from workspace_common import DIRECTORY_MARKER, decode_json, timestamp, validate_slug
from workspace_decisions import compact, normalized_key, one_line, parse_decisions


SCHEMA = "personal-workspace.delivery/1"
CONTROL_FILES = {"manifest.json", "receipt.json"}
_READ_CURRENT_DECISIONS = object()


class VersionExistsError(ValueError):
    """A local version of this name is already reserved on disk."""


def parts(value):
    if not isinstance(value, str) or not value or PureWindowsPath(value).anchor:
        raise ValueError(f"请使用项目内的相对路径：{value}")
    pieces = value.replace("\\", "/").split("/")
    for piece in pieces:
        reserved = ntpath.isreserved(piece) if hasattr(ntpath, "isreserved") else PureWindowsPath(piece).is_reserved()
        if (piece in ("", ".", "..") or piece.endswith((" ", ".")) or reserved
                or any(c in '<>:"|?*' or ord(c) < 32 for c in piece)):
            raise ValueError(f"文件或目录名称无效：{value}")
    return pieces


def reject_link(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if (stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 1024
            or (stat.S_ISREG(st.st_mode) and st.st_nlink > 1)):
        raise ValueError(f"路径含链接，请使用项目内独立的普通文件或目录：{path.name}")


def project_root(project):
    root = Path(os.path.abspath(project))
    for directory in reversed((root, *root.parents)):
        reject_link(directory)
    if not root.is_dir():
        raise ValueError(f"找不到项目目录：{root}")
    return root


def local_path(root, relative):
    path = root
    pieces = parts(relative)
    for piece in pieces:
        path = path / piece
        reject_link(path)
    resolved, parent = path.resolve(), root.resolve()
    if not resolved.is_relative_to(parent):
        raise ValueError(f"路径超出项目范围：{relative}")
    if resolved.relative_to(parent).as_posix().casefold() != "/".join(pieces).casefold():
        raise ValueError(f"请使用项目内的完整文件名：{relative}")
    return path


def material_path(relative):
    segments = parts(relative)
    if any(p.startswith(".") for p in segments) or segments[0].casefold() == "deliverables":
        raise ValueError(f"依据应选自 materials/ 或项目内的方法文件：{relative}")
    return "/".join(segments)


def selected_paths(entries, *, work):
    if not isinstance(entries, list) or not entries:
        raise ValueError("请选择至少一份 work/ 中的成果。" if work else "请至少登记一份材料或方法文件。")
    result = []
    seen = set()
    for value in entries:
        path = "/".join(parts(value)) if work else material_path(value)
        if work:
            pieces = path.split("/")
            if len(pieces) < 2 or pieces[0].casefold() != "work":
                raise ValueError(f"待交付文件须放在 work/ 中：{path}")
            if pieces[1].casefold() in CONTROL_FILES:
                raise ValueError(f"这个名称预留给交付清单，请修改草稿名称：{path}")
        if path.casefold() in seen:
            raise ValueError(f"同一文件重复登记：{path}")
        seen.add(path.casefold())
        result.append(path)
    return result


def windows_handle(path, directory):
    """Pin a directory against renames, or a regular input against writes."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel.CreateFileW.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetFileInformationByHandleEx.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    access, sharing = (0x81, 3) if directory else (0x80000000, 1)
    flags = 0x00200000 | (0x02000000 if directory else 0)
    handle = kernel.CreateFileW(str(path), access, sharing, None, 3, flags, None)
    if handle == ctypes.c_void_p(-1).value:
        raise OSError(f"无法读取或锁定 {path.name}，请检查文件是否存在，并关闭正在写入的程序。")
    info = (wintypes.DWORD * 2)()
    if (not kernel.GetFileInformationByHandleEx(handle, 9, ctypes.byref(info), ctypes.sizeof(info))
            or info[0] & 1024 or bool(info[0] & 16) != directory):
        kernel.CloseHandle(handle)
        raise ValueError(f"路径类型发生变化或是重解析点：{path.name}")
    return kernel, handle


def pin_directories(stack, pinned, root, end):
    if os.name != "nt":
        return
    path = root
    for segment in ("", *end.relative_to(root).parts):
        path = path / segment
        if path not in pinned:
            kernel, handle = windows_handle(path, True)
            stack.callback(kernel.CloseHandle, handle)
            pinned.add(path)


def open_input(stack, pinned, root, relative):
    path = local_path(root, relative)
    if not path.is_file():
        raise ValueError(f"缺少文件 {relative}。请放回该文件，或改用实际存在的项目相对路径。")
    pin_directories(stack, pinned, root, path.parent)
    if os.name == "nt":
        import msvcrt
        kernel, handle = windows_handle(path, False)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY | os.O_NOINHERIT)
        except BaseException:
            kernel.CloseHandle(handle)
            raise
    else:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    stream = stack.enter_context(os.fdopen(fd, "rb"))
    info = os.fstat(stream.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise ValueError(f"请提供独立的普通文件：{relative}")
    return stream


def fingerprint(stream, copy_to=None):
    stream.seek(0)
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
        if copy_to is not None:
            copy_to.write(chunk)
    return digest.hexdigest()


def state_of(info):
    # Windows path and handle stat can expose different ctime semantics.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def read_decision_snapshot(stack, pinned, root):
    if not local_path(root, "HANDOFF.md").is_file():
        return None
    stream = open_input(stack, pinned, root, "HANDOFF.md")
    try:
        note = stream.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        return None
    return parse_decisions(note).snapshot()


def verification_decisions(project):
    """Read today's effective decisions independently of the files being verified."""
    try:
        root = project_root(project)
        with ExitStack() as stack:
            return read_decision_snapshot(stack, set(), root)
    except (OSError, ValueError):
        return None


def commit_version(stage, destination):
    # Unlike the POSIX default rename, these calls never replace even an empty directory.
    if os.name == "nt":
        os.rename(stage, destination)
        return
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    src, dst = os.fsencode(stage), os.fsencode(destination)
    if sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rc = libc.renameat2(-100, src, -100, dst, 1)  # RENAME_NOREPLACE
    elif sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rc = libc.renamex_np(src, dst, 4)  # RENAME_EXCL
    else:
        raise OSError("当前系统未提供可验证的不覆盖目录提交操作，请在受支持的本机文件系统交付。")
    if rc:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(destination))


@contextmanager
def publication_metadata(root, registered, guard):
    """Pin the two metadata files for a short read, and through the final rename."""
    with guard(), ExitStack() as stack:
        pinned = set()
        decisions = read_decision_snapshot(stack, pinned, root)
        sources = None
        if registered:
            from workspace_sources import registered_sources

            config = open_input(stack, pinned, root, "project.json")
            sources = registered_sources(root, raw=config.read())
        yield decisions, sources


def publish(project: Path, name: str, files: list[str], sources: list[str] | None, check: str, note: str, *,
            registered=False, metadata_guard=nullcontext) -> Path:
    """Seal one version. Recheck its project metadata after the unguarded file copy."""
    root = project_root(project)
    destination = local_path(root, "deliverables/" + validate_slug(name))
    files = selected_paths(files, work=True)
    if any(path.casefold() == f"work/{DIRECTORY_MARKER}" for path in files):
        raise ValueError(f"{DIRECTORY_MARKER} 用于在 Git 中保留空目录，请选择要交付的工作文件。")
    if registered and sources:
        raise ValueError("请在登记的全部有效依据与显式来源中选择一种交付方式。")
    if not isinstance(check, str) or not check.strip():
        raise ValueError("请用 --check 写明实际核对的内容与结果。")
    if not isinstance(note, str):
        raise ValueError("交付说明应为文字。")
    receipts, outputs, opened = [], [], {}
    with ExitStack() as stack:
        pinned = set()
        pin_directories(stack, pinned, root, root)
        with publication_metadata(root, registered, metadata_guard) as (decisions, initial_sources):
            if destination.exists():
                raise VersionExistsError(f"版本 {name} 已存在，请使用新的版本名。")
            sources = selected_paths(initial_sources if registered else sources, work=False)
        # Use the disk's spelling when the caller mixed case on Windows.
        if os.name == "nt":
            canonical = root.resolve()
            files = [local_path(root, p).resolve().relative_to(canonical).as_posix() for p in files]
            sources = [local_path(root, p).resolve().relative_to(canonical).as_posix() for p in sources]
        destination.parent.mkdir(exist_ok=True)
        pin_directories(stack, pinned, root, destination.parent)
        for relative in dict.fromkeys(sources + files):
            stream = open_input(stack, pinned, root, relative)
            opened[relative] = (stream, state_of(os.fstat(stream.fileno())))
        # The final path appears only after every file and the manifest are complete.
        with tempfile.TemporaryDirectory(prefix=".pending-", dir=destination.parent) as temporary:
            stage = Path(temporary) / "version"
            stage.mkdir()
            for relative in sources:
                role = "material" if relative.split("/")[0].casefold() == "materials" else "method"
                receipts.append({"path": relative, "role": role, "sha256": fingerprint(opened[relative][0])})
            for relative in files:
                name_in_version = relative.split("/", 1)[1]
                target = stage / name_in_version
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as sink:
                    digest = fingerprint(opened[relative][0], sink)
                    sink.flush()
                    os.fsync(sink.fileno())
                with target.open("rb") as copied:
                    if fingerprint(copied) != digest:
                        raise ValueError(f"交付副本校验失败：{relative}")
                outputs.append({"path": name_in_version, "work_path": relative, "sha256": digest})
            payload = {"schema": SCHEMA, "version": name,
                       "created_at": timestamp(precise=True),
                       "method": "从 work/ 复制所选文件，逐份核对副本的 SHA-256。",
                       "sources": receipts, "outputs": outputs, "check": check.strip(), "note": note.strip()}
            if decisions is not None:
                payload["decision_snapshot"] = decisions
            with (stage / "manifest.json").open("x", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            expected = {r["path"]: r["sha256"] for r in receipts}
            expected.update({r["work_path"]: r["sha256"] for r in outputs})
            if os.name != "nt":
                for relative, (stream, _) in opened.items():
                    if fingerprint(stream) != expected[relative]:
                        raise ValueError(f"交付期间文件发生变化：{relative}。请核对后重新交付。")
            with publication_metadata(root, registered, metadata_guard) as (current_decisions, current_sources):
                if current_sources != initial_sources:
                    raise ValueError("交付期间有效登记依据发生变化。请核对当前材料和方法后重试。")
                if current_decisions != decisions:
                    raise ValueError("交付期间有效约定发生变化。请核对 HANDOFF.md 后重新交付。")
                for relative, (_, before) in opened.items():
                    if state_of(local_path(root, relative).stat()) != before:
                        raise ValueError(f"交付期间文件发生变化：{relative}。请核对后重新交付。")
                try:
                    commit_version(stage, destination)
                except FileExistsError as exc:
                    raise VersionExistsError(f"版本 {name} 已存在，请使用新的版本名。") from exc
    return destination


def checked_entry(row):
    if not isinstance(row, dict) or not isinstance(row.get("sha256"), str) or not re.fullmatch("[0-9a-f]{64}", row["sha256"]):
        raise ValueError("清单缺少有效的 SHA-256，请核对保存时的原清单。")
    relative = "/".join(parts(row.get("path")))
    return {**row, "path": relative}


def read_receipt(stream, filename):
    try:
        return decode_json(stream.read())
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{filename} 不是完整有效的 UTF-8 JSON。{exc}") from None


def unpack_receipt(data, filename, name):
    if not isinstance(data, dict) or not isinstance(data.get("created_at"), str):
        raise ValueError("交付凭据缺少日期或格式无效。")
    try:
        if datetime.fromisoformat(data["created_at"]).utcoffset() is None:
            raise ValueError()
    except ValueError:
        raise ValueError("交付时间缺少有效日期或时区，请核对保存时的凭据。") from None
    decisions = None
    if filename == "manifest.json":
        if (data.get("schema") != SCHEMA or data.get("version") != name
                or not isinstance(data.get("method"), str) or not data["method"].strip()
                or not isinstance(data.get("note"), str)
                or not isinstance(data.get("check"), str) or not data["check"].strip()):
            raise ValueError("交付清单版本、名称或核验说明无效。")
        sources, outputs = data.get("sources"), data.get("outputs")
        history = "交付时登记的核验说明：" + data["check"]
        if "decision_snapshot" in data:
            decisions = data["decision_snapshot"]
            if not isinstance(decisions, dict):
                raise ValueError("清单中的具名约定格式无效，请核对保存时的原清单。")
            for key, value in decisions.items():
                if normalized_key(key) != key or one_line(value, required=True) != value:
                    raise ValueError("清单中的具名约定格式无效，请核对保存时的原清单。")
    else:
        if (data.get("schema") != 1 or not isinstance(data.get("inputs"), list)
                or not isinstance(data.get("program"), dict) or not isinstance(data.get("outputs"), dict)
                or not isinstance(data.get("method"), str) or not isinstance(data.get("checks"), dict)):
            raise ValueError("分析项目的 receipt.json 格式无效。")
        if not all(isinstance(entry, dict) for entry in data["inputs"]):
            raise ValueError("分析输入凭据格式无效。")
        sources = [{**entry, "role":"material"} for entry in data["inputs"]]
        sources.append({**data["program"], "role":"method"})
        outputs = [{"path": key, "sha256": value} for key, value in data["outputs"].items()]
        history = "分析运行登记的方法：" + data["method"] + "。当时登记的检查：" + json.dumps(data["checks"], ensure_ascii=False)
    if not all(isinstance(rows, list) and rows for rows in (sources, outputs)):
        raise ValueError("交付清单缺少依据或成果文件。")
    sources = [checked_entry(r) for r in sources]
    outputs = [checked_entry(r) for r in outputs]
    selected_paths([r["path"] for r in sources], work=False)
    mapped = ["work/" + r["path"] for r in outputs]
    selected_paths(mapped, work=True)
    if filename == "manifest.json":
        for row in sources:
            expected_role = "material" if row["path"].split("/")[0].casefold() == "materials" else "method"
            if row.get("role") != expected_role:
                raise ValueError(f"依据类别与位置不符：{row['path']}")
        for row, expected in zip(outputs, mapped):
            if "/".join(parts(row.get("work_path"))).casefold() != expected.casefold():
                raise ValueError(f"成果与 work/ 的对应关系无效：{row['path']}")
    return sources, outputs, history, decisions


def list_archive(folder):
    result = set()
    def unreadable(exc):
        raise exc
    for directory, directories, files in os.walk(folder, followlinks=False, onerror=unreadable):
        for name in directories + files:
            path = Path(directory) / name
            reject_link(path)
        for name in files:
            result.add((Path(directory) / name).relative_to(folder).as_posix())
    return result


@dataclass
class MaterialComparison:
    registered_count: int
    missing: list[str]
    replaced: list[str]
    unregistered: list[str]

    @property
    def matches(self):
        return self.registered_count > 0 and not (self.missing or self.replaced or self.unregistered)

    def summary(self):
        labels = []
        if not self.registered_count:
            labels.append("暂无登记材料")
        if self.missing:
            labels.append(f"未列入部分现行登记材料 {len(self.missing)} 份")
        if self.replaced:
            labels.append(f"引用已替换材料 {len(self.replaced)} 份")
        if self.unregistered:
            labels.append(f"另引未登记材料 {len(self.unregistered)} 份")
        return "，".join(labels) or "登记材料相符"


def compare_materials(sources, registered_inputs, replacements):
    """Compare complete paths from this receipt and this registration snapshot."""
    from workspace_sources import replacement_chain

    names = [row["path"] for row in sources if row["role"] == "material"]
    recorded = {Path(name) for name in names}
    registered = {Path(name.replace("\\", "/")): name for name in registered_inputs}
    missing = [name for path, name in registered.items() if path not in recorded]
    replaced, unregistered = [], []
    for name in names:
        chain = replacement_chain(name, replacements)
        if chain:
            replaced.append(" → ".join(chain))
        elif Path(name) not in registered:
            unregistered.append(name)
    return MaterialComparison(len(registered), missing, replaced, unregistered)


def material_scope_notes(version, sources, registered_inputs, *, replacements=None, limit=None):
    comparison = compare_materials(sources, registered_inputs, replacements)
    return material_notes(version, comparison, limit=limit)


def receipt_methods(sources):
    return tuple(row["path"] for row in sources if row["role"] == "method")


def method_scope_notes(version, methods, registered_methods, *, limit=None):
    """Describe the receipt's method selection without judging other project methods."""
    recorded = {Path(name) for name in methods}
    others = [name for name in registered_methods if Path(name.replace("\\", "/")) not in recorded]
    if not methods and not others:
        return []
    lines = [] if methods else [f"{version} 凭据未列方法文件。"]
    for label, paths in ((f"{version} 凭据列明的方法", methods),
                         (f"项目另有登记方法，{version} 凭据未列入", others)):
        if paths:
            shown = paths[:limit]
            suffix = f"（共 {len(paths)} 份，完整清单见该版核验结果）" if len(shown) < len(paths) else ""
            lines.append(label + "　" + "、".join(shown) + suffix)
    return lines


def material_notes(version, comparison, *, limit=None):
    missing = comparison.missing
    notes = []
    if missing:
        shown = missing[-limit:] if limit else missing
        notes.append(f"未列入 {version} 凭据的登记材料　" + "、".join(shown))
        if len(shown) < len(missing):
            notes.append(f"共 {len(missing)} 份，上方列出登记顺序靠后的 {len(shown)} 份。该版核验命令会列出完整清单。")
        notes.append("引用该版结论前，请判断这些材料是否影响本次任务。若相关，先按当前有效约定复核，再引用结果。")
    chains = comparison.replaced
    if chains:
        notes.append(f"{version} 引用了后来被替换的材料，历史指纹仍按该版的原件核对。")
        notes.extend("  " + chain for chain in chains[:limit])
        if limit and len(chains) > limit:
            notes.append(f"共 {len(chains)} 条材料替换记录，完整对照见该版核验命令。")
    return notes


@dataclass
class DecisionComparison:
    recorded: dict | None
    current: dict | None
    changed: list[str]

    @property
    def matches(self):
        return self.recorded is not None and self.current is not None and not self.changed

    def summary(self):
        unknown = []
        if self.recorded is None:
            unknown.append("交付时具名约定待核")
        if self.current is None:
            unknown.append("当前具名约定待核")
        if unknown:
            return "，".join(unknown)
        return f"具名约定有变化 {len(self.changed)} 项" if self.changed else "具名约定相符"


def compare_decisions(recorded, current):
    changed = []
    if recorded is not None and current is not None:
        changed = sorted(key for key in recorded.keys() | current.keys() if recorded.get(key) != current.get(key))
    return DecisionComparison(recorded, current, changed)


def decision_scope_notes(version, recorded, current, *, limit=None):
    return decision_notes(version, compare_decisions(recorded, current), limit=limit)


def decision_notes(version, comparison, *, limit=None):
    recorded, current, changed = comparison.recorded, comparison.current, comparison.changed
    if recorded is None:
        return [f"{version} 未记录交付时的具名约定。引用该版结论前，请对照交付说明和 HANDOFF.md 历史记录。"]
    if current is None:
        return [f"无法确定当前具名约定，暂不能与 {version} 比较。请核对 HANDOFF.md 的内容与编码。"]
    if not changed:
        return []
    lines = [f"{version} 交付时与当前的具名约定有差异。引用该版结论前，请核对以下变化是否影响本次任务。"]
    for key in changed[:limit]:
        old, new = recorded.get(key), current.get(key)
        if old is not None:
            lines.append(f"  [{key}] 交付时　" + (compact(old) if limit else old))
        else:
            lines.append(f"  [{key}] 交付时尚无此约定")
        if new is not None:
            lines.append("         当前　" + (compact(new) if limit else new))
        else:
            lines.append("         当前已无此约定")
    if limit and len(changed) > limit:
        lines.append(f"共有 {len(changed)} 项变化，完整对照见该版核验命令。")
    return lines


def known_method_copies(stack, pinned, root, sources, paths):
    """Accept only explicitly selected files that exactly match a recorded method."""
    candidates = {row["sha256"] for row in sources if row.get("role") == "method"}
    matches = {}
    for relative in paths:
        relative = material_path(relative)
        stream = open_input(stack, pinned, root, relative)
        digest = fingerprint(stream)
        if digest not in candidates:
            raise ValueError(f"指定的历史方法 {relative} 与此版本登记的方法指纹不符。请核对所选版本和文件。")
        matches[digest] = relative
    return matches


@dataclass
class VersionCheck:
    messages: list[str]
    sources_match: bool
    materials: MaterialComparison
    decisions: DecisionComparison
    receipt: str
    created_at: str
    preview_files: tuple[Path, ...]
    methods: tuple[str, ...] = ()


def check_version_details(project: Path, name: str, method_copies=(), *, registered_inputs=(), registered_methods=(),
                          replacements=None, current_decisions=_READ_CURRENT_DECISIONS) -> VersionCheck:
    """Check the archive and basis. Historical method copies must be explicitly selected."""
    root = project_root(project)
    folder = local_path(root, "deliverables/" + validate_slug(name))
    if not folder.is_dir():
        raise ValueError(f"找不到交付版本 {name}，请检查 deliverables/ 中的目录名。")
    with ExitStack() as stack:
        pinned = set()
        pin_directories(stack, pinned, root, folder)
        actual = list_archive(folder)
        controls = CONTROL_FILES.intersection(actual)
        if len(controls) != 1:
            raise ValueError("这个版本需要一份完整的 manifest.json 或 receipt.json，请核对交付记录。")
        filename = controls.pop()
        receipt = open_input(stack, pinned, folder, filename)
        data = read_receipt(receipt, filename)
        canonical_folder = folder.resolve()
        sources, outputs, history, decisions = unpack_receipt(data, filename, canonical_folder.name)
        required = {r["path"] for r in outputs} | {filename}
        if required != actual:
            missing = "、".join(sorted(required - actual)) or "无"
            extra = "、".join(sorted(actual - required)) or "无"
            raise ValueError(f"交付目录与登记文件不一致。缺少：{missing}。未登记：{extra}。请核对该版本。")
        for row in outputs:
            stream = open_input(stack, pinned, folder, row["path"])
            if fingerprint(stream) != row["sha256"]:
                raise ValueError(f"交付成果内容已变化：{row['path']}。请从已确认的副本核对或另存新版本。")
        result = [f"成果指纹通过：{name} 有 {len(outputs)} 份文件与 {data['created_at']} 的清单一致。", history]
        preview_files = tuple(canonical_folder / row["path"] for row in outputs[:5])
        result.append("已核验的正式成果文件")
        result.extend(f"  {path}" for path in preview_files)
        if len(outputs) > 5:
            result.append(f"共 {len(outputs)} 份，完整路径清单见 {canonical_folder / filename}")
        historical = known_method_copies(stack, pinned, root, sources, method_copies)
        methods = receipt_methods(sources)
        sources_match = True
        for basis, label, entries in ((True, "依据", [(r["path"], r["sha256"]) for r in sources]),
                                      (False, "工作稿", [(r["work_path"], r["sha256"]) for r in outputs if "work_path" in r])):
            matched = 0
            restored = 0
            for relative, expected in entries:
                try:
                    stream = open_input(stack, pinned, root, relative)
                    if fingerprint(stream) == expected:
                        matched += 1
                        continue
                    result.append(f"当前{label}已变化：{relative}。此版本仍保留交付时的指纹。")
                except (ValueError, OSError) as exc:
                    result.append(f"当前{label}未核验：{relative}。{exc}")
                if basis and expected in historical and relative in methods:
                    restored += 1
                    result.append(f"历史方法指纹相符：{relative} 对应 {historical[expected]}。")
            if entries:
                result.append(f"当前{label}与交付时相符：{matched}/{len(entries)}。")
            if basis:
                sources_match = matched + restored == len(entries)
                if restored:
                    result.append(f"采用所选历史方法后的依据核验：{matched + restored}/{len(entries)}。")
        materials = compare_materials(sources, registered_inputs, replacements)
        if current_decisions is _READ_CURRENT_DECISIONS:
            current_decisions = verification_decisions(root) if decisions is not None else None
        decision_comparison = compare_decisions(decisions, current_decisions)
        result.extend(material_notes(canonical_folder.name, materials))
        result.extend(decision_notes(canonical_folder.name, decision_comparison))
        result.extend(method_scope_notes(canonical_folder.name, methods, registered_methods))
    return VersionCheck(result, sources_match, materials, decision_comparison, filename, data["created_at"],
                        preview_files, methods)


def check_version(project: Path, name: str, method_copies=(), *, registered_inputs=(), registered_methods=(),
                  replacements=None, current_decisions=_READ_CURRENT_DECISIONS) -> tuple[list[str], bool]:
    checked = check_version_details(project, name, method_copies, registered_inputs=registered_inputs,
                                    registered_methods=registered_methods, replacements=replacements,
                                    current_decisions=current_decisions)
    return checked.messages, checked.sources_match


def verify(project: Path, name: str) -> list[str]:
    """Return the human-readable report; use check_version for programmatic status."""
    return check_version(project, name)[0]
