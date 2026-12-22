"""Personal AI workspace: use the same files to work today and resume tomorrow."""
import argparse
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from hashlib import sha256
from heapq import nlargest
import json
import os
from pathlib import Path
import re
import sys

# Windows can leave the script directory empty for very long absolute paths.
# Load the workspace's own modules even when launched from a different project.
if __name__ == "__main__" and os.name == "nt" and sys.path and not sys.path[0]:
    sys.path[0] = str(Path(__file__).resolve().parent)

from workspace_common import (
    PROJECT_DIRS, PROJECT_STATES, WORKFLOWS, atomic_text, linked, metadata, project_path, project_state,
    read_json, read_state, safe_child, state_label, state_reason, timestamp, validate_slug, workspace_lock,
)
from workspace_status import (
    INCOMPLETE_HISTORY, compare_handoff, latest_group, project_document, project_summary_fields, regular,
    refresh_status, release_next, scan_versions, uncertain_order,
)
from workspace_decisions import (
    FINGERPRINTS, REPO_EVIDENCE, checkpoint_text, decision_line, inline_json, latest_handoff, log_text, parse_decisions,
    evidence_field, evidence_names, render_decision_state, render_decisions, saved_checkpoint, stamped_checkpoint,
    unclosed_handoff_fence,
)
from workspace_profile import LABELS as PROFILE_GROUPS, catalog_text, load_catalog, profile_text, update_profile
from workspace_sources import handoff_material_note, material_context
from workspace_catalog import add_catalog_commands, manage_catalog
from workspace_locations import (
    bind_location, link_instruction, location_issue, location_owner, migration_routes, prepare_location, read_locations,
    project_entry, repo_evidence_file, repo_evidence_name, repo_evidence_paths, unbind_location,
)

ENGINE = Path(__file__).resolve().parent


def checked_root(value):
    """Allow ordinary relative roots while checking links before traversing '..'."""
    requested = Path(value)
    if requested.drive and not requested.root:
        raise ValueError("请给出工作区的完整路径或相对于当前位置的路径。")
    path = requested.absolute()
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current.parent if part == ".." else current / part
        if linked(current):
            raise ValueError("工作区路径不能经过链接，请选择实际目录。")
    if current.resolve() != current:
        raise ValueError("请使用工作区的完整实际目录名。")
    return current


def command_root(explicit):
    if explicit is not None:
        return checked_root(explicit)
    try:
        here = checked_root(Path.cwd())
    except ValueError:
        # A project shortcut is not itself a workspace or a search root.
        if not (ENGINE / "workspace.json").is_file():
            raise
        actual = project_entry(ENGINE, Path.cwd())
        if actual == Path.cwd():
            raise
        checked_root(actual)
        return ENGINE
    found = None
    for directory in reversed((here, *here.parents)):
        if found is not None:
            parts = directory.relative_to(found).parts
            if len(parts) >= 3 and parts[0].casefold() == "projects" and parts[2].casefold() in ("materials","deliverables"):
                # An installed workspace retained as material or an official
                # delivery belongs to the enclosing project and stays read-only.
                break
        marker, projects = directory / "workspace.json", directory / "projects"
        if not marker.is_file() or not projects.is_dir():
            continue
        markers = (directory / "STATUS.md", directory / "AGENTS.md")
        if not all(p.is_file() for p in markers):
            markers = (directory / "ws.py", directory / "ws.cmd")
            if not all(p.is_file() for p in markers):
                continue
        if any(linked(p) for p in (marker, projects, *markers)):
            raise ValueError("工作区标记不能经过链接，请明确选择实际工作区。")
        read_state(directory, check_active=False)
        found = directory
    return found or ENGINE


def project_ids(root):
    directory = safe_child(root,"projects")
    if not directory.is_dir():
        raise ValueError("缺少 projects/。请恢复工作区目录，或用 init 在新的位置初始化。")
    return sorted(p.name for p in directory.iterdir() if not p.name.startswith(".") and p.is_dir())


def existing_project(root, name):
    project = project_path(root, name)
    if not project.is_dir():
        raise ValueError(f"找不到项目 {name}。用 ws.cmd list --find 字词 查目录名或标题，再用 ws.cmd use 选择。")
    # On Windows a caller may use different letter casing. Persist and display
    # the actual on-disk name so project links and selections match the catalog.
    return project.resolve(strict=True)


def saved_name(root, *, raw=None):
    active = read_state(root, raw=raw).get("active")
    return existing_project(root, active).name if active is not None else None


def named_project(root, label):
    """Prefer a real project ID, otherwise require exactly one matching display title."""
    try:
        slug = validate_slug(label)
    except ValueError:
        slug = None
    if slug is not None and project_path(root, slug).is_dir():
        return existing_project(root, slug)
    matches = []
    for name in project_ids(root):
        try:
            cfg = read_json(safe_child(project_path(root, name), "project.json"))
        except (ValueError, OSError):
            continue
        if isinstance(cfg, dict) and cfg.get("title") == label:
            matches.append(name)
    if len(matches) > 1:
        raise ValueError(f"多个项目同名「{label}」。请指定项目目录名：" + "、".join(matches))
    if not matches:
        raise ValueError(f"找不到项目 {label}。可用 ws.cmd list --find 字词 按目录名或标题查找，再指定目录名或完整标题。")
    return existing_project(root, matches[0])


def cwd_route(root, here, state=None):
    projects = safe_child(root, "projects")
    if here.is_relative_to(projects):
        parts = here.relative_to(projects).parts
        if parts:
            return parts[0], "project", None
    if state is None:
        state = read_state(root, check_active=False)
    here = project_entry(root, here, state)
    locations = read_locations(root, state)
    name = location_owner(root, here, locations=locations)
    if not name:
        from workspace_connect import entry_project
        entry = entry_project(root, here, locations)
        if entry:
            return entry, "external", locations[entry]
    if name:
        from workspace_connect import other_checkout
        if other_checkout(locations[name], here):
            raise ValueError("当前目录属于另一个嵌套仓库。请回到已登记目录或明确指定项目。")
    return (name, "external", locations[name]) if name else (None, "default", None)


def project_at_cwd(root):
    return cwd_route(root, Path.cwd())[0]


def project_route(root, explicit=None, *, require_here=False, repo_evidence=False):
    name, origin, directory = None, "explicit", None
    state = raw = None
    if require_here or explicit is None:
        raw = regular(safe_child(root, "workspace.json")).read_bytes()
        state = read_state(root, check_active=False, raw=raw)
        name, origin, directory = cwd_route(root, Path.cwd(), state)
    if require_here and not name:
        raise ValueError(f"当前目录尚未对应到工作区项目。实际运行目录为 {Path.cwd()}。"
                         "请先进入已登记的原目录或项目记录目录，再重试。可从工作区运行 list 查看登记位置。")
    if explicit is not None:
        project = named_project(root, explicit)
        if require_here and existing_project(root, name) != project:
            raise ValueError(f"当前目录属于 {name}，与接续指引指定的 {project.name} 不一致。请核对目录关联。")
    else:
        name = name or saved_name(root, raw=raw)
        if not name:
            raise ValueError("还没有选中的项目。用 ws.cmd list 查看项目，或用 ws.cmd new 项目名 创建。")
        project = existing_project(root, name)
    if repo_evidence and directory is None:
        directory = read_locations(root, state).get(project.name)
    return project, origin, directory


def routed_project(root, explicit=None, *, require_here=False):
    return project_route(root, explicit, require_here=require_here)[0]


def selected(root, explicit=None, *, require_here=False):
    project = routed_project(root, explicit, require_here=require_here)
    metadata(project)
    return project


@dataclass(frozen=True)
class WriteSelection:
    project: Path
    explicit: str | None
    repo_evidence: bool
    origin: str
    directory: Path | None
    project_identity: tuple[int, int]
    directory_identity: tuple[int, int] | None


def directory_id(path, *, allow_missing=False):
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        if allow_missing:
            return None
        raise
    return info.st_dev, info.st_ino


def write_selection(root, explicit=None, *, repo_evidence=False):
    """Remember the destination and only the association that this request actually uses."""
    project, origin, directory = project_route(root, explicit, repo_evidence=repo_evidence)
    identity = directory_id(project)
    metadata(project)
    return WriteSelection(project, explicit, repo_evidence, origin, directory, identity,
                          directory_id(directory, allow_missing=True) if directory is not None else None)


