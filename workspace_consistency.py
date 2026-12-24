"""Rebuild a local facts index without altering project history, state or evidence."""
from contextlib import nullcontext
import re

from workspace_common import (PROJECT_STATES, atomic_text, linked, project_path, read_state,
                              safe_child, validate_slug, workspace_lock)
from workspace_locations import read_locations
from workspace_runtime import engine, identity, load, verify_id
from workspace_status import BEGIN, END, regular, summary
from workspace_work import OPEN, TASKS, require_current_check

PREFIX = "<!-- workspace-facts:"
CLOSE = PREFIX + "end -->"
HEADING = "## 项目事实核对\n\n以下为各项目上次核对结果。旧记录保留，接续时以当前文件和凭据为准。\n\n"
ERRORS = (ValueError, OSError, KeyError, TypeError, AttributeError, RecursionError, OverflowError)
STALE = "历史关联说明可能过期，请以当前目录登记为准。"
BROKEN = "根状态页无法核实，请运行 reconcile。"


def configure(parser, key):
    parser.add_argument("--project", help="仅核对指定项目，默认核对全部项目")
    parser.add_argument("--apply", action="store_true", help="仅刷新根 STATUS.md 的自动区，默认只读")


def split_index(text):
    """Refuse manual edits inside the generated region rather than dropping them."""
    lines = text.splitlines(keepends=True)
    markers = [i for i, line in enumerate(lines) if re.match(r"^\s*<!--\s*workspace-facts\b", line)]
    if not markers:
        return text, {}
    if len(markers) != 2 or lines[markers[1]].strip() != CLOSE:
        raise ValueError("STATUS.md 事实区标记异常，请先核对原文。")
    a, b = markers
    body = "".join(lines[a + 1:b]).replace("\r\n", "\n").replace("\r", "\n")
    if lines[a].strip() != PREFIX + identity(body) + " -->" or not body.startswith(HEADING):
        raise ValueError("STATUS.md 事实区有手工改动，请先保留并核对原文。")
    rows = {}
    for line in body[len(HEADING):].splitlines():
        if line:
            parts = line.split("`")
            if len(parts) < 3 or parts[1] in rows:
                raise ValueError("STATUS.md 项目事实行无法核实。")
            rows[validate_slug(parts[1])] = line
    # Exactly one blank line following the generated block belongs to it.
    stop = b + 1
    if stop < len(lines) and lines[stop] in ("\n", "\r\n", "\r"):
        stop += 1
    return "".join(lines[:a] + lines[stop:]), rows


def with_index(text, rows):
    lines = text.splitlines(keepends=True)
    first = lines[0] if lines else ""
    nl = "\r\n" if first.endswith("\r\n") else "\n"
    body = HEADING + "\n".join(rows[k] for k in sorted(rows)) + "\n"
    block = PREFIX + identity(body) + " -->\n" + body + CLOSE + "\n\n"
    if first.lstrip("\ufeff").startswith("# ") and first.endswith("\n"):
        offset = 2 if len(lines) > 1 and not lines[1].strip() else 1
        return "".join(lines[:offset]) + block.replace("\n", nl) + "".join(lines[offset:])
    return block.replace("\n", nl) + text


def obsolete(text, name):
    """Only report contradictions as candidates. Never rewrite free-form notes."""
    keys = [name]
    family = re.search(r"^[a-zA-Z]{3,}(?=[_-])|[A-Z]{3,}$", name)
    if family and family[0] != name:
        keys.append(family[0])
    patterns = [re.compile(r"(?<![a-zA-Z0-9])" + re.escape(k) + r"(?![a-zA-Z0-9])", re.I)
                for k in keys]
    candidates = [piece for piece in re.split(r"[\r\n。；;]", text)
                  if re.search(r"未(?:接入|关联|绑定)|尚未登记外部目录", piece)
                  and any(p.search(piece) for p in patterns)]
    return identity(candidates)[:12] if candidates else ""


