"""Associate workspace project records with existing directories on this machine.

Only inspect directory metadata along explicitly selected paths. Binding and
unbinding update workspace.json under the caller's workspace_lock.
"""
import json
import os
from pathlib import Path
import shlex
import stat

from workspace_common import RESERVED, atomic_text, metadata, project_path, read_state, validate_slug
from workspace_delivery import local_path, parts, project_root


def repo_evidence_name(value):
    """Portable path for a single field in the UTF-8 checkpoint."""
    if not isinstance(value, str):
        raise ValueError("原目录依据应为相对于原项目目录的文件名。")
    value = value.replace("\\", "/")
    while value.startswith("./"):
        value = value[2:]
    return "/".join(parts(value))


def repo_evidence_file(directory, relative):
    """Check one named regular file by metadata; never read or copy its contents."""
    root = project_root(directory)
    path = local_path(root, repo_evidence_name(relative))
    if not path.is_file():
        raise ValueError(f"找不到原目录中的普通文件：{relative}")
    return path.resolve(strict=True)


def repo_evidence_paths(directory, values):
    if directory is None:
        raise ValueError("本项目尚未关联原目录，请先用 link 登记，再保存原目录依据。")
    names = {}
    for value in values:
        path = repo_evidence_file(directory, value)
        names[path] = path.relative_to(directory).as_posix()
    return list(names.values())


def _check_spelling(path):
    if os.name == "nt" and path.anchor.startswith(("\\\\?\\", "\\\\.\\")):
        raise ValueError("请使用普通盘符或共享目录路径。")
    for part in path.parts[1:]:
        if part == "..":
            continue
        if any(ord(char) < 32 for char in part):
            raise ValueError("目录路径不能含控制字符。")
        if os.name == "nt" and (
            part.endswith((" ", ".")) or any(char in '<>:"|?*' for char in part)
            or part.split(".", 1)[0].casefold() in RESERVED
        ):
            raise ValueError(f"目录名无效：{part}")


def _directory(value):
    """Check components before consuming '..' so it cannot hide a directory link."""
    path = Path(value)
    if os.name == "nt" and path.anchor and not path.is_absolute():
        raise ValueError("请提供完整盘符目录或相对于当前位置的目录。")
    path = path.absolute()
    _check_spelling(path)
    current = Path(path.anchor)
    for part in ("", *path.parts[1:]):
        current = current.parent if part == ".." else current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            raise ValueError(f"找不到已指定的目录：{current}") from None
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ValueError(f"目录经过链接或重解析点：{current}")
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"该位置不是目录：{current}")
    canonical = current.resolve(strict=True)
    if canonical != current:
        raise ValueError(f"请使用目录的实际完整名称：{canonical}")
    return canonical


def location_issue(directory):
    """Return a diagnostic for an offline or redirected association, or None."""
    try:
        _directory(directory)
    except (OSError, ValueError) as exc:
        return str(exc)
    return None


def _separate_from_workspace(root, directory):
    if directory.is_relative_to(root.with_name(root.name + "-data")):
        raise ValueError("不能将本工作区的私人目录登记为项目。")
    if directory == Path(directory.anchor):
        raise ValueError("请选择具体的项目目录，不能登记整个卷或共享根目录。")
    if directory.is_relative_to(root) or root.is_relative_to(directory):
        raise ValueError("外部目录不能是工作区、其上级或下级目录。")


def read_locations(root, state=None):
    """Validate stored associations lexically. Offline repositories remain listed."""
    root = Path(root).resolve()
    if state is None:
        state = read_state(root, check_active=False)
    rows = state.get("locations", {})
    if not isinstance(rows, dict):
        raise ValueError("workspace.json 的 locations 应按项目名登记外部目录。")
    result, owners = {}, {}
    names = set()
    for name, value in rows.items():
        validate_slug(name)
        if os.path.normcase(name) in names:
            raise ValueError(f"workspace.json 重复登记了项目名：{name}")
        names.add(os.path.normcase(name))
        if not isinstance(value, str):
            raise ValueError(f"项目 {name} 的外部目录应为绝对路径。")
        directory = Path(value)
        if not directory.is_absolute() or ".." in directory.parts:
            raise ValueError(f"项目 {name} 的外部目录需要规范的绝对路径。")
        _check_spelling(directory)
        _separate_from_workspace(root, directory)
        if directory in owners:
            raise ValueError(f"项目 {owners[directory]} 与 {name} 登记了同一个目录。")
        owners[directory] = name
        result[name] = directory
    for directory, name in owners.items():
        for parent in directory.parents:
            if parent in owners:
                raise ValueError(f"项目 {owners[parent]} 与 {name} 登记的外部目录互相包含。")
    return result