def check_write_selection(root, selection):
    """Under the writer lock, confirm the original destination without silently switching."""
    try:
        current = write_selection(root, selection.explicit, repo_evidence=selection.repo_evidence)
    except (OSError, ValueError) as exc:
        raise ValueError(f"无法重新确认最初选择的项目 {selection.project.name}。{exc} 请重新核对项目和原目录后重试。") from None
    if current != selection:
        prior = selection.directory or selection.project
        latest = current.directory or current.project
        if current.project == selection.project and latest == prior:
            detail = f"同一路径 {prior} 的目录身份或选取方式已更换。"
        else:
            detail = f"最初目标　{selection.project.name}（{prior}）。当前目标　{current.project.name}（{latest}）。"
        raise ValueError(f"写入前项目选择或目录关联已改变。{detail}请先运行 {invocation(root)} list 核对目录，再重新提交。")


def preview_metadata(project):
    path = project / "project.json"
    try:
        raw = regular(safe_child(project, "project.json")).read_bytes()
        return metadata(project, raw=raw), None
    except (ValueError, OSError) as exc:
        issue = str(exc)
        if str(path) not in issue:
            issue = f"{path}　{issue}"
        return None, issue.rstrip("。") + "。请从备份核对并恢复项目配置。"


def set_active(root, name):
    path = regular(safe_child(root,"workspace.json"))
    original = path.read_bytes()
    state = read_state(root, check_active=False, raw=original)
    if state.get("active") != name:
        state["active"] = name
        atomic_text(path,json.dumps(state,ensure_ascii=False,indent=2)+"\n",expected_bytes=original)


UNREGISTERED_STATE = "状态未登记"
LIST_STATES = {**PROJECT_STATES, "unregistered": UNREGISTERED_STATE}


def set_project_state(project, status, reason):
    """Caller holds the workspace lock. Preserve unrelated fields and compare the bytes read."""
    path = regular(safe_child(project, "project.json"))
    original = path.read_bytes()
    config = metadata(project, raw=original)
    old_status, old_reason, issue = project_state(config)
    if reason is None:
        reason = old_reason if status == old_status else ""
    else:
        reason = state_reason(reason)
    if "project_state" in config and not issue and (status, reason) == (old_status, old_reason):
        return reason, False
    record = config.get("project_state")
    record = dict(record) if isinstance(record, dict) else {}
    record["status"] = status
    if reason:
        record["reason"] = reason
    else:
        record.pop("reason", None)
    config["project_state"] = record
    atomic_text(path, json.dumps(config, ensure_ascii=False, indent=2) + "\n", expected_bytes=original)
    return reason, True


def link_project(root, name, directory, replace, workflow):
    from workspace_bootstrap import new_project

    with workspace_lock(root):
        from workspace_connect import guard_rebind
        guard_rebind(root, name)
        target = prepare_location(root, name, directory, replace=replace)
        if replace:
            from workspace_push import before_detach
            before_detach(root, name, target)
        record = project_path(root, name)
        created = not safe_child(record, "project.json").is_file()
        if created:
            record = new_project(root, name, name, "", workflow=workflow, external_work=True)
        else:
            record = existing_project(root, name)
            metadata(record)
        try:
            location = bind_location(root, record.name, directory, replace=replace)
        except (OSError, ValueError) as exc:
            if created:
                raise ValueError(f"项目记录已建在 {record}。目录关联尚未保存。{exc} 可用原命令重试。") from None
            raise
        if not created:
            # The project record travels with a copy. The machine-specific path stays in workspace.json.
            try:
                path = regular(safe_child(record, "project.json"))
                original = path.read_bytes()
                cfg = metadata(record, raw=original)
                if cfg.get("external_work") is not True or (workflow and workflow != cfg["workflow"]):
                    cfg["external_work"] = True
                    if workflow:
                        if cfg.get("kind") == cfg["workflow"]:
                            cfg["kind"] = workflow
                        cfg["workflow"] = workflow
                    atomic_text(path, json.dumps(cfg, ensure_ascii=False, indent=2)+"\n", expected_bytes=original)
            except (OSError, ValueError) as exc:
                raise ValueError(f"目录已关联，但项目配置尚未保存。{exc} 可用原命令重试。") from None
    command = invocation(root, absolute=True)
    print(f"原项目目录　{location}\n工作区记录　{record}\n接续入口　{command} resume {record.name}")
    print(f"原项目的接续指引　{command} guide {record.name}")
    from workspace_push import after_link
    after_link(root, location)


def show_location(command, project, cfg, location):
    if location is None:
        if cfg.get("external_work"):
            print("本机尚未关联原项目目录。需要从原目录接续时运行")
            print("  " + link_instruction(command, project.name))
        return
    print(f"\n原项目目录　{location}\n工作区记录　{project}")
    issue = location_issue(location)
    if issue:
        print(f"待处理  {issue} 若已搬家，确认新位置后运行")
        print("  " + link_instruction(command, project.name, replace=True))
    elif os.name == "nt":
        print("进入原目录　Set-Location -LiteralPath '" + str(location).replace("'", "''") + "'")
    else:
        import shlex
        print("进入原目录　cd " + shlex.quote(str(location)))


def update_after_save(root):
    """The caller has already saved the primary operation and holds the lock."""
    try:
        refresh_status(root)
    except (OSError, ValueError) as exc:
        print(f"项目变更已保存，但根目录 STATUS.md 尚待刷新。{exc}\n"
              f"修复后运行 {invocation(root)} status --refresh。", file=sys.stderr)


def compact_handoff(text):
    if len(text)<=3500:
        return text
    fields=list(re.finditer(r"(?m)^(已完成|已核验|依据|下一步|决定与理由)　",text))
    if not fields:
        return text[:1000]+"\n… 完整手工记录见 HANDOFF.md …\n"+text[-1200:]
    lines=[text.splitlines()[0]]
    for index,field in enumerate(fields):
        label=field[1]
        stop=fields[index+1].start() if index+1<len(fields) else len(text)
        value=text[field.end():stop].strip()
        if label=="依据":
            names_line, newline, remainder = value.partition("\n")
            try:
                evidence = evidence_names(names_line)
            except ValueError:
                evidence = []
            if len(evidence)>5:
                sample = evidence_field(evidence[:3]).removeprefix("依据　")
                value = f"{sample} 等 {len(evidence)} 份，完整路径见 HANDOFF.md 最新交接的「依据」。" + newline + remainder
        elif label!="下一步" and len(value)>650:
            value=value[:600]+f"… 完整{label}记录见 HANDOFF.md。"
        lines.append(label+"　"+value)
    return "\n\n".join(lines)


def recent_note(project,data,latest=(), *, location=None, location_error=None, replacements=None,
                fingerprint_command=None):
    checkpoint=latest_handoff(data)
    evidence_notes=checkpoint_evidence_notes(project, checkpoint)
    state=parse_decisions(data)
    decisions=render_decision_state(state)
    newer, uncertain=compare_handoff(checkpoint,latest)
    if newer and checkpoint.date is None:
        names="、".join(newer)
        return f"正式版本 {names} 已保存，初始交接尚未更新。{release_next(names)}", state.snapshot()
    data=checkpoint.display()
    repo_notes=repo_evidence_notes(checkpoint, location, location_error)
    if repo_notes:
        data="\n".join(line for line in data.splitlines() if not line.startswith(REPO_EVIDENCE))
    data=compact_handoff(data)
    revision = handoff_material_note(checkpoint, replacements)
    if revision:
        data = revision + "\n\n" + data
    if newer:
        data+="\n\n交接之后已有新的正式版本。"+release_next("、".join(newer))
    if uncertain:
        data+="\n\n"+uncertain_order(uncertain)
    if decisions:
        data+="\n\n"+decisions
    if evidence_notes:
        data+="\n\n"+"\n".join(evidence_notes)
    if fingerprint_command and any(line.startswith(FINGERPRINTS) for line in checkpoint.prose()):
        data += "\n\n本次交接保存了依据指纹。按交接时的内容核对　" + fingerprint_command
    if repo_notes:
        data+="\n\n"+"\n".join(repo_notes)
    return data, state.snapshot()


def repo_evidence_notes(checkpoint, location, location_error=None):
    """Resolve only explicitly named files in the latest real checkpoint."""
    if checkpoint.date is None:
        return []
    names = {}
    issues = []
    for line in checkpoint.prose():
        if not line.startswith(REPO_EVIDENCE):
            continue
        try:
            entries = json.loads(line[len(REPO_EVIDENCE):])
            if not isinstance(entries, list) or not entries:
                raise ValueError("需要文件路径列表。")
            checked = [repo_evidence_name(entry) for entry in entries]
            for name in checked:
                names[Path(name)] = name
        except ValueError as exc:
            issues.append(f"  原目录依据字段有误，请核对 HANDOFF.md：{exc}")
    if not names and not issues:
        return []
    heading = ["最新交接的原目录依据"]
    unavailable = location_error or ("本机尚未关联原目录。用 link 关联后可核对以下文件。"
                                     if location is None else location_issue(location))
    found = []
    if unavailable:
        heading.append("  " + unavailable)
        found = ["  待定位　" + name for name in names.values()]
    else:
        for name in names.values():
            try:
                found.append("  已定位　" + str(repo_evidence_file(location, name)))
            except (OSError, ValueError) as exc:
                issues.append(f"  待核对　{name}。{exc}")
    rows = issues + found
    lines = heading + rows[:5]
    if len(rows) > 5:
        lines.append(f"  共 {len(rows)} 项，上方先列待核对项。完整路径见 HANDOFF.md 最新交接的「原目录依据」。")
    return lines