def check_drift(task, git):
    from workspace_resume import branch_marker
    last = next((e for e in reversed(task["history"]) if e["event"] in ("check", "checkpoint")), None)
    if not last:
        return ""
    branch = last.get("branch_mark")
    if branch and (branch.startswith("!") or branch != branch_marker(git)):
        return "核验后 Git 分支已变化或无法确认"
    tip = last.get("publish_tip")
    if tip and (not git or tip != git.get("commit")):
        return "核验后 Git 提交已变化"
    if tip and (git.get("changed") or git.get("untracked")):
        return "核验后工作树出现新改动"
    return ""


def warnings(root, name, *, git=None, ledger=None):
    """Fast advisory checks for smart resume. Never run Git or a second evidence scan."""
    findings = []
    try:
        for task in (ledger or {}).values():
            if task["project"] == name and task["state"] in OPEN:
                drift = check_drift(task, git)
                if drift:
                    findings.append(drift + "，请重新核验任务。")
                    break
        page = safe_child(root, "STATUS.md")
        if not page.exists():
            return findings + [BROKEN]
        text, rows = split_index(regular(page).read_text(encoding="utf-8-sig"))
        route = obsolete(text, name)
        if route and name in read_locations(root) and f"<!-- note:{route} -->" not in rows.get(name, ""):
            findings.append(STALE)
        # A newer commit alone should not block a freshly verified handoff.
        elif name in rows and git and git.get("commit") and git["commit"] != "(initial)":
            if ("Git " + git["commit"][:12] not in rows[name]
                    and any(t["project"] == name and t["state"] in OPEN for t in (ledger or {}).values())):
                findings.append("根状态页未反映当前提交，以 Git 现场为准。")
    except ERRORS:
        findings.append(BROKEN)
    return findings[:2]


def active_block(root, text, refresh):
    """Use the normal status renderer, staging both blocks in a single atomic write."""
    lines = text.splitlines(keepends=True)
    marks = [i for i, s in enumerate(lines) if re.match(r"^\s*<!--\s*workspace-status\b", s)]
    if not marks:
        return text, ""
    if [lines[i].strip() for i in marks] != [BEGIN, END]:
        raise ValueError("STATUS.md 当前项目标记异常，请先核对。")
    if not refresh:
        return text, ""
    a, b = marks
    nl = "\r\n" if lines[a].endswith("\r\n") else "\n"
    try:
        body = summary(root).replace("\n", nl) + nl
    except ERRORS:
        return text, "当前项目摘要无法重建，原区保留。"
    result = "".join(lines[:a + 1]) + body + "".join(lines[b:])
    return result, ("当前项目自动摘要已过期。" if result != text else "")