def project_entry(root, path, state=None):
    """Map only an explicitly registered Windows junction to its exact checkout.

    Never resolve a target file here. Its remaining components must still pass
    the usual directory or edit checks, including nested links and '..'.
    """
    if os.name != "nt":
        return path
    if state is None:
        state = read_state(root, check_active=False)
    entries = state.get("junctions", {})
    if not isinstance(entries, dict):
        raise ValueError("工作区的 junctions 应按项目名登记入口。")
    for name, value in entries.items():
        if not isinstance(value, str) or not Path(value).is_absolute() or ".." in Path(value).parts:
            raise ValueError("项目入口必须使用完整的绝对路径。")
        entry = Path(value)
        if not path.is_relative_to(entry):
            continue
        locations = read_locations(root, state)
        directory = locations.get(name)
        _separate_from_workspace(root, entry)
        _check_spelling(entry)
        _directory(entry.parent)
        if not directory or any(entry.is_relative_to(p) or p.is_relative_to(entry) for p in locations.values()):
            raise ValueError(f"项目入口和实际目录需各自独立：{entry}")
        if (getattr(entry.lstat(), "st_reparse_tag", None) != stat.IO_REPARSE_TAG_MOUNT_POINT
                or Path(os.readlink(entry).removeprefix("\\\\?\\")) != directory
                or entry.resolve(strict=True) != _directory(directory)):
            raise ValueError(f"项目入口已变化，请核对 {entry} 与 {directory}。")
        return directory / path.relative_to(entry)
    return path


def check_entries(root, project=None):
    """Inspect the configured route itself, even if health runs from the workspace."""
    state = read_state(root, check_active=False)
    locations = read_locations(root, state)
    entries = state.get("junctions", {})
    if not isinstance(entries, dict):
        raise ValueError("项目入口 junctions 配置格式错误。")
    problems = []
    for name in sorted(set(entries) | set(locations)):
        if project is not None and name != project:
            continue
        directory = locations.get(name)
        if not directory:
            problems.append(f"{name} 项目入口缺少对应的实际目录登记")
            continue
        issue = location_issue(directory)
        if issue:
            problems.append(f"{name} 实际目录不可用，核对位置和项目入口：{issue}")
            continue
        if name not in entries:
            continue
        try:
            entry = Path(entries[name])
            if os.name != "nt" or project_entry(root, entry, state) != directory:
                raise ValueError("未指向登记的实际目录")
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            problems.append(f"{name} 项目入口异常 {entries[name]}，应指向 {directory}。{exc}")
    return problems


def _forget_entry(state, name):
    entries = state.get("junctions")
    if isinstance(entries, dict) and name in entries:
        del entries[name]
        if not entries:
            del state["junctions"]


def location_owner(root, here, *, locations=None):
    """Look up the enclosing association, checking only the matching path."""
    candidate = Path(os.path.abspath(here))
    for name, directory in (read_locations(root) if locations is None else locations).items():
        if candidate.is_relative_to(directory):
            _directory(here)
            return name
    return None


def _registered_name(locations, name):
    return next((stored for stored in locations if os.path.normcase(stored) == os.path.normcase(name)), name)


def prepare_location(root, name, directory, *, replace=False, state=None):
    """Validate a prospective association before creating its internal project."""
    validate_slug(name)
    root = Path(root).resolve()
    canonical = _directory(directory)
    _separate_from_workspace(root, canonical)
    locations = read_locations(root, state)
    name = _registered_name(locations, name)
    for other, existing in locations.items():
        if other != name and (canonical.is_relative_to(existing) or existing.is_relative_to(canonical)):
            raise ValueError(f"与项目 {other} 已登记的目录相同或互相包含：{existing}")
    if name in locations and locations[name] != canonical and not replace:
        raise ValueError(f"项目 {name} 已登记 {locations[name]}，需要更换时请明确使用 --replace。")
    return canonical


def _state_for_update(root):
    path = local_path(root, "workspace.json")
    original = path.read_bytes()
    return path, original, read_state(root, check_active=False, raw=original)


def _save(path, original, state):
    atomic_text(path, json.dumps(state, ensure_ascii=False, indent=2) + "\n", expected_bytes=original)