def checkpoint_evidence_notes(project, checkpoint):
    """Check only the explicit file references of the latest recorded checkpoint."""
    if checkpoint.date is None:
        return []
    issues = []
    for relative in checkpoint.evidence(issues=issues):
        display = inline_json(relative) if relative.splitlines() != [relative] else relative
        try:
            path = safe_child(project, relative)
            if not path.is_file():
                issues.append(f"  找不到交接依据　{display}")
        except (OSError, ValueError):
            issues.append(f"  无法核对交接依据　{display}")
    if not issues:
        return []
    lines = ["最新交接的依据需要核对", *issues[:5]]
    if len(issues) > 5:
        lines.append(f"  共 {len(issues)} 项待核对，上方列出前 5 项。完整路径见 HANDOFF.md 最新交接。")
    lines.append("执行下一步前，请确认文件的位置。文件已移位时，用确认后的项目内路径补记交接。")
    return lines


def material_issues(project, cfg, replacements):
    issues = []
    for entry in [*cfg.get("inputs", []), *cfg.get("methods", [])]:
        if safe_child(project, entry).is_file():
            continue
        if entry in replacements:
            issues.append(f"历史原件缺少 {entry}。核验使用该原件的旧成果前，请从备份恢复。")
        else:
            issues.append(f"缺少 {entry}。请恢复到 {project/entry}，再执行项目检查。")
    return issues


def structure_issues(project):
    return [f"缺少项目目录 {entry}/。请从项目备份恢复。确认原本没有文件时可以重建空目录。"
            for entry in PROJECT_DIRS if not safe_child(project, entry).is_dir()]


def workflow_issue(root, workflow):
    entry = f"workflows/{workflow}.md"
    if not safe_child(root, entry).is_file():
        return f"缺少本任务共用方法 {entry}。请从工作区源码恢复这个文件。"
    return None


def show_work(project):
    """Find recent local drafts by metadata, without loading documents into the chat."""
    folder=safe_child(project,"work")
    if not folder.is_dir():return
    recent=[]
    visited=0
    pending=[folder]
    while pending and visited<1000:
        parent=pending.pop()
        with os.scandir(parent) as entries:
            for entry in entries:
                visited+=1
                if visited>1000:break
                path=Path(entry.path)
                if entry.name.startswith(".") or entry.name in ("node_modules","__pycache__") or linked(path):
                    continue
                if entry.is_dir(follow_symlinks=False):pending.append(path)
                elif entry.is_file(follow_symlinks=False):
                    recent.append((entry.stat(follow_symlinks=False).st_mtime_ns,path.relative_to(project).as_posix()))
    if recent:
        print("\n最近工作文件（按修改时间）")
        for _,relative in nlargest(5,recent):print("  "+relative)
    if visited>=1000:print("工作目录较大，本次仅查看了前 1,000 个目录项；完整列表见 work/。")


def invocation(root, *, absolute=False):
    """Use the running tool and the same workspace when a suggested command is pasted."""
    if os.name == "nt":
        launcher = ENGINE / "ws.cmd"
        path = str(launcher)
        if not absolute:
            try:
                path = os.path.relpath(launcher, Path.cwd())
            except ValueError:  # Different Windows drives
                pass
        if not os.path.isabs(path) and not path.startswith(".." + os.sep):
            path = "." + os.sep + path
        command = "& '" + path.replace("'", "''") + "'"
        if absolute or root != ENGINE:
            command += " --root '" + str(root).replace("'", "''") + "'"
        return command
    import shlex
    arguments = ["python3", str(ENGINE / "ws.py")]
    if absolute or root != ENGINE:
        arguments.extend(["--root", str(root)])
    return shlex.join(arguments)


def project_guide(root, project):
    if project.name not in read_locations(root):
        raise ValueError(f"{project.name} 尚未登记原项目目录。可先用 link 登记，再生成该目录的接续指引。")
    command = invocation(root, absolute=True)
    return ("当用户在本项目中说“继续这个项目”时，先从当前目录运行下面的只读命令。"
            "核对项目名、上次交接、有效约定和下一步，再按本项目现有说明继续。\n\n"
            + ("```powershell\n" if os.name == "nt" else "```sh\n")
            + f"{command} resume {project.name} --here\n```")


def show_release_scope(project, name, receipt, inputs, replacements, current_decisions, registered_methods):
    """Compare receipt metadata without reading archived outputs or their source files."""
    from workspace_delivery import (
        decision_scope_notes, material_scope_notes, method_scope_notes, open_input, read_receipt, receipt_methods,
        unpack_receipt,
    )

    try:
        with ExitStack() as stack:
            stream = open_input(stack, set(), project, f"deliverables/{name}/{receipt}")
            data = read_receipt(stream, receipt)
        sources, _, _, decisions = unpack_receipt(data, receipt, name)
    except (OSError, ValueError):
        print(f"{name} 的凭据无法用于比较材料清单和具名约定，请运行该版的核验命令。")
        return
    for line in material_scope_notes(name, sources, inputs, replacements=replacements, limit=5):
        print(line)
    for line in decision_scope_notes(name, decisions, current_decisions, limit=5):
        print(line)
    for line in method_scope_notes(name, receipt_methods(sources), registered_methods, limit=5):
        print(line)


def version_choices(command, project, versions):
    return [f"  deliverables/{name}/{receipt}　{command} verify {name} --project {project.name}"
            for _, name, receipt in versions]


def publish_project(root, selection, args):
    from workspace_delivery import VersionExistsError, publish

    @contextmanager
    def checked_context():
        with workspace_lock(root):
            check_write_selection(root, selection)
            from workspace_team import publication_guard
            publication_guard(root, selection.project, getattr(args, "record", None), args.file or [],
                              explicit=None if args.registered else args.source)
            yield

    project = selection.project
    try:
        path = publish(project, args.version, args.file, args.source, args.check, args.note,
                       registered=args.registered, metadata_guard=checked_context)
    except VersionExistsError as exc:
        raise ValueError(f"版本 {args.version} 已存在。请先核对已有交付："
                         f"{invocation(root)} verify {args.version} --project {project.name}") from exc
    try:
        with workspace_lock(root):
            if read_state(root).get("active") == project.name:
                update_after_save(root)
    except (OSError, ValueError) as exc:
        print(f"正式交付已保存。根目录摘要稍后可用 {invocation(root)} status --refresh 更新。{exc}", file=sys.stderr)
    report_saved(f"本地正式交付　{path}")