def inspect(root, name, locations, ledger, text):
    from workspace_resume import collect
    project = project_path(root, name)
    info = collect(root, project, details=False, ledger=ledger)
    git = info["git"]
    rows = [t for t in ledger.values() if t["project"] == name]
    open_tasks = [t for t in rows if t["state"] in OPEN]
    state = PROJECT_STATES.get(info["status"], "状态未登记")
    facts = [state]
    issues = []
    if not info["workdir"]:
        issues.append("实际入口不可核实")
    elif name in locations:
        facts.append("已关联外部目录")
    else:
        facts.append("工作区内项目")
    digest = obsolete(text, name) if name in locations and info["workdir"] else ""
    if digest:
        facts.append("历史“未接入”提示可能过期")
    if git and git.get("error"):
        issues.append("Git 不可核实")
    elif git:
        facts.append("Git " + (git["commit"][:12] if git["commit"] != "(initial)" else "尚无提交"))
        facts.append(f"待提交 {git['changed']}，未跟踪 {git['untracked']}")
        if git["conflicts"]:
            issues.append("Git 冲突")
    if info["git_drift"]:
        issues.append("交接后的 Git 现场已变")
    completed = sum(t["state"] in ("done", "archived") for t in rows)
    facts.append(f"未结任务 {len(open_tasks)}，已关闭 {completed}")
    if info["status"] == "done" and open_tasks:
        issues.append("项目已完成仍有未结任务")
    if any(t.get("gap") for t in info["tasks"]):
        issues.append("交接缺口")
    if info["recent"]:
        issues.append("交接后已有任务完成，避免重复")
    for task in open_tasks:
        drift = check_drift(task, git)
        if not drift:
            try:
                require_current_check(root, task)
            except ERRORS:
                drift = "核验后文件或依据已变"
        if drift:
            issues.append(verify_id(task["id"]) + " " + drift)
    evidence = info["evidence"]
    if evidence["failures"]:
        issues.append("交接依据已变化或无法核实")
    elif evidence["total"] and evidence["status"] == "未保存指纹":
        issues.append("交接依据未保存指纹")
    elif evidence["total"]:
        facts.append(f"交接指纹 {evidence['passed']}/{evidence['total']}")
    if info["decisions"] is None:
        issues.append("交接或约定记录不完整")
    if info["condition"] and info["status"] == "active":
        issues.append("任务前置条件与进行中状态待核对")
    release = info["release"]
    if release["reasons"]:
        issues.append("存在失效或无法确认的成果")
    if release["version"]:
        facts.append("相符版本 " + validate_slug(release["version"]))
    elif release["latest"] or release["reasons"]:
        facts.append("暂无可确认成果")
    if issues:
        facts.append("待核对　" + "，".join(issues))
    return " · ".join(facts) + (f" <!-- note:{digest} -->" if digest else "")


def build(root, raw, selection):
    state = read_state(root)
    locations = read_locations(root, state)
    ledger = load(root, TASKS)
    base = raw.decode("utf-8-sig") if raw is not None else f"# 当前状态\n\n{BEGIN}\n{END}\n"
    text, old = split_index(base)
    if selection:
        names = {engine().named_project(root, selection).name}
        rows = old.copy()
    else:
        names = set(engine().project_ids(root)) | set(locations) | {t["project"] for t in ledger.values()}
        if state.get("active"):
            names.add(state["active"])
        rows = {}
    text, message = active_block(root, text, raw is None or not selection or state.get("active") in names)
    for name in sorted(names):
        validate_slug(name)
        try:
            detail = inspect(root, name, locations, ledger, text)
        except ERRORS:
            detail = "记录不完整或变化中，请核对项目登记、文件及任务。"
        rows[name] = f"- `{name}`　{detail}"
    result = with_index(text, rows)
    if raw and raw.startswith(b"\xef\xbb\xbf"):
        result = "\ufeff" + result
    return result, [rows[n] for n in sorted(names)], message


def run(root, args):
    if any(linked(p) for p in (*root.parents, root)):
        raise ValueError("工作区路径经过链接，请先核对。")
    with workspace_lock(root, wait=2) if args.apply else nullcontext():
        path = safe_child(root, "STATUS.md")
        raw = regular(path).read_bytes() if path.exists() else None
        updated, rows, message = build(root, raw, args.project)
        changed = raw != updated.encode("utf-8")
        if args.apply and changed:
            if build(root, raw, args.project)[0] != updated:
                raise ValueError("核对期间依据已变化，未刷新，请重新核对。")
            atomic_text(path, updated, expected_bytes=raw)
    print(f"已核对 {len(rows)} 个项目。")
    if raw is None:
        print("原 STATUS.md 缺失，只能重建自动区，无法恢复手写历史。")
    for row in rows:
        print(row.partition(" <!-- note:")[0])
    if message:
        print(message)
    if not changed:
        print("根状态页与本次核对结果一致。")
    elif args.apply:
        print("已刷新 STATUS.md 的自动区。手写历史和项目文件保留。")
    else:
        print("仅预览。加 --apply 刷新 STATUS.md 的自动区。")