def bind_location(root, name, directory, *, replace=False):
    """Bind an existing internal project. The caller holds workspace_lock."""
    project = project_path(root, name)
    if not project.is_dir():
        raise ValueError(f"找不到工作区项目 {name}，请先创建项目记录。")
    metadata(project)
    name = project.resolve(strict=True).name
    path, original, state = _state_for_update(root)
    canonical = prepare_location(root, name, directory, replace=replace, state=state)
    rows = state.setdefault("locations", {})
    key = _registered_name(rows, name)
    if key == name and rows.get(key) == str(canonical):
        return canonical
    _forget_entry(state, key)
    rows.pop(key, None)
    rows[name] = str(canonical)
    _save(path, original, state)
    return canonical


def unbind_location(root, name):
    """Remove only the mapping, even if the former external directory is offline."""
    validate_slug(name)
    path, original, state = _state_for_update(root)
    locations = read_locations(root, state)
    name = _registered_name(locations, name)
    if name not in locations:
        return None
    del state["locations"][name]
    _forget_entry(state, name)
    if not state["locations"]:
        del state["locations"]
    _save(path, original, state)
    return locations[name]


def link_instruction(command, name, directory=None, *, replace=False):
    """Use an interactive path when the correct local directory is not known."""
    suffix = " --replace" if replace else ""
    if directory is None:
        if os.name == "nt":
            return f"{command} link {name} (Read-Host '该项目在本机的实际目录'){suffix}"
        return f'read -r project_dir && {command} link {name} "$project_dir"{suffix}'
    value = str(directory)
    path = "'" + value.replace("'", "''") + "'" if os.name == "nt" else shlex.quote(value)
    return f"{command} link {name} {path}{suffix}"


def migration_routes(root, old_root, projects, old_projects, command, *, only=None):
    """Compare project names and routes. Never copy state, visit repository contents or switch projects."""
    if root == old_root:
        raise ValueError("迁移对照需要不同的旧工作区和当前工作区。请核对 --migrated-from 的目录。")
    old_state, state = read_state(old_root), read_state(root)
    old_links, links = read_locations(old_root, old_state), read_locations(root, state)
    original = {os.path.normcase(name): name for name in old_projects}
    current = {os.path.normcase(name): name for name in projects}
    lines = [f"项目接续位置核对　旧工作区 {old_root}", f"当前工作区　{root}"]
    needs_review = False
    old_active, active = old_state.get("active"), state.get("active")
    if only is None:
        lines.append(f"默认项目　旧空间 {old_active or '未选择'}　当前 {active or '未选择'}")
        if old_active and os.path.normcase(old_active) in original and os.path.normcase(old_active) in current:
            name = current[os.path.normcase(old_active)]
            if not active or os.path.normcase(active) != os.path.normcase(name):
                lines.append(f"若要继续沿用旧默认项目　{command} use {name}")
                needs_review = True
    for key, old_name in sorted(original.items()):
        if only is not None and key != os.path.normcase(only):
            continue
        if key not in current:
            lines.append(f"{old_name}　只在旧空间，当前未迁入。")
            continue
        name = current[key]
        previous = old_links.get(_registered_name(old_links, old_name))
        local = links.get(_registered_name(links, name))
        if previous is None:
            lines.append(f"{name}　旧空间未关联原目录。" + (f"当前已关联 {local}。" if local else "当前按项目名接续。"))
        elif local is not None:
            issue = location_issue(local)
            if issue:
                lines.append(f"{name}　当前登记目录待确认　{local}。{issue}")
                lines.append("若已搬家，确认新位置后运行　" + link_instruction(command, name, replace=True))
                needs_review = True
            elif local == previous:
                lines.append(f"{name}　两边关联同一可访问目录　{local}")
            else:
                lines.append(f"{name}　旧位置 {previous}，当前已关联 {local}。请确认本机的位置属于该项目。")
        else:
            lines.append(f"{name}　新空间尚未关联原目录。旧记录为 {previous}。")
            try:
                prepare_location(root, name, previous, state=state)
            except (OSError, ValueError) as exc:
                lines.append(f"旧位置待确认　{exc}")
                lines.append("选定本机实际目录后运行　" + link_instruction(command, name))
            else:
                lines.append("确认该位置仍是本项目后可运行　" + link_instruction(command, name, previous))
            needs_review = True
    if only is not None and os.path.normcase(only) not in original:
        lines.append(f"{only}　旧空间没有同名项目记录。")
    return lines, needs_review