def verify_history(project, *, requested=None):
    """Check every discoverable version and keep the individual scope notes."""
    from workspace_delivery import check_version_details, method_scope_notes, state_of, verification_decisions
    from workspace_status import time_window

    def scope_files():
        marks = []
        for name in ("project.json", "HANDOFF.md"):
            try:
                marks.append(state_of((project / name).lstat()))
            except OSError:
                marks.append(None)
        return marks

    def version_names():
        try:
            folder = safe_child(project, "deliverables")
            return frozenset(entry.name for entry in folder.iterdir() if not entry.name.startswith("."))
        except (OSError, ValueError):
            return None

    initial_scope = scope_files()
    initial_versions = version_names()
    cfg, config_issue = preview_metadata(project)
    if requested is not None and os.path.normcase(requested) != os.path.normcase(project.name):
        if cfg is None or cfg["title"] != requested:
            raise ValueError(f"无法确认项目标题「{requested}」，请核对项目目录名后重试。")
    versions, problems = scan_versions(project)
    if not versions and not problems:
        raise ValueError("项目尚无正式版本。请先生成或交付成果。")
    failed = bool(problems or config_issue)
    if config_issue:
        inputs, replacements, scope_issue = [], {}, f"项目配置无法读取，登记材料待核。{config_issue}"
    else:
        inputs, replacements, scope_issue = material_context(cfg)
    registered_methods = cfg.get("methods", []) if cfg else []
    decisions = verification_decisions(project)
    rows, details, passed, applicable = [], [], [], []
    basis_drift = False
    for window, name, receipt in versions:
        try:
            checked = check_version_details(project, name, registered_inputs=inputs, replacements=replacements,
                                            current_decisions=decisions, registered_methods=registered_methods)
            if checked.receipt != receipt or time_window(checked.created_at) != window:
                raise ValueError("核验期间交付凭据或交付日期已更换，请重新运行 verify --history。")
        except (OSError, ValueError, RecursionError) as exc:
            failed = True
            outcome = "成果或凭据无法核验，登记材料与具名约定待核"
            messages = [str(exc)]
        else:
            messages = checked.messages
            if checked.sources_match:
                passed.append(name)
                outcome = "成果与所列依据指纹通过"
            else:
                basis_drift = True
                outcome = "成果指纹通过，所列依据已变化或未能核验"
            material_summary = "登记材料待核" if scope_issue else checked.materials.summary()
            outcome += f"　{material_summary}，{checked.decisions.summary()}"
            if checked.methods:
                shown = "、".join(checked.methods[:2])
                if len(checked.methods) > 2:
                    shown += f" 等 {len(checked.methods)} 项"
                outcome += f"　凭据所列方法　{shown}"
            elif registered_methods:
                outcome += "　凭据未列方法"
            if not scope_issue:
                if checked.materials.unregistered:
                    messages.append("该版另引的未登记材料　" + "、".join(checked.materials.unregistered))
                if checked.sources_match and checked.materials.matches and checked.decisions.matches:
                    applicable.append((window, name, checked))
        rows.append(f"  {name}　{window[0].isoformat()}　{outcome}")
        details.extend([f"\n交付凭据　deliverables/{name}/{receipt}", *messages])
    if problems:
        rows.extend(["无法按交付时间排列的记录", *problems, INCOMPLETE_HISTORY])
    if any(older[0][1] >= newer[0][0] for newer, older in zip(versions, versions[1:])):
        rows.append("部分版本的交付时间记录重叠，无法仅凭时间判断这些版本的先后。")
    summary = ["各版本的核验结果（按凭据中的交付时间排列）"]
    scope_changed = scope_files() != initial_scope
    final_versions = version_names()
    versions_changed = initial_versions is None or final_versions != initial_versions
    if scope_changed or versions_changed:
        summary.append("指纹通过且登记材料与具名约定相符的版本　待重新核对")
        if scope_changed:
            summary.append("核验期间项目登记或交接文件已更新。要按最新材料和口径比较，请重新运行 verify --history。")
        if versions_changed:
            summary.append("核验期间正式版本目录已更新或未能完整比对。要找最近相符的成果，请重新运行 verify --history。")
    else:
        newest = latest_group(applicable)
        if len(newest) == 1:
            _, name, checked = newest[0]
            summary.append(f"本次核验中最近交付的相符版本「{name}」的正式成果文件")
            summary.extend(f"  {path}" for path in checked.preview_files)
            summary.extend(method_scope_notes(name, checked.methods, registered_methods, limit=3))
        elif newest:
            summary.append("最近的相符版本交付时间重叠，无法判定先后。请结合任务选择　" + "、".join(name for _, name, _ in newest))
        summary.append("指纹通过且登记材料与具名约定相符的版本　" + ("、".join(name for _, name, _ in applicable) or "无"))
        if len({frozenset(map(Path, item.methods)) for _, _, item in applicable}) > 1:
            summary.append("这些相符版本使用的方法不同。请按本次要回答的问题核对各版所列方法。")
    if scope_issue:
        summary.append(scope_issue)
    summary.extend(["成果与所列依据均通过的版本　" + ("、".join(passed) or "无"),
                    "各版均对照本次核验开始时读取的登记材料和具名约定。",
                    "引用结论前，请结合逐版明细判断材料和约定是否适用于本次任务。专题成果可以只引用相关材料。"])
    print("\n".join(summary + rows + details))
    if failed:
        return 2
    return 3 if basis_drift else 0


def default_version(root, project):
    available, problems = scan_versions(project)
    if problems:
        message = [INCOMPLETE_HISTORY, *problems]
        if available:
            message.extend(["可按名称单独核验", *version_choices(invocation(root, absolute=True), project, available)])
        else:
            message.append("请从已确认的副本核对上述凭据，再按版本名核验。")
        raise ValueError("\n".join(message))
    saved = latest_group(available)
    if not saved:
        raise ValueError("项目尚无正式版本。请先生成或交付成果。")
    if len(saved) > 1:
        names = "、".join(item[1] for item in saved)
        raise ValueError(f"{names} 交付时间相同或记录精度不足。请在 verify 后指定要核验的版本名。")
    return saved[0][1]


def verify_project(root, project, args):
    from workspace_delivery import check_version

    if args.handoff:
        from workspace_evidence import verify_latest

        if args.version or args.history or args.method_copy:
            raise ValueError("verify --handoff 单独核对最新交接的依据。核验成果版本时请使用 verify 版本名 或 verify --history。")
        report, code, args.verified_receipt = verify_latest(root, project)
        print(report)
        return code
    if args.history:
        if args.version or args.method_copy:
            raise ValueError("请单独使用 verify --history。要指定版本或历史方法，可用 verify 版本名 加 --method-copy 方法路径。")
        return verify_history(project, requested=args.project)
    version = args.version or default_version(root, project)
    config = metadata(project)
    inputs, replacements, scope_issue = material_context(config)
    messages, sources_match = check_version(project, version, args.method_copy,
                                            registered_inputs=inputs, replacements=replacements,
                                            registered_methods=config.get("methods", []))
    print("\n".join(messages))
    if scope_issue:
        print(scope_issue)
    return 0 if sources_match else 3


def list_projects(root, *, show_next, state_filter=None, find=None):
    if find is not None and not find.strip():
        raise ValueError("请在 list --find 后提供要查找的项目名或标题片段。")
    query = find.casefold() if find is not None else None
    issues = []
    try:
        active = saved_name(root)
    except (OSError, ValueError) as exc:
        active = None
        issues.append(str(exc))
    ids = project_ids(root)
    locations = read_locations(root)
    if not ids:
        print("暂无项目，运行 ws.cmd new 项目名 创建。")
    command = invocation(root) if show_next else ""
    shown = 0
    for slug in ids:
        project, cfg, project_issues = None, None, []
        try:
            project = project_path(root, slug)
            if show_next:
                cfg, diagnosis = preview_metadata(project)
                if diagnosis:
                    project_issues.append(diagnosis)
            else:
                cfg = metadata(project)
            title = cfg["title"] if cfg else "项目配置需要修复"
        except (OSError, ValueError) as exc:
            title = "项目配置需要修复"
            project_issues.append(str(exc))
        if query and query not in slug.casefold() and (cfg is None or query not in title.casefold()):
            continue
        status, reason, issue = project_state(cfg) if cfg is not None else (None, "", None)
        if issue:
            project_issues.append(issue)
        unregistered = bool(cfg and "project_state" not in cfg)
        if state_filter and ("unregistered" if unregistered else status) != state_filter:
            issues.extend(f"{slug}  {problem}" for problem in project_issues)
            continue
        shown += 1
        location = f"  → {locations[slug]}" if slug in locations else ""
        marker = ""
        if issue:
            marker = "  [项目状态待核对]"
        elif status and "project_state" in cfg:
            marker = "  [" + state_label(status, reason) + "]"
        elif unregistered:
            marker = "  [" + UNREGISTERED_STATE + "]"
        print(("* " if slug == active else "  ") + slug + "  " + title + marker + location)
        if show_next and project is not None:
            try:
                fields, saved, history_problems = project_summary_fields(
                    project, recovery_issues=project_issues, config=cfg)
                if project_issues:
                    print("    只读预览　显示仍可读取的项目记录。")
                if fields.get("goal"):
                    print("    目标　" + fields["goal"])
                print("    上次进展　" + fields["done"])
                from workspace_resume import condition
                caution = condition(fields.get("next", ""))
                if caution:
                    print("    交接提示　" + caution)
                next_label = "原定下一步" if unregistered or caution or status in ("paused", "done") else "下一步"
                print("    " + next_label + "　" + fields["next"])
                if fields.get("decisions"):
                    print("\n".join("    " + line for line in fields["decisions"].splitlines()))
                if project_issues and saved:
                    receipts = [f"projects/{slug}/deliverables/{name}/{receipt}" for _, name, receipt in latest_group(saved)]
                    print("    可定位的交付凭据　" + "、".join(receipts))
                if history_problems:
                    print(f"    交付待核对　{INCOMPLETE_HISTORY}{history_problems[0]}")
                    if len(history_problems) > 1:
                        print(f"    共有 {len(history_problems)} 处交付记录待核对，接续时可查看全部位置。")
            except (OSError, ValueError) as exc:
                project_issues.append(str(exc))
        if show_next and project_issues:
            issues.append(f"{slug} 的部分记录尚待恢复。")
            for problem in project_issues:
                print(f"    待恢复　{problem}")
        else:
            issues.extend(f"{slug}  {problem}" for problem in project_issues)
        if show_next and project is not None:
            print(f"    接续　{command} resume {slug}")
    if query and ids and not shown:
        selected_state = f"且状态为「{LIST_STATES[state_filter]}」" if state_filter else ""
        print(f"没有在目录名或可读标题中匹配「{find}」{selected_state}的项目。")
    elif state_filter and ids and not shown:
        print(f"没有可确认为「{LIST_STATES[state_filter]}」的项目。")
    if issues:
        raise ValueError("\n".join(issues))


