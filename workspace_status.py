"""Refresh only the marked current-project block in the human-owned STATUS.md."""
from contextlib import ExitStack
from datetime import datetime
from html import escape
from io import TextIOWrapper
import os
from pathlib import Path
import re
import stat

from workspace_common import (
    atomic_text, linked, metadata, project_path, project_state, read_state, safe_child, state_label, validate_slug,
)
from workspace_decisions import LEGACY_SECTIONS, SUMMARY_FIELD, latest_handoff, render_decisions
from workspace_sources import handoff_material_note, material_context


BEGIN = "<!-- workspace-status:begin -->"
END = "<!-- workspace-status:end -->"


def regular(path):
    if linked(path) or not path.is_file() or path.stat().st_nlink > 1:
        raise ValueError(f"缺少独立的普通文件 {path.name}，请核对文件位置及链接。")
    return path


def time_window(value):
    """Earliest and latest instants represented by the recorded ISO date and clock precision."""
    start = datetime.fromisoformat(value)
    if start.utcoffset() is None:
        raise ValueError("时间记录需要时区。")
    date = re.match(r"\d{4}-?(?:W\d{2}(?:-?\d)?|\d{2}-?\d{2})", value)
    # datetime.fromisoformat has already validated the separator and UTC offset.
    clock = re.split(r"[+Z-]", value[date.end() + 1:], maxsplit=1)[0]
    whole, *fraction = re.split(r"[.,]", clock, maxsplit=1)
    length = len(whole.replace(":", ""))
    if not fraction and length == 2:
        return start, start.replace(minute=59, second=59, microsecond=999999)
    if not fraction and length == 4:
        return start, start.replace(second=59, microsecond=999999)
    digits = min(6, len(fraction[0])) if fraction else 0
    unit = 10 ** (6 - digits)
    end = start.replace(microsecond=(start.microsecond // unit + 1) * unit - 1)
    return start, end


def version_entry(folder, name):
    """Read the receipt time without opening an output or running project code."""
    from workspace_delivery import open_input, read_receipt

    directory = safe_child(folder, name)
    if not directory.is_dir():
        return None
    validate_slug(name)
    receipts = [safe_child(directory, f) for f in ("manifest.json", "receipt.json")]
    present = [p for p in receipts if p.exists()]
    if not present:
        raise ValueError("缺少完整凭据（manifest.json 或 receipt.json）。")
    if len(present) != 1:
        raise ValueError("有两份不同的交付凭据，请先核对来源。")
    filename = present[0].name
    with ExitStack() as stack:
        stream = open_input(stack, set(), folder, f"{name}/{filename}")
        data = read_receipt(stream, filename)
    try:
        at = time_window(data["created_at"])
    except (ValueError, TypeError, KeyError):
        raise ValueError(f"{filename} 缺少带时区的交付时间，请核对凭据。") from None
    return at, name, filename


def scan_versions(project, *, pending=None):
    """Keep readable dates and per-version problems so an unreadable sibling cannot hide them."""
    result, problems = [], []
    try:
        folder = safe_child(project, "deliverables")
        if not folder.exists():
            return result, problems
        if not folder.is_dir():
            raise ValueError("应为项目内的成果目录。")
        for entry in folder.iterdir():
            if entry.name.startswith("."):
                if pending is not None and entry.name.startswith(".pending-"):
                    try:
                        info = entry.lstat()
                    except OSError:
                        continue
                    if stat.S_ISDIR(info.st_mode) and not getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                        pending.append(entry.name)
                continue
            try:
                record = version_entry(folder, entry.name)
            except (OSError, ValueError) as exc:
                problems.append(f"deliverables/{entry.name}　{exc}")
            else:
                if record:
                    result.append(record)
    except (OSError, ValueError) as exc:
        problems.append(f"deliverables/　{exc}")
    return sorted(result, reverse=True), sorted(problems)


INCOMPLETE_HISTORY = "部分交付记录无法读取，暂不能确定最近正式版本。"


def latest_group(available):
    """Any version whose recorded window reaches the newest start could be latest."""
    if not available:
        return []
    newest_start = available[0][0][0]
    return [item for item in available if item[0][1] >= newest_start]


def one_line(text, limit=150, *, markdown=True):
    # A project-relative Markdown link would point to a different file in the
    # workspace root. Show its label and emit only our own root-relative links.
    text = re.sub(r"!?\[([^\]\n]+)\]\([^)\n]*\)", r"\1", text)
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    if markdown:
        return re.sub(r"([\\`*_\[\]])", r"\\\1", escape(text, quote=False))
    return text


def handoff_fields(checkpoint, *, markdown=True, limit=150):
    fields = {}
    section = None
    for raw in checkpoint.prose():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            section = LEGACY_SECTIONS.get(line)
            continue
        label = SUMMARY_FIELD.match(line)
        if label:
            key = "next" if label[1] == "下一步" else "done"
            fields[key] = one_line(label[2], limit=limit, markdown=markdown)
            section = None
        elif section:
            fields.setdefault(section, one_line(line, limit=limit, markdown=markdown))
            section = None
    return fields


def compare_handoff(checkpoint, latest):
    """Return unrecorded newer versions separately from versions of uncertain order."""
    if checkpoint.date is None:
        body = "\n".join(checkpoint.prose())
        starter = "**当前状态**　已建项目" in body and "尚无本项目的正式成果" in body
        return ([name for _, name, _ in latest] if starter else []), []
    try:
        first, end = time_window(checkpoint.date)
    except ValueError:
        return [], []
    newer, uncertain = [], []
    references = [entry.replace("\\", "/") for entry in checkpoint.evidence()]
    for (release_first, release_end), name, _ in latest:
        if any(os.path.normcase(path).startswith(os.path.normcase(f"deliverables/{name}/")) for path in references):
            continue
        if end < release_first:
            newer.append(name)
        elif release_end >= first:
            uncertain.append(name)
    return newer, uncertain


def uncertain_order(names):
    return f"交接和正式版本 {'、'.join(names)} 的时间记录重叠，无法判断先后。请对照交接中的依据与交付凭据。"


def release_next(name):
    return f"先核验已保存的 {name}，再把实际完成事项、依据和下一步补记到项目交接。"


def project_document(project, name, *, limit=-1):
    """Return safe text, an optional diagnostic and whether access to this file was refused."""
    from workspace_delivery import open_input

    target = project / name
    try:
        # Distinguish a missing document (a recoverable handoff) from a forbidden read.
        safe_child(project, name).lstat()
        with ExitStack() as stack:
            raw = open_input(stack, set(), project, name)
            reader = stack.enter_context(TextIOWrapper(raw, encoding="utf-8-sig"))
            return reader.read(limit), None, False
    except FileNotFoundError:
        return None, f"缺少 {target}。请从项目备份恢复 {name}。", False
    except UnicodeDecodeError:
        return None, f"{target} 需要 UTF-8 编码，请核对保留的副本后另存为 UTF-8。", False
    except (ValueError, OSError) as exc:
        return None, f"无法读取 {target}。{exc} 请核对文件类型和读取权限。", True


def project_summary_fields(project, *, markdown=False, recovery_issues=None, config=None):
    """Use the latest handoff and release dates, independent of the default project."""
    if recovery_issues is None:
        regular(safe_child(project, "TASK.md"))
        goal, goal_issue = None, None
    else:
        goal, goal_issue, _ = project_document(project, "TASK.md", limit=1401)
    note, note_issue, _ = project_document(project, "HANDOFF.md")
    document_issues = [issue for issue in (goal_issue, note_issue) if issue]
    if recovery_issues is None and document_issues:
        raise ValueError("\n".join(document_issues))
    if recovery_issues is not None:
        recovery_issues.extend(document_issues)
    partial = bool(document_issues) or config is None
    checkpoint = latest_handoff(note) if note is not None else None
    fields = handoff_fields(checkpoint, markdown=markdown) if checkpoint is not None else {}
    if partial and goal:
        fields["goal"] = one_line(goal, markdown=markdown)
    if partial and note:
        fields["decisions"] = render_decisions(note)
    saved, problems = scan_versions(project)
    latest = latest_group(saved)
    newer, uncertain = (compare_handoff(checkpoint, latest)
                        if checkpoint is not None and not problems and not partial else ([], []))
    if newer:
        names = "、".join(newer)
        fields = {"done": f"正式版本 {names} 已保存，最新交接尚待补记。", "next": release_next(names)}
    if uncertain:
        fields["next"] = (fields.get("next", "") + " " + uncertain_order(uncertain)).strip()
    fields.setdefault("done", "无法读取上次交接。" if note_issue else "请查阅项目交接中的进展说明。")
    fields.setdefault("next", "请先恢复 HANDOFF.md，再确认原定下一步。" if note_issue else "请在项目交接中补记下一条可执行动作。")
    if config and config.get("input_replacements") and not newer:
        _, replacements, issue = material_context(config)
        alert = issue or handoff_material_note(checkpoint, replacements)
        if alert:
            fields["next"] = one_line(alert, limit=650, markdown=markdown) + " " + fields["next"]
    return fields, saved, problems


def summary(root):
    regular(safe_child(root, "workspace.json"))
    active = read_state(root).get("active")
    if active is None:
        return ("**当前项目**　尚未选中项目。\n\n"
                "**下一步**　运行 `ws.cmd list` 查看项目，使用 `ws.cmd use 项目名` 选择项目，"
                "或用 `ws.cmd new 项目名` 创建项目。")
    project = project_path(root, active)
    regular(safe_child(project, "project.json"))
    config = metadata(project)
    title = one_line(config["title"], limit=80)
    fields, saved, problems = project_summary_fields(project, markdown=True, config=config)
    relative = project.relative_to(root).as_posix()
    latest = latest_group(saved)
    if problems:
        details = [INCOMPLETE_HISTORY, *(one_line(issue, limit=400) for issue in problems)]
        for _, name, receipt in saved:
            details.append(f"[{name}]({relative}/deliverables/{name}/{receipt}) 可单独核验　"
                           f"`.\\ws.cmd verify {name} --project {active}`")
        release = "\n\n".join(details)
    elif len(latest) > 1:
        release = "交付时间记录重叠，可能的最近版本有 " + "、".join(
            f"[{name}]({relative}/deliverables/{name}/{receipt})" for _, name, receipt in latest)
    elif saved:
        _, name, receipt = saved[0]
        release = f"[{name}]({relative}/deliverables/{name}/) · [交付凭据]({relative}/deliverables/{name}/{receipt})"
    else:
        release = "尚无已登记的正式版本。"
    status, reason, issue = project_state(config)
    state_rows = []
    if issue:
        state_rows.append("**项目状态待核对**　" + one_line(issue))
    elif "project_state" in config:
        state_rows.append("**项目状态**　" + one_line(state_label(status, reason)))
    next_label = "原定下一步" if status in ("paused", "done") else "下一步"
    return "\n\n".join((
        f"**当前项目**　[{title}]({relative}/TASK.md) · [项目交接]({relative}/HANDOFF.md)",
        *state_rows,
        f"**最新进展**　{fields['done']}",
        ("**交付记录**　" if problems else "**最近正式版本**　") + release,
        f"**{next_label}**　{fields['next']}",
    ))


def refresh_status(root: Path) -> bool:
    """Caller holds the workspace lock. An unmarked legacy file is left alone."""
    root = Path(os.path.abspath(root))
    if any(linked(p) for p in (*root.parents, root)):
        raise ValueError("工作区路径经过链接，请使用实际工作区目录。")
    path = regular(safe_child(root, "STATUS.md"))
    original = path.read_bytes()
    text = original.decode("utf-8")
    lines = text.splitlines(keepends=True)
    markers = [(i, line.lstrip("\ufeff").strip()) for i, line in enumerate(lines)
               if re.match(r"^[\ufeff \t]*<!--[ \t]*workspace-status\b", line)]
    if not markers:
        return False
    if [marker for _, marker in markers] != [BEGIN, END]:
        raise ValueError(f"STATUS.md 自动摘要标记不完整。请各保留一行 {BEGIN} 和 {END}，按此顺序排列。")
    start, stop = [i for i, _ in markers]
    newline = "\r\n" if lines[start].endswith("\r\n") else "\r" if lines[start].endswith("\r") else "\n"
    block = summary(root).replace("\n", newline) + newline
    revised = "".join(lines[:start + 1]) + block + "".join(lines[stop:])
    if revised == text:
        return False
    if regular(safe_child(root, "STATUS.md")).read_bytes() != original:
        raise ValueError("生成摘要期间 STATUS.md 已修改，请保留手工记录并重试。")
    atomic_text(path, revised, expected_bytes=original)
    return True