def show_resume_route(root, project, location_error, command):
    """Explain what the next command will select after a named, read-only preview."""
    explicit = f"要写入 {project.name}，可在 checkpoint、import、register 或 publish 后加 --project {project.name}。"
    try:
        owner = project_at_cwd(root)
        implicit = existing_project(root, owner).name if owner else saved_name(root)
    except (OSError, ValueError) as exc:
        print("按名查看　无法确认省略项目名时的目标。" + explicit)
        if not location_error:
            print("  " + str(exc))
        return
    if implicit == project.name:
        return
    if owner:
        print(f"按名查看　从当前目录省略项目名时，会选中目录所属项目 {implicit}。")
        print(explicit + "也可以先进入上方列出的项目记录目录，再继续操作。")
    else:
        destination = (f"从这里省略项目名时，会选中工作区默认项目 {implicit}。"
                       if implicit else "工作区还没有默认项目。")
        print("按名查看　" + destination)
        print(explicit + "要切换工作区默认项目，运行")
        print(f"  {command} use {project.name}")


def resume(root, project, *, requested=None, checked_here=False):
    # A user can follow "进入原目录" before running any of this summary's commands.
    command = invocation(root, absolute=True)
    cfg, config_issue = preview_metadata(project)
    if cfg is None and requested is not None and os.path.normcase(requested) != os.path.normcase(project.name):
        raise ValueError(f"配置受损，无法按标题确认项目。请核对目录后用实际目录名 {project.name} 接续。{config_issue}")
    goal, goal_issue, _ = project_document(project, "TASK.md")
    goal = (goal or "").strip()
    if len(goal)>1400:goal=goal[:1400]+"\n… 完整目标见 TASK.md"
    available, problems=scan_versions(project)
    newest=latest_group(available)
    try:
        location = read_locations(root).get(project.name)
        location_error = None
    except (OSError, ValueError) as exc:
        location = None
        location_error = f"无法读取工作区的原目录登记。{exc}"
    raw_note, note_issue, note_refused = project_document(project, "HANDOFF.md")
    inputs, replacements, scope_issue = material_context(cfg or {})
    incomplete = [issue for issue in (config_issue, goal_issue, note_issue) if issue]
    if raw_note is None:
        note, current_decisions = "上次交接不可读，当前具名约定和原定下一步均待确认。", None
    else:
        note, current_decisions = recent_note(project, raw_note, [] if problems or incomplete else newest,
                                              location=location, location_error=location_error, replacements=replacements,
                                              fingerprint_command=(f"{command} verify --handoff --project {project.name}"
                                                                   if cfg else None))
    print(f"{cfg['title'] if cfg else project.name}  ·  {project}")
    status, reason, state_issue = project_state(cfg) if cfg is not None else (None, "", None)
    if state_issue:
        print("项目状态待核对　" + state_issue)
    elif status and "project_state" in cfg:
        print("项目状态　" + state_label(status, reason))
    if cfg is not None and (location is not None or available):
        print(f"现场核验与优先动作　{command} resume {project.name} --smart")
    if location_error:
        print("待处理  " + location_error)
    if requested is not None and not checked_here and cfg is not None:
        show_resume_route(root, project, location_error, command)
    try:
        from workspace_work import pending
        if pending(root, project.name):
            print("请先核对未完成记录和文件差异，避免重复执行上次交接中的下一步。")
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"私人进度未核验，请用 health 检查。{exc}")
    if incomplete:
        print("\n只读预览　以下内容来自这个目录里仍可读取的记录。")
        print("\n".join(incomplete))
    if goal:
        print("\n" + goal)
    print("\n" + note)
    if cfg is None:
        if location is not None:
            print(f"工作区登记的原目录　{location}")
        for _, name, receipt in available:
            print(f"可定位的交付凭据　deliverables/{name}/{receipt}")
        if problems:
            print(INCOMPLETE_HISTORY + "\n" + "\n".join(problems))
        if available or problems:
            print(f"按历史凭据只读核对所列文件　{command} verify --history --project {project.name}")
        print("可从 HANDOFF.md 查阅原始交接。恢复 project.json 后可对照全部现行登记依据。")
        return 2
    if not location_error:
        show_location(command, project, cfg, location)
    if scope_issue:
        print("待处理  " + scope_issue)
    shown_inputs = cfg.get("inputs", []) if scope_issue else inputs
    input_label = "当前有效的登记输入" if replacements else "登记的输入"
    for label, entries, key in ((input_label, shown_inputs, "inputs"), ("项目方法", cfg.get("methods", []), "methods")):
        if entries:
            print(f"\n{label}  "+"、".join(entries[:12]))
            if len(entries)>12:print(f"其余 {len(entries)-12} 项见 project.json 的 {key}。")
    if replacements:
        print("项目材料替换记录")
        for old, new in list(replacements.items())[:5]:
            print(f"  {old} → {new}")
        if len(replacements) > 5:
            print(f"  共 {len(replacements)} 条，完整登记见 project.json 的 input_replacements。")
    if problems:
        print("\n" + INCOMPLETE_HISTORY)
        print("\n".join(problems))
        if available:
            print("已读到交付时间的版本可单独核验")
            print("\n".join(version_choices(command, project, available)))
    elif len(newest)>1:
        print("\n多份正式版本的交付时间记录重叠。请选择要核验的版本。")
        print("\n".join(version_choices(command, project, newest)))
    elif available:
        _,name,receipt=available[0]
        print(f"\n最近正式版本  deliverables/{name}/\n运行凭据  deliverables/{name}/{receipt}")
        print(f"核验命令  {command} verify {name} --project {project.name}")
    else:
        print("\n尚无已登记的交付版本。")
    if len(available) > 1 or (available and problems):
        print(f"对照各版本的核验结果　{command} verify --history --project {project.name}")
    for _, name, receipt in newest:
        show_release_scope(project, name, receipt, inputs, replacements, current_decisions, cfg.get("methods", []))
    workflow=safe_child(root,"workflows/"+cfg["workflow"]+".md")
    show_work(project)
    missing_workflow = workflow_issue(root, cfg["workflow"])
    if missing_workflow:
        print("待处理  " + missing_workflow)
    else:
        print(f"本任务共用方法  {workflow}")
    for issue in structure_issues(project) + material_issues(project, cfg, replacements):
        print("待处理  " + issue)

    try:
        profile = profile_text(root, cfg)
    except (OSError, ValueError) as exc:
        print(f"待处理  本项目的能力配置未能加载，请运行 doctor 检查。{exc}")
    else:
        if profile:
            print("\n项目能力配置\n" + profile)
    return 2 if goal_issue or note_refused or location_error or state_issue else 0


def manage_profile(root, args):
    selections = {group: getattr(args, group) for group in PROFILE_GROUPS if getattr(args, group)}
    for group in args.clear:
        if group in selections:
            raise ValueError(f"{group} 在同一条命令中只能选择或清空一次。")
        selections[group] = []
    if args.list:
        if args.project or selections or args.inherit or args.add or args.remove:
            raise ValueError("--list 查看整个工作区的能力库，请单独使用。")
        print(catalog_text(root))
        return
    if selections or args.inherit or args.add or args.remove:
        selection = write_selection(root, args.project)
        project = selection.project
        with workspace_lock(root):
            check_write_selection(root, selection)
            text = update_profile(root, project, selections, args.inherit, add=args.add, remove=args.remove)
    else:
        project = selected(root, args.project)
        text = profile_text(root, metadata(project))
    print(f"项目位置　{project}")
    print(text or "当前项目尚未选用能力。用 profile --list 查看可选项。")


def checkpoint_request_id(project, args):
    def text(value):
        return (value or "").strip().replace("\r\n", "\n").replace("\r", "\n")

    values = [project.name, text(args.done), text(args.checked), text(args.next), text(args.decision),
              args.decision_key.lower() if args.decision_key else None,
              args.retire_decision.lower() if args.retire_decision else None,
              [path.replace("\\", "/") for path in args.evidence],
              [repo_evidence_name(path) for path in args.repo_evidence]]
    if args.fingerprint:
        values.append("SHA-256")
    return sha256(json.dumps(values, ensure_ascii=True, separators=(",", ":")).encode("ascii")).hexdigest()


def report_saved(message):
    """Complete all storage updates before acknowledging a successful command."""
    try:
        print(message, flush=True)
    except OSError:
        print(message, file=sys.stderr, flush=True)
        if __name__ == "__main__" and sys.stdout is sys.__stdout__:
            # A failed buffered flush is retried at interpreter shutdown. Our durable
            # receipt has reached stderr; keep that final retry from changing exit 0 to 120.
            with open(os.devnull, "wb") as discard:
                os.dup2(discard.fileno(), sys.stdout.fileno())


def checkpoint(project, args, *, location):
    for key in ("done","next","checked"):
        if not getattr(args,key).strip():raise ValueError("完成进展、核验情况和下一步均需有内容。")
    path=safe_child(project,"HANDOFF.md")
    if not path.is_file():raise ValueError("缺少 HANDOFF.md，请先恢复交接文件。")
    original = regular(path).read_bytes()
    try:
        previous = original.decode("utf-8")
    except UnicodeDecodeError:
        raise ValueError("HANDOFF.md 需要 UTF-8 编码。请先保留原文件，用编辑器另存为 UTF-8 后重试。") from None
    request_id = checkpoint_request_id(project, args)
    if not args.repeat:
        match = saved_checkpoint(previous, request_id)
        if match:
            from workspace_decisions import matching_stamp
            extra = ""
            if getattr(args, "record", None) and matching_stamp(match)[2] not in args.receipts:
                extra = (f" 本任务未同步此交接或旧记录缺少凭据。请先核对 records show {args.record}，"
                         "仅在仍需补记时按最新事实使用 records progress。")
            return False, (f"相同交接已保存于 {match.date}，见 {path} 第 {match.start_line} 行。"
                           "后续进展保留。若是内容完全相同的一次新观察，可添加 --repeat。" + extra)
    changed_key = args.decision_key or args.retire_decision
    if changed_key and hasattr(args, "prior_decisions"):
        from workspace_work import decision_versions
        from workspace_decisions import normalized_key
        key = normalized_key(changed_key)
        now = decision_versions(previous)
        prior = args.prior_decisions
        if prior is None or now is None or prior.get(key) != now.get(key):
            raise ValueError(f"约定 [{key}] 已在其他交接中变化或尚未核实。先查 decisions {project.name}，"
                             f"核实后用 records progress {args.record} --text 核对结果 --next 下一步 更新进度。")
    evidence=[]
    for entry in args.evidence:
        source=safe_child(project,entry)
        if not source.is_file():raise ValueError(f"依据不存在：{entry}。先保存文件，或更正相对路径。")
        evidence.append(source.relative_to(project).as_posix())
    reference_fields = []
    if location:
        from workspace_decisions import GIT_FIELD
        from workspace_resume import git_info, git_marker
        git = git_info(location)
        if git:
            reference_fields.append(GIT_FIELD + inline_json(git_marker(git)))
    repo_files = []
    if args.repo_evidence:
        repo_files = repo_evidence_paths(location, args.repo_evidence)
        reference_fields.append(REPO_EVIDENCE + inline_json(repo_files))
    if args.fingerprint:
        from workspace_evidence import snapshot_field

        reference_fields.append(snapshot_field(project, location, evidence, repo_files))
    decision = []
    if args.retire_decision:
        decision.append(decision_line(previous,args.retire_decision,args.decision or "",retire=True))
    elif args.decision_key:
        decision.append(decision_line(previous,args.decision_key,args.decision or ""))
    elif args.decision and args.decision.strip():
        decision.append("决定与理由　"+checkpoint_text(args.decision))
    parts=[f"## 接续记录 · {timestamp(precise=True)}",f"已完成　{checkpoint_text(args.done)}",
           *decision,f"已核验　{checkpoint_text(args.checked)}",
           *([evidence_field(evidence)] if evidence else []),
           *reference_fields,
           f"下一步　{checkpoint_text(args.next)}"]
    line_ending = re.search(r"\r\n|[\r\n]", previous)
    newline = line_ending.group() if line_ending else "\n"
    separator = ""
    fence = unclosed_handoff_fence(previous)
    if fence:
        separator = ("" if previous.endswith(("\r", "\n")) else newline) + fence + newline * 2
    elif previous.lstrip("\ufeff") and not previous.endswith(newline * 2):
        separator = newline if previous.endswith(("\r", "\n")) else newline * 2
    from workspace_decisions import CHECKPOINT_STAMP
    stamped = stamped_checkpoint(parts, request_id)
    args.receipt = CHECKPOINT_STAMP.fullmatch(stamped.split("\n", 2)[1])[2]
    addition = re.sub(r"\r\n|[\r\n]", newline, stamped) + newline
    atomic_text(path, previous + separator + addition, expected_bytes=original)
    return True, f"交接已保存到 {path}"


def show_unregistered_materials(root, project, inputs):
    from workspace_sources import unregistered_materials

    candidates = unregistered_materials(project, inputs)
    if not candidates:
        print(f"{project.name} 的 materials/ 中未发现尚未登记的普通文件。")
        return
    print(f"{project.name} 的 materials/ 中有 {len(candidates)} 份文件尚未登记。"
          "确认属于项目依据后，可选择相应的登记命令。")
    if os.name == "nt":
        def quote(value):
            return "'" + str(value).replace("'", "''") + "'"
        # Pass arbitrary filenames directly to Python, without another round of batch-file expansion.
        command = f"& {quote(sys.executable)} -X utf8 -B {quote(ENGINE / 'ws.py')} --root {quote(root)}"
    else:
        from shlex import quote
        command = invocation(root, absolute=True)
    for relative in candidates:
        print(f"  {command} register --project {project.name} --input {quote(relative)}")


def doctor(root, name=None, *, migrated_from=None, unregistered=False):
    issues=[]
    checks=0
    if not safe_child(ENGINE, "workspace_bootstrap.py").is_file():
        raise ValueError(f"当前工具目录 {ENGINE} 缺少 workspace_bootstrap.py。请从完整的工具目录运行。")
    from workspace_bootstrap import DISTRIBUTION
    tool_files = [entry for entry in DISTRIBUTION
                  if entry.endswith((".py", ".cmd")) or entry == "capabilities.example.json"]
    for entry in tool_files:
        checks += 1
        if not safe_child(ENGINE, entry).is_file():
            issues.append(f"当前工具目录 {ENGINE} 缺少 {entry}。请从完整的工具目录运行。")
    if root != ENGINE:
        print(f"当前工具　{ENGINE}\n检查的工作区　{root}")
        print(f"若要迁移本机安装，请参阅 {ENGINE / 'README.md'} 的“迁移已有工作区”。")
    for entry in ("AGENTS.md", "README.md", "STATUS.md"):
        checks+=1
        if not safe_child(root,entry).is_file():issues.append(f"工作区资料缺失：{root / entry}。请从保留的副本恢复。")
    catalog = None
    try:
        catalog = load_catalog(root)
        if name is None:
            catalog_text(root, catalog=catalog, strict=True)
    except (ValueError, OSError) as exc:
        issues.append(str(exc))
    if name is None:
        inspect = project_ids(root)
        try:
            saved_name(root)
        except (ValueError, OSError) as exc:
            issues.append(str(exc))
    else:
        inspect = [named_project(root, name).name]
    locations = read_locations(root)
    if name is None:
        for slug in locations.keys() - set(inspect):
            issues.append(f"原目录仍关联 {slug}，但对应的项目记录缺失。请核对 projects/ 与 workspace.json。")
    used_workflows = set()
    for slug in inspect:
        try:
            project=project_path(root,slug)
            cfg=metadata(project)
            _, _, state_issue = project_state(cfg)
            if state_issue:
                issues.append(f"{slug}  {state_issue}")
            _, replacements, scope_issue = material_context(cfg)
            if scope_issue:
                issues.append(f"{slug}  {scope_issue}")
            if slug in locations:
                checks += 1
                issue = location_issue(locations[slug])
                if issue:
                    issues.append(f"{slug}  {issue}")
            elif cfg.get("external_work") and migrated_from is None:
                print(f"原目录提示　{slug} 在本机尚未关联。按名查看项目记录可直接继续。"
                      "需要从原目录接续或核对原目录依据时运行")
                print("  " + link_instruction(invocation(root), slug))
            used_workflows.add(cfg["workflow"])
            if catalog is not None:
                try:
                    profile_text(root, cfg, catalog=catalog, strict=True)
                except (OSError, ValueError) as exc:
                    issues.extend(f"{slug}  {detail}" for detail in str(exc).splitlines())
            checks += len(PROJECT_DIRS)
            issues.extend(f"{slug}  {message}" for message in structure_issues(project))
            for entry in ("TASK.md","HANDOFF.md"):
                checks+=1
                if not safe_child(project,entry).is_file():issues.append(f"{slug} 缺少 {entry}，请从项目备份恢复。")
            checks+=len(cfg.get("inputs",[]))+len(cfg.get("methods",[]))
            issues.extend(f"{slug}  {message}" for message in material_issues(project, cfg, replacements))
            pending = []
            _, problems = scan_versions(project, pending=pending)
            issues.extend(f"{slug}/{problem}" for problem in problems)
            if pending:
                print(f"{slug} 有交付暂存目录，可能正在发布，也可能是上次中断后留下的。")
                for staging in sorted(pending):
                    print(f"  {slug}/deliverables/{staging}")
                print("请先确认发布进程是否结束。若原版本尚未发布，可重试原 publish 命令。")
            if unregistered:
                show_unregistered_materials(root, project, cfg.get("inputs", []))
        except (OSError,ValueError) as exc:issues.append(f"{slug}  {exc}")
    for workflow in sorted(used_workflows):
        checks += 1
        message = workflow_issue(root, workflow)
        if message:
            issues.append(message)
    if migrated_from is not None:
        try:
            source = checked_root(migrated_from)
            lines, needs_review = migration_routes(root, source, inspect, project_ids(source), invocation(root),
                                                   only=inspect[0] if name is not None else None)
            print("\n".join(lines))
            if needs_review:
                issues.append("接续位置存在待确认的差异，请核对上方默认项目和原目录说明。")
        except (OSError, ValueError) as exc:
            issues.append(f"迁移对照未完成　{exc}")
    if issues:raise ValueError("\n".join(issues))
    print(f"核心检查通过。{len(inspect)} 个项目，{checks} 项文件与方法引用。")
    print("可选平台未启用。运行资料分析和接续命令只需本地 Python。")


def parser(argv=None):
    p=argparse.ArgumentParser(description="本地 AI 工作区 · 项目、接续与交付")
    p.add_argument("--root",type=Path,help="显式指定工作区根目录。默认从当前位置识别，空间外使用启动器所在位置。")
    sub=p.add_subparsers(dest="action",required=True)
    from workspace_runtime import register
    if register(sub, sys.argv[1:] if argv is None else argv) == "hook":
        return p
    init=sub.add_parser("init",help="初始化一个独立工作区")
    init.add_argument("directory",type=Path)
    init.add_argument("--with-example",action="store_true",help="随附已校验的合成分析示例")
    new=sub.add_parser("new",help="创建并选中项目")
    new.add_argument("name")
    new.add_argument("--title",default="")
    new.add_argument("--goal",default="")
    new.add_argument("--workflow",choices=WORKFLOWS,help="analysis 用于数据分析，brief 用于资料整理，code 用于软件开发")
    new.add_argument("--example",action="store_true",help="使用自习室合成数据和分析方法")
    link = sub.add_parser("link", help="按名字关联已有目录，已开启推送保护时一并安装本机 Git 钩子")
    link.add_argument("project", help="工作区项目名，可沿用已有记录或新建")
    link.add_argument("directory", type=Path, help="原项目目录")
    link.add_argument("--workflow", choices=WORKFLOWS, help="指定项目工作流，软件开发可用 code")
    link.add_argument("--replace", action="store_true", help="项目搬家后更新已经登记的位置")
    unlink = sub.add_parser("unlink", help="解除原目录关联，保留项目记录和原目录")
    unlink.add_argument("project")
    guide = sub.add_parser("guide", help="打印可放入原项目 AGENTS.md 的接续指引")
    guide.add_argument("project")
    log = sub.add_parser("log", help="回看项目的历次交接，可按字词定位原记录")
    log.add_argument("project", nargs="?")
    log.add_argument("--find", metavar="字词", help="按正文或日期查找")
    log.add_argument("--limit", type=int, default=5, help="最多显示的交接条数，默认 5")
    projects = sub.add_parser("list", help="列出项目")
    projects.add_argument("--next", action="store_true", dest="show_next", help="同时查看每个项目的进展、下一步和接续命令")
    projects.add_argument("--state", choices=LIST_STATES, help="按已登记状态或 unregistered 未登记筛选。")
    projects.add_argument("--find", metavar="字词", help="按目录名或显示标题查找字面片段，忽略大小写。")
    state = sub.add_parser("state", help="查看或设置项目的进度状态。工作区默认项目由 use 选择。")
    state.add_argument("project", nargs="?", help="目录名或完整标题，省略时沿用当前项目。")
    state.add_argument("--set", dest="new_state", choices=PROJECT_STATES,
                       help="active 进行中，paused 已暂停，done 已完成。")
    state.add_argument("--reason", help="等待条件或状态原因，使用一行文字。")
    add_catalog_commands(sub)
    profile = sub.add_parser("profile", help="查看能力库或配置项目使用的技能、角色与设置。")
    profile.add_argument("project", nargs="?", help="项目目录名，省略时沿用 resume 的选择顺序。")
    profile.add_argument("--list", action="store_true", help="列出工作区能力库和默认选择。")
    for flag, group in (("--skill", "skills"), ("--role", "roles"), ("--setting", "settings")):
        profile.add_argument(flag, dest=group, action="append", metavar="ID",
                             help=f"替换本项目的{PROFILE_GROUPS[group]}选择，可重复列出多个 ID。")
    profile.add_argument("--clear", choices=tuple(PROFILE_GROUPS), action="append", default=[],
                         help="清空本项目选用的某类能力。")
    profile.add_argument("--inherit", choices=tuple(PROFILE_GROUPS), action="append", default=[],
                         help="将某类能力恢复为工作区默认。")
    profile.add_argument("--add", action="append", nargs=2, metavar=("类别", "ID"), default=[],
                         help="在当前选择中增加一项技能、角色或设置。类别用 skills、roles 或 settings，可重复。")
    profile.add_argument("--remove", action="append", nargs=2, metavar=("类别", "ID"), default=[],
                         help="从当前选择中移除指定 ID。类别用 skills、roles 或 settings，可重复。")
    status=sub.add_parser("status",help="查看根目录状态摘要")
    status.add_argument("--refresh", action="store_true", help="从项目文件刷新活动项目摘要")
    use=sub.add_parser("use",help="指定在工作区根目录默认接续的项目")
    use.add_argument("project")
    resume_cmd = sub.add_parser("resume", help="读取目标、交接和最新成果")
    resume_cmd.add_argument("project", nargs="?")
    resume_cmd.add_argument("--here", action="store_true", help="核对当前目录与项目匹配后才读取交接")
    resume_cmd.add_argument("--smart", action="store_true", help="核验交接和正式成果，结合对话与 Git 给出下一步")
    resume_cmd.add_argument("--json", action="store_true", help="输出智能接续的结构化结果，隐含 --smart")
    sub.add_parser("decisions", help="查看有效约定及有日期的决定历史").add_argument("project", nargs="?")
    check = sub.add_parser("doctor", help="检查项目结构和依据，可与旧工作区比较项目位置")
    check.add_argument("project", nargs="?")
    check.add_argument("--migrated-from", type=Path, metavar="旧工作区", help="只读核对已迁项目的原目录关联和默认项目")
    check.add_argument("--unregistered", action="store_true", help="只读列出 materials/ 中尚未登记的普通文件及可选登记命令")
    cp=sub.add_parser("checkpoint",help="记录进展、依据、决定与下一步")
    cp.add_argument("--done",required=True)
    cp.add_argument("--checked",required=True)
    cp.add_argument("--next",required=True)
    cp.add_argument("--decision")
    instruction=cp.add_mutually_exclusive_group()
    instruction.add_argument("--decision-key",help="给长期有效的约定一个短键，复用此键可替换约定")
    instruction.add_argument("--retire-decision",help="取消一项已有的具名约定，可用 --decision 说明原因")
    cp.add_argument("--evidence",action="append",default=[])
    cp.add_argument("--repeat",action="store_true",help="把内容完全相同的一次新观察另记为新交接")
    cp.add_argument("--fingerprint",action="store_true",help="读取此次点名的依据，保存可供下次核对的 SHA-256")
    cp.add_argument("--repo-evidence",action="append",default=[],metavar="相对路径",
                    help="登记原项目目录中的现有文件，只保存相对路径，可重复")
    cp.add_argument("--project")
    reg=sub.add_parser("register",help="登记本项目已保存的原始材料和方法")
    reg.add_argument("--project")
    reg.add_argument("--input",action="append",default=[],help="已放在 materials/ 中的原件，可重复")
    reg.add_argument("--method",action="append",default=[],help="项目内部实际使用的方法文件，可重复")
    relation=reg.add_mutually_exclusive_group()
    relation.add_argument("--replaces",action="append",default=[],metavar="旧材料",
                          help="当前 --input 新材料明确替代的一份已登记材料，保留旧原件")
    relation.add_argument("--undo-replacement",action="append",default=[],metavar="旧材料",
                          help="解除指定旧材料的直接替换关系，保留两份材料")
    intake=sub.add_parser("import",help="复制一份原件到项目并登记，遇到不同内容的重名文件会停下")
    intake.add_argument("file",type=Path,help="明确选择的原件文件")
    intake.add_argument("--as",dest="as_name",help="相对于 materials/ 的新名称，可包含日期子目录")
    intake.add_argument("--project")
    pub=sub.add_parser("publish",help="把已核对的工作文件作为新版本交付到本地")
    pub.add_argument("version")
    pub.add_argument("--project")
    pub.add_argument("--file",action="append",required=True)
    basis=pub.add_mutually_exclusive_group(required=True)
    basis.add_argument("--source",action="append",help="此版实际用到的一份材料或方法，可重复")
    basis.add_argument("--registered",action="store_true",help="此版使用全部当前有效的登记材料和全部登记方法")
    pub.add_argument("--check",required=True)
    pub.add_argument("--note",required=True)
    ver=sub.add_parser("verify",help="核验成果和依据的指纹")
    ver.add_argument("version",nargs="?")
    ver.add_argument("--history",action="store_true",help="逐版核验并汇总各版本的成果和所列依据")
    ver.add_argument("--handoff",action="store_true",help="核对最新交接中主动保存的依据指纹")
    ver.add_argument("--project")
    ver.add_argument("--method-copy",action="append",default=[],help="核对交付时保存的旧方法文件，可重复")
    for op in ("checkpoint", "publish", "verify", "import", "register"):
        sub.choices[op].add_argument("--record", help="同时将实际结果记到本项目的指定活动任务")
    return p


def main(argv=None):
    args=parser(argv).parse_args(argv)
    try:
        if args.action=="init":
            from workspace_bootstrap import init_workspace
            print("工作区就绪　"+init_workspace(ENGINE,args.directory,args.with_example))
            return 0
        if args.action == "hook":
            return args.extension(None, args) or 0
        root=command_root(args.root)
        read_state(root, check_active=False)
        if hasattr(args, "extension"):
            return args.extension(root, args) or 0
        if args.action=="doctor":
            doctor(root,args.project,migrated_from=args.migrated_from,unregistered=args.unregistered)
        elif args.action=="link":
            link_project(root, args.project, args.directory, args.replace, args.workflow)
        elif args.action=="unlink":
            with workspace_lock(root):
                from workspace_connect import guard_rebind
                guard_rebind(root, args.project)
                from workspace_push import before_detach
                before_detach(root, args.project)
                old = unbind_location(root, args.project)
            print(f"已解除 {args.project} 的原目录关联　{old}" if old else f"{args.project} 尚无原目录关联。")
        elif args.action=="profile":
            manage_profile(root,args)
        elif args.action=="catalog":
            print(manage_catalog(root, args, project_ids, invocation(root, absolute=True)))
        elif args.action=="status":
            if args.refresh:
                with workspace_lock(root):
                    refresh_status(root)
            print(safe_child(root,"STATUS.md").read_text(encoding="utf-8-sig").strip())
        elif args.action=="list":
            list_projects(root, show_next=args.show_next, state_filter=args.state, find=args.find)
        elif args.action=="state":
            unregistered = False
            if args.new_state is None:
                if args.reason is not None:
                    raise ValueError("--reason 需与 --set 一起使用。")
                project = routed_project(root, args.project)
                config = metadata(project)
                status, reason, issue = project_state(config)
                unregistered = "project_state" not in config
                if issue:
                    raise ValueError(f"{project.name} 的项目状态待核对。{issue} "
                                     "确认后可用 state 项目名 --set 状态 修复。")
            else:
                selection = write_selection(root, args.project)
                with workspace_lock(root):
                    check_write_selection(root, selection)
                    project = selection.project
                    status = args.new_state
                    reason, changed = set_project_state(project, status, args.reason)
                    if changed and read_state(root, check_active=False).get("active") == project.name:
                        update_after_save(root)
            label = UNREGISTERED_STATE if unregistered else state_label(status, reason)
            print(f"项目状态　{project.name}　{label}\n工作区记录　{project}")
        elif args.action=="new":
            from workspace_bootstrap import new_project
            with workspace_lock(root):
                project=new_project(root,args.name,args.title or args.name,args.goal,args.example,args.workflow)
                try:
                    set_active(root,project.name)
                except (OSError, ValueError) as exc:
                    raise ValueError(f"项目已创建在 {project}。选择当前项目时遇到问题：{exc} "
                                     f"用 {invocation(root)} use {project.name} 接续。") from None
                update_after_save(root)
            print(f"项目已创建并选中　{project}\n接续入口　{invocation(root)} resume {project.name}")
        elif args.action=="use":
            selection = write_selection(root, args.project)
            project = selection.project
            with workspace_lock(root):
                check_write_selection(root, selection)
                set_active(root,project.name)
                update_after_save(root)
            print(f"当前项目　{project.name}（{project}）")
        elif args.action=="resume":
            project = routed_project(root, args.project, require_here=args.here)
            if args.smart or args.json:
                from workspace_resume import collect, render
                data = collect(root, project)
                print(json.dumps(data, ensure_ascii=False) if args.json else render(data))
                return 0
            return resume(root, project, requested=args.project, checked_here=args.here)
        else:
            if args.action in ("import", "register", "checkpoint", "publish"):
                selection = write_selection(root, args.project, repo_evidence=args.action == "checkpoint")
                project = selection.project
            elif args.action == "verify" and args.history:
                project = routed_project(root, args.project)
            else:
                project = selected(root, args.project)
            if args.root is not None and args.action in ("import","register","verify","decisions"):
                print(f"项目位置　{project}")
            if args.action in ("import", "register", "checkpoint", "publish") and not args.record:
                from workspace_work import current_record
                args.record = current_record(root, project)
            if getattr(args, "record", None):
                from workspace_work import match_record
                if not match_record(root, project, args.record):
                    raise ValueError("记录编号与本项目的进行中任务不符。")
            if args.action=="guide":
                print(project_guide(root, project))
            elif args.action in ("log", "decisions"):
                note, issue, _ = project_document(project, "HANDOFF.md")
                if issue:
                    raise ValueError(issue)
                if args.action == "log":
                    print(f"项目交接　{project / 'HANDOFF.md'}")
                    print(log_text(note, find=args.find, limit=args.limit))
                else:
                    print(render_decisions(note, full=True))
            elif args.action=="import":
                from workspace_intake import import_material
                received=import_material(root,project,args.file,args.as_name,
                                         confirm_target=lambda: check_write_selection(root, selection))
                label="已接收" if received["copied"] else "相同原件已存在"
                print(f"{label}　{received['path']}\nSHA-256　{received['sha256']}")
            elif args.action=="register":
                from workspace_sources import register_sources
                if len(args.replaces) > 1 or len(args.undo_replacement) > 1:
                    raise ValueError("一次只能指定一份旧材料。如有多条替换关系，请逐条登记。")
                with workspace_lock(root):
                    check_write_selection(root, selection)
                    result=register_sources(project,args.input,args.method,
                                            replaces=next(iter(args.replaces),None),
                                            undo_replacement=next(iter(args.undo_replacement),None))
                    if "replacement" in result and read_state(root, check_active=False).get("active") == project.name:
                        update_after_save(root)
                for key,label in (("added","新增"),("unchanged","已登记")):
                    for role,title in (("inputs","材料"),("methods","方法")):
                        for path in result[key][role]:
                            print(f"{label}{title}　{path}")
                for group in result["same_names"]:
                    print("文件同名，已按完整路径区分　"+"、".join(group["paths"]))
                if "replacement" in result:
                    print(result["replacement"])
            elif args.action=="checkpoint":
                from workspace_work import checkpoint_task, project_mark, notify_progress
                with workspace_lock(root, wait=2):
                    check_write_selection(root, selection)
                    checkpoint_task(root, project, args)
                    active = read_state(root, check_active=False).get("active")
                    written, notice = checkpoint(project, args, location=selection.directory)
                    if written and args.record:
                        args.checkpoint_mark = project_mark(project)
                    if written and active == project.name:
                        update_after_save(root)
                    if written:
                        # Another checkpoint must not slip between the note and its
                        # task receipt. Both files still have independent crash recovery.
                        notify_progress(root, project, args.action, args, lock_held=True)
                report_saved(notice)
                return 0
            elif args.action=="publish":
                publish_project(root, selection, args)
            elif args.action=="verify":
                result = verify_project(root, project, args)
                if result:
                    return result
            if args.action in ("publish", "import", "register") or (
                    args.action == "verify" and getattr(args, "record", None)):
                from workspace_work import notify_progress
                notify_progress(root, project, args.action, args)
        return 0
    except (OSError,ValueError) as exc:
        print(f"未完成　{exc}",file=sys.stderr)
        return 2


if __name__=="__main__":
    if os.name=="nt" and not os.environ.get("PYTHONIOENCODING"):
        for stream in (sys.stdout,sys.stderr):
            if not stream.isatty():stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
