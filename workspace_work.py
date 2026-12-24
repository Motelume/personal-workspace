"""Private task history and explicit publication of reusable knowledge."""
from datetime import datetime, timedelta, timezone
import os
import sys

from workspace_common import metadata, safe_child, timestamp
from workspace_runtime import (dump, edit, engine, file_digest, identity, load, new_id,
                               private_root, project_for, required, verify_id)

TASKS = "records/tasks.json"
TODOS = "todos/items.json"
INBOX = "knowledge-inbox/items.json"
OPEN = {"active", "waiting", "paused", "review"}
WAITING = {"materials": "等待材料", "user": "等待用户决定", "dialog": "等待其他对话"}
LABEL = dict(active="进行中", waiting="等待", paused="暂停", review="待补交接", done="已完成", archived="已归档")


def configure(p, key):
    if key == "today":
        return
    commands = {
        "records": "list start plan progress check pause wait resume recover finish archive show",
        "todo": "list add start pause wait resume finish archive show",
    }
    if key == "knowledge":
        from workspace_memory import OPS, configure as configure_memory
        configure_memory(p)
    p.add_argument("op", choices=OPS if key == "knowledge" else commands[key].split())
    p.add_argument("item", nargs="?", help="编号，新建时为标题，find 时为关键词")
    p.add_argument("--project", help="项目名，列表默认跨项目")
    p.add_argument("--text", help="进展、计划、经人工整理的通用方法或原因")
    if key in ("records", "todo"):
        p.add_argument("--waiting-for", choices=WAITING, help="wait 的等待条件，材料、用户决定或其他对话")
    if key == "records":
        p.add_argument("--path", action="append", help="Codex 计划编辑的项目相对文件，允许重复指定")
        p.add_argument("--confirm-stopped", action="store_true", help="已确认旧会话停止并核实文件")
        p.add_argument("--seen", help="records show 显示的接手核对码")
        scope = p.add_mutually_exclusive_group()
        scope.add_argument("--requirement", help="仅本任务适用，最多 100 字，完成即移除，不转为记忆")
        scope.add_argument("--clear-requirement", action="store_true", help="清除本任务的临时要求")
        p.add_argument("--no-push", action="store_true", help="本次 finish 仅在本地完成")
        p.add_argument("--lesson", help="收尾时登记可复用的方法候选")
        p.add_argument("--failure", help="收尾时登记失败原因与防范条件")
    if key != "knowledge":
        p.add_argument("--after", action="append", default=[], help="依赖的同类记录编号")
        p.add_argument("--next", dest="next_step")
        p.add_argument("--agent", help="登记或过滤执行者")
        p.add_argument("--date", help="按北京时间 YYYY-MM-DD 过滤")
        p.add_argument("--kind", help="登记或过滤任务类型")
        p.add_argument("--state", choices=tuple(LABEL))
        p.add_argument("--session", help="只保存会话标识摘要")


def add(rows, project, title, agent="user", kind="task", after=(), session=None, step=""):
    if any(k not in rows or rows[k]["project"] != project for k in after):
        raise ValueError("找不到依赖的同类记录。")
    if any(rows[k]["history"][-1]["event"] == "no-change" for k in after):
        raise ValueError("无变化的编辑尝试不能作为已完成的依赖。")
    task = dict(id=new_id("task" if kind != "todo" else "todo"), project=project,
                title=required(title, "标题"), agent=agent, kind=kind, after=list(after),
                session=session, step=step or "", history=[], state="active")
    rows[task["id"]] = task
    record(task, "start", title, "waiting" if blocked(rows, task) else "active")
    return task


def record(task, event, text, state=None):
    if event in ("check", "checkpoint"):
        task["checked_attempts"] = task.get("attempts", 0)
    if state in ("paused", "waiting", "done", "archived"):
        task["generation"] = task.get("generation", 0) + 1
    if state:
        task["state"] = state
    task["updated"] = timestamp(precise=True)
    task["history"].append(dict(time=task["updated"], event=event, text=text, state=task["state"]))


def bind_check(root, task):
    """Keep the facts from the time of the check, never backfill from a later finish."""
    from workspace_sources import review_basis
    try:
        project = project_for(root, task["project"])
        if task["agent"] == "codex":
            task["history"][-1]["branch_mark"] = current_branch(root, project)
        task["history"][-1]["basis"] = review_basis(project)
        from workspace_project_sync import snapshot
        snapshot(root, task)
    except (OSError, ValueError):
        # Verification notes are still valuable. An unbound project fact cannot be recalled.
        task["history"][-1]["basis_unavailable"] = True
        print("本次核验的项目依据无法完整读取，相关项目事实不参与长期记忆。"
              "请恢复资料并重新核验。", file=sys.stderr)


def blocked(rows, task):
    return [key for key in task["after"] if rows[key]["state"] not in ("done", "archived")]


def task_label(task):
    if task["state"] in ("active", "review") and task.get("session"):
        try:
            idle = datetime.now(timezone.utc) - datetime.fromisoformat(task["updated"])
            if idle >= timedelta(days=1):
                label = "进展已记录，任务未关闭" if (task["state"] == "review" and
                                               task.get("handoff_recorded")) else LABEL[task["state"]]
                return label + "（长时间未更新，仍保留占用）"
        except (ValueError, TypeError, OverflowError):
            pass
    if task["state"] == "review" and task.get("handoff_recorded"):
        return "进展已记录，任务未关闭"
    if task["state"] == "waiting":
        return WAITING.get(task.get("waiting_for"), LABEL["waiting"])
    return LABEL[task["state"]]


def show(rows, task, detail=False, *, root=None, history=False, marks=None):
    deps = blocked(rows, task)
    msg = (f"{task['id']}  {task['project']}  {task_label(task)}  {task['title']}  "
           f"({task['agent']} · {task['kind']} · {task['updated'][:16]})")
    if task.get("requirement") and task["state"] in OPEN:
        msg += "\n  仅本任务 " + task["requirement"]
    if task.get("team"):
        from workspace_team import brief
        msg += "\n  分工 " + brief(task, root, marks=marks)
    if deps:
        msg += "\n  依赖 " + ", ".join(deps)
    if task.get("planned"):
        msg += "\n  计划文件 " + "、".join(task["planned"])
    if task.get("extra_files"):
        msg += f"\n  摘要外另有 {len(task['extra_files'])} 项编辑目标，已纳入核验"
    if task.get("extra_paths"):
        msg += "\n  旧任务部分目标只有路径摘要，核验前请用 records plan --path 补齐范围。"
    if task.get("shell_targets"):
        msg += "\n  Shell 尝试范围 " + "、".join(task["shell_targets"])
    problem = handoff_issue(root, task, marks=marks)
    if root and task["state"] in OPEN and task["step"] and not problem:
        from workspace_sync import project_hold
        try:
            problem = project_hold(metadata(project_for(root, task["project"])))
        except (OSError, ValueError):
            problem = "项目登记待核对。"
    if problem:
        msg += "\n  " + problem
        if history and task["step"]:
            msg += "\n  历史计划（不可沿用） " + task["step"]
    elif task["step"] and task["state"] in OPEN:
        msg += "\n  " + ("原定下一步 " if task["state"] in ("waiting", "paused") else "下一步 ") + task["step"]
    if task.get("handoff_warning"):
        msg += "\n  " + task["handoff_warning"]
    if detail:
        for entry in task["history"]:
            msg += f"\n  {entry['time'][:19]} {entry['event']}  {entry['text']}"
    elif len(task["history"]) > 1 and (not problem or history):
        msg += "\n  最近记录 " + task["history"][-1]["text"]
        if task["state"] in OPEN and task["history"][-1]["event"] in ("stop", "recover", "continue"):
            for e in reversed(task["history"][:-1]):
                if e["event"] in ("progress", "checkpoint", "plan"):
                    msg += "\n  上次进展 " + e["text"][:240]
                    break
    return msg


def stamp(folder, relative, *, stats=None):
    """Compare only named local files. Never read directories, links or large files."""
    try:
        path = safe_child(folder, relative)
        if not path.exists():
            return "missing"
        info = path.stat()
        if path.is_file() and info.st_nlink == 1:
            if stats is not None:
                stats[relative] = [info.st_size, info.st_mtime_ns]
            if info.st_size <= 4_194_304:
                return file_digest(path)
    except (OSError, ValueError):
        pass
    return "unknown"


def target_state(root, task, paths=None, *, stats=None):
    from workspace_connect import directory
    if not task.get("location"):
        return {}
    folder = directory(root, project_for(root, task["project"]))
    if identity(str(folder)) != task["location"]:
        raise ValueError("原目录已变更，请先核对位置。")
    return {path: stamp(folder, path, stats=stats) for path in (task.get("targets", {}) if paths is None else paths)}


def watch_handoff(task, turn, folder, targets):
    """Use a separate, bounded baseline. Recovery still needs the original fingerprints."""
    watch = task.get("handoff_watch")
    if watch and turn and watch["turn"] and turn != watch["turn"]:
        # A turn boundary without Stop must not discard an unreported write.
        watch["turn"] = turn
        watch.pop("asked", None)
        task.pop("handoff_recorded", None)
    if not watch:
        # An earlier note cannot certify a new round, especially for unobservable shell edits.
        task.pop("handoff_recorded", None)
        watch = task["handoff_watch"] = {"turn": turn, "before": {}}
    before = watch["before"]
    candidates = targets or task.get("planned", ())
    incomplete = not candidates
    for path in candidates:
        if path not in before and len(before) < 520 and len(path) <= 4096:
            before[path] = stamp(folder, path)
        if targets and len(before) > 8:
            # A compact preview cannot attest to the remaining targets until reported.
            incomplete = True
        if before.get(path, "unknown") == "unknown":
            incomplete = True
    if not targets:
        # Keep the original Shell baseline separate from the moving handoff baseline.
        originals = task.setdefault("shell_targets", {})
        for path in candidates:
            if path in originals:
                continue
            if len(originals) >= 32:
                raise ValueError("本任务累计 Shell 目标超过 32 个，先核对并收尾，再分批处理。")
            originals[path] = before[path] if path in before else stamp(folder, path)
    if incomplete and (task.get("handoff_recorded") or task.get("step")):
        task.pop("handoff_recorded", None)
        task.setdefault("handoff_gap", "本轮有无法核实的编辑目标。待补交接，请核对实际变化。")


def project_mark(project):
    """Cheap invalidation only. Actual evidence checks always use the original files."""
    from workspace_delivery import state_of
    def mark(name):
        try:
            return state_of(safe_child(project, name).lstat())
        except FileNotFoundError:
            return None
    return identity(repr([mark(name) for name in ("project.json", "TASK.md", "HANDOFF.md")]))[:24]


def plan_evidence(root, project, marks=None):
    """Only a change signal. The agent must still verify the actual evidence."""
    from workspace_evidence import live_marks
    from workspace_locations import read_locations
    if marks is None:
        marks = {}
    if "_evidence" not in marks:
        marks["_evidence"] = live_marks(project, read_locations(root).get(project.name), [])["_evidence"]
    return marks["_evidence"]


def current_branch(root, project, marks=None):
    from workspace_locations import read_locations
    from workspace_resume import git_info, branch_marker
    if marks is None:
        marks = {}
    if "_branch" not in marks:
        folder = read_locations(root).get(project.name)
        marks["_branch"] = branch_marker(git_info(folder, tip_only=True))
    return marks["_branch"]


def branch_changed(root, project, recorded, marks=None):
    if not recorded:
        return False  # Legacy tasks carry no branch claim.
    now = current_branch(root, project, marks)
    return now.startswith("!") or recorded != now


def anchor_plan(root, task, project):
    task["plan_branch"] = current_branch(root, project)
    task["reported_project"] = project_mark(project)
    task["plan_evidence"] = plan_evidence(root, project)


def decision_versions(note):
    from workspace_decisions import parse_decisions
    current = parse_decisions(note)
    if current.issues:
        return None
    return {k: identity((event.date, event.text))[:24] for k, event in current.active.items()}


def remember_decisions(project, task):
    if task["agent"] != "codex" or not task.get("session"):
        return
    from workspace_status import project_document
    note, issue, _ = project_document(project, "HANDOFF.md")
    task["decision_versions"] = None if issue or note is None else decision_versions(note)


def noted_handoff(root, task):
    """Only a progress entry with an explicit next step or a checkpoint covers edits."""
    if task["agent"] != "codex" or not task.get("session"):
        return
    watch = task.get("handoff_watch")
    if watch:
        if "repair_turn" in watch:
            watch["turn"] = watch.pop("repair_turn")
        watch["stats"] = {}
        watch["before"] = target_state(root, task, watch["before"], stats=watch["stats"])
        watch["noted_at"] = task.get("attempts", 0)
    task.pop("handoff_gap", None)
    task.pop("handoff_warning", None)
    task["handoff_recorded"] = True
    project = project_for(root, task["project"])
    anchor_plan(root, task, project)
    remember_decisions(project, task)
    task["reported_stats"] = {}
    task["reported_files"] = recovery_files(root, task, stats=task["reported_stats"])


def changed_note(root, task):
    watch = task.get("handoff_watch", {})
    before = watch.get("before", {})
    if not before:
        return ""
    stats = {}
    current = target_state(root, task, before, stats=stats)
    changed, uncertain, unreadable = [], [], []
    # A sandbox may see file contents while its host can only see the entry.
    # Keep an explicit report for the last attempt, with a separate verification warning.
    current_report = task.get("handoff_recorded") and watch.get("noted_at") == task.get("attempts", 0)
    for path, old in before.items():
        new = current[path]
        if current_report and "unknown" in (old, new):
            if path in stats and stats[path] == watch.get("stats", {}).get(path):
                unreadable.append(path)
            else:
                uncertain.append(path)
            continue
        if old == new:
            continue
        if "unknown" in (old, new):
            uncertain.append(path)
            continue
        action = "新增" if old == "missing" else "删除" if new == "missing" else "修改"
        changed.append(f"{action} {path}")
    if unreadable:
        task["handoff_warning"] = "钩子无法独立核实文件内容，请回读　" + "、".join(unreadable)
    note = "检测到文件变化　" + "、".join(changed[:8]) if changed else ""
    if len(changed) > 8:
        note += f" 等 {len(changed)} 项"
    if uncertain:
        note += ("。" if note else "") + "文件核验条件变化，无法确认内容　" + "、".join(uncertain[:8])
    return note


def stop_codex(root, task, turn, continued, *, rows):
    watch = task.get("handoff_watch")
    expected = watch and (watch.get("repair_turn") or watch["turn"])
    if turn and expected and turn != expected:
        return  # A late Stop must not close the next turn.
    note = changed_note(root, task)
    if note:
        task.pop("handoff_recorded", None)
        gap = note + "。待补交接，请核对实际进展和下一步。"
        if task.get("handoff_gap") != gap:
            task["handoff_gap"] = gap
            record(task, "handoff_gap", gap)
        if not continued and not watch.get("asked"):
            # Leave the task active so checkpoint --record still works during repair.
            watch["asked"] = True
            return verify_id(task["id"])
    task.pop("handoff_watch", None)
    # A refused/reverted structured attempt is not completed work or an ongoing lease.
    if (not note and watch and turn and expected and task["kind"] == "client"
            and len(task["history"]) == 1 and task.get("targets") == watch["before"]
            and not any(task["id"] in other["after"] for other in rows.values())
            and watch["before"] and "unknown" not in watch["before"].values()
            and not any(task.get(k) for k in ("shell", "planned", "extra_files", "truncated", "team",
                                               "handoff_recorded", "handoff_gap", "handoff_warning"))):
        record(task, "no-change", "首次结构化编辑未留下可见变化，已释放范围，未认定完成。", "archived")
        return
    message = ("本轮进展已记录，任务仍未关闭。" if task.get("handoff_recorded") else
               "本轮结束，尚未确认完成。请核对工作稿和最新交接。")
    record(task, "stop", message, "review")


def handoff_issue(root, task, *, warnings=None, check_project=True, marks=None):
    """Return the same conservative assessment to readers and hooks, even before Stop."""
    if task["state"] not in OPEN:
        return ""
    if task.get("handoff_gap"):
        return task["handoff_gap"]
    watch = task.get("handoff_watch")
    reported = task.get("reported_files")
    if reported:
        try:
            stats = {}
            now = recovery_files(root, task, stats=stats)
        except (OSError, ValueError):
            return "无法核对交接后的文件，待补交接。"
        changed, unknown = [], []
        for path, old in reported.items():
            if path not in now:
                continue
            if "unknown" in (old, now[path]):
                if path in stats and stats[path] == task.get("reported_stats", {}).get(path):
                    if warnings is not None:
                        warnings.append(path)
                else:
                    unknown.append(path)
            elif now[path] != old:
                changed.append(path)
        if unknown:
            return "交接后无法确认内容　" + "、".join(unknown[:4]) + "。待补交接，请先核实。"
        if changed:
            return "交接后检测到文件变化　" + "、".join(changed[:4]) + "。待补交接，请先核对实际差异。"
    if watch:
        try:
            note = changed_note(root, task.copy())
        except (OSError, ValueError, KeyError):
            return "无法核对本轮文件，待补交接。"
        if note:
            return note + "。待补交接，请先核对实际差异。"
        if watch.get("noted_at") != task.get("attempts"):
            return "本轮写入尝试尚未确认，先核对文件与交接。"
    if root and check_project and task.get("reported_project") and task.get("step"):
        try:
            project = project_for(root, task["project"])
            if branch_changed(root, project, task.get("plan_branch"), marks):
                return "Git 分支或游离检出已变化或无法核实，请核对后更新计划。"
            if project_mark(project) != task["reported_project"]:
                return "项目资料已更新，请重读最新交接和约定，核对后更新计划。"
            if task.get("plan_evidence"):
                current = plan_evidence(root, project, marks)
                if current.startswith("!") or current != task["plan_evidence"]:
                    return "交接依据变化或未能完整检查，请核对文件后更新计划。"
        except (OSError, ValueError):
            return "项目资料无法核对，勿沿用旧计划。"
    if task["state"] == "review" and not task.get("handoff_recorded"):
        return "待补交接，请核对实际文件。"
    return ""


def preserve_gap(root, task):
    problem = handoff_issue(root, task)
    if root and task["state"] in OPEN and task["step"] and not problem:
        from workspace_sync import project_hold
        try:
            problem = project_hold(metadata(project_for(root, task["project"])))
        except (OSError, ValueError):
            problem = "项目登记待核对。"
    if problem:
        task["handoff_gap"] = problem
        task.pop("handoff_recorded", None)
    task.pop("handoff_watch", None)


def claimed_files(task):
    # Changing a future plan does not release a past write attempt.
    return list(dict.fromkeys([*task.get("planned", ()), *task.get("targets", {}),
                               *task.get("extra_files", {}), *task.get("shell_targets", {}), *task.get("handoff_watch", {}).get("before", {})]))


def recovery_files(root, task, *, stats=None):
    paths = claimed_files(task)
    if paths and not task.get("location"):
        from workspace_connect import directory
        folder = directory(root, project_for(root, task["project"]))
        return {path: stamp(folder, path, stats=stats) for path in paths}
    return target_state(root, task, paths, stats=stats)


def verification_files(root, task):
    """Stream large files only during explicit verification, transfer or closure."""
    current = recovery_files(root, task)
    if task.get("extra_paths"):
        from workspace_sync import path_hash
        if set(task["extra_paths"]) - {path_hash(path) for path in current}:
            raise ValueError("旧任务部分编辑目标只有路径摘要，请先用 records plan --path 补齐范围再核验。")
    unknown = [name for name, mark in current.items() if mark == "unknown"]
    if unknown:
        from workspace_connect import directory
        folder = directory(root, project_for(root, task["project"]))
        for name in unknown:
            file = safe_child(folder, name)
            before = file.stat()
            if not file.is_file() or before.st_nlink != 1:
                raise ValueError("无法独立核验文件，请先核对 " + name)
            current[name] = file_digest(file)
            after = file.stat()
            if (before.st_ino, before.st_size, before.st_mtime_ns) != (
                    after.st_ino, after.st_size, after.st_mtime_ns):
                raise ValueError("核验期间文件已变化，请重新检查 " + name)
    return current


def require_current_check(root, task):
    """Do not reuse an earlier Codex check if its declared files or evidence changed."""
    from workspace_evidence import check_receipt
    from workspace_sources import review_basis
    last = next((e for e in reversed(task["history"]) if e["event"] in ("check", "checkpoint")), None)
    if not last:
        return
    if "checked_files" in task or claimed_files(task):
        if verification_files(root, task) != task.get("checked_files"):
            raise ValueError("核验后文件已变化或范围未核实，请重新核对并运行 records check。")
    if task["agent"] != "codex":
        return
    project = project_for(root, task["project"])
    if last.get("basis_unavailable"):
        raise ValueError("上次核验时项目依据不完整，请核对原件后重新运行 records check。")
    if branch_changed(root, project, last.get("branch_mark")):
        raise ValueError("核验后的 Git 分支或游离检出已变化或无法核实，请重新核对并运行 records check。")
    if last.get("basis") and last["basis"] != review_basis(project):
        raise ValueError("核验后的材料、方法或约定已变化，请重新核对并运行 records check。")
    if last.get("receipt") or last.get("verified_receipt"):
        check_receipt(root, project, last, {}, require_fingerprints=False)


def inspection(task, current):
    baseline = {**task.get("shell_targets", {}), **task.get("targets", {}), **task.get("extra_files", {})}
    for path, before in task.get("handoff_watch", {}).get("before", {}).items():
        baseline.setdefault(path, before)
    result = {}
    for path, now in current.items():
        old = baseline.get(path)
        result[path] = ("待核对" if "unknown" in (old, now) else
                        "仅登记计划，无原始指纹" if old is None else
                        "未见变化" if old == now else "已新增" if old == "missing" else
                        "现已缺失" if now == "missing" else "内容已变")
    return result


def seen(root, task, current):
    from workspace_connect import directory
    from workspace_resume import git_info, git_marker
    project = project_for(root, task["project"])
    folder = directory(root, project)
    git = git_info(folder) if folder != project else None
    if git and git.get("error"):
        raise ValueError("无法确认 Git 工作树，先核对分支。")
    from workspace_sources import review_basis
    mark = project_mark(project)
    evidence = plan_evidence(root, project)
    basis = review_basis(project)
    if evidence.startswith("!") or project_mark(project) != mark:
        raise ValueError("接手依据不完整或正在变化。")
    return identity(dump([task, current, str(folder), git_marker(git) if git else None,
                          mark, evidence, basis]))[:16]


def recovery_note(root, task):
    if not task.get("session"):
        return ""
    if task["state"] not in OPEN:
        if not task.get("attempts"):
            return ""
        return (f"\n  写入尝试 {task['attempts']} 次。历史目标仅供追溯　"
                + "、".join(task.get("targets", {})) + ("　含 Shell 操作" if task.get("shell") else ""))
    try:
        current_files = verification_files(root, task)
    except (ValueError, OSError):
        return "\n  原目录无法确认，先核对项目登记。"
    lines = []
    if task.get("attempts"):
        lines.append(f"写入尝试 {task['attempts']} 次，最近 {task['attempted_at'][:19]}。与首次尝试前比较，不能据此判断成功或归属。")
        if task.get("shell"):
            lines.append("Shell 影响待核实，请检查实际差异。")
        for path, status in inspection(task, current_files).items():
            lines.append(f"{status}　{path}")
        if task.get("truncated"):
            lines.append("仅列部分目标，请检查全部差异。")
        if task.get("checked_attempts") != task["attempts"]:
            lines.append("最近一次写入尝试后尚缺验证。")
    if not task.get("attempts") and current_files:
        lines.append("已声明路径，尚无钩子写入记录。请单独核实文件。")
    if "checked_files" in task and task["checked_files"] != current_files:
        lines.append("核验后文件已变化，请重新核对。")
    if task["state"] in ("active", "review"):
        try:
            token = seen(root, task, current_files)
        except (ValueError, OSError):
            lines.append("接手依据待核对，未生成核对码。请检查最新交接、文件和登记资料。")
        else:
            lines.append(f"先核对 records show {task['id']}。旧会话可能仍在运行，确认停止后才可用 records recover 接手。"
                         f"核对码 --seen {token}")
    return "".join("\n  " + line for line in lines)


def pending(root, name=None, limit=8):
    result = []
    for path in (TASKS, TODOS):
        rows = load(root, path)
        for task in rows.values():
            if task["state"] in OPEN and (not name or task["project"] == name):
                priority = bool(name and path == TASKS and task.get("session") and task["state"] in ("active", "review"))
                result.append((priority, task["updated"], task["id"], show(rows, task, root=root, history=bool(name)), task))
    if result:
        for _, _, _, line, task in sorted(result, reverse=True)[:limit]:
            print(line + (recovery_note(root, task) if name else ""))
        if len(result) > limit:
            print(f"另有 {len(result)-limit} 项，运行 records list 或 todo list。")
    return len(result)


def recover(root, rows, a, project, session):
    """Transfer one checked, stopped task. Never transfer scoped grants."""
    key = verify_id(a.item)
    task = rows.get(key)
    if not all((a.project, a.agent, session, a.confirm_stopped, a.seen, a.text)):
        raise ValueError("接手需指定项目、原客户端、新会话别名、--seen 核对码、--confirm-stopped 及 --text 核对结果。")
    if (not task or task["project"] != project or task["agent"] != a.agent or not task.get("session")
            or task["state"] not in ("active", "review") or blocked(rows, task)):
        raise ValueError("只能接手本项目、同一客户端未收尾且未暂停的会话任务。")
    from workspace_team import check_actor
    check_actor(rows, project, session)
    cfg = metadata(project_for(root, project))
    status, _, issue = engine().project_state(cfg)
    if issue or status in ("paused", "done") or "project_state" not in cfg:
        raise ValueError("先核对并恢复项目状态。")
    if seen(root, task, verification_files(root, task)) != a.seen:
        raise ValueError("旧任务记录或文件已变化，先重新核对 records show 和文件。")
    if any(t["project"] == project and t["agent"] == a.agent
            and (t["session"] == session or session in t.get("previous_sessions", ()))
            and t["state"] in OPEN for t in rows.values()):
        raise ValueError("需要未绑定其他进行中任务的新会话。")
    from workspace_governance import ACCESS
    if any(row["task"] == key for row in load(root, ACCESS).values()):
        raise ValueError("原任务有独立授权记录，先核对授权，不能直接转交。")
    task.setdefault("previous_sessions", []).append(task["session"])
    preserve_gap(root, task)
    task["session"] = session
    task.pop("handoff_recorded", None)
    task["generation"] = task.get("generation", 0) + 1
    task["checked_attempts"] = -1
    record(task, "recover", required(a.text), "active")
    return task


def check_dialog_owner(task):
    """A Codex terminal can read peer tasks, but must recover one before updating it."""
    sid = os.environ.get("CODEX_THREAD_ID")
    if (sid and task.get("agent") == "codex" and task.get("session")
            and task["session"] != identity(identity(sid)[:24])):
        raise ValueError("该任务属于其他 Codex 对话。核对 sync，确认原会话已停止后再按接手流程继续。")


def task_command(root, a):
    name = TASKS if a.action == "records" else TODOS
    project = project_for(root, a.project).name if a.project else None
    session = identity(required(a.session, "会话别名")) if a.session is not None else None
    sid = os.environ.get("CODEX_THREAD_ID")
    if name == TASKS and a.op == "start" and a.agent == "codex" and session is None and sid:
        session = identity(identity(sid)[:24])
    if getattr(a, "no_push", False) and a.op != "finish":
        raise ValueError("--no-push 仅用于 records finish。")
    if a.waiting_for and a.op != "wait":
        raise ValueError("--waiting-for 仅用于 wait。")
    paths = getattr(a, "path", None)
    constraint = getattr(a, "requirement", None)
    if constraint is not None or getattr(a, "clear_requirement", False):
        if a.op not in ("start", "plan", "progress") or (a.op == "start" and a.clear_requirement):
            raise ValueError("临时要求仅用于新建、计划或进展，清除请用 plan 或 progress。")
        if constraint is not None:
            from workspace_sync import clean
            constraint = clean(required(constraint, "--requirement"))
            if len(constraint) > 100:
                raise ValueError("请将本任务临时要求精简到 100 字以内。")
    if name == TASKS and (a.lesson or a.failure):
        if a.op != "finish":
            raise ValueError("--lesson 和 --failure 仅用于 records finish。")
        for value in (a.lesson, a.failure):
            if value is not None:
                required(value)
    if paths and a.op not in ("start", "plan", "progress"):
        raise ValueError("--path 仅用于 records start、plan 或 progress。")

    def matches(item):
        return (item and (not project or item["project"] == project)
                and (not a.agent or item["agent"] == a.agent)
                and (not session or item.get("session") == session))

    if a.op in ("list", "show"):
        project = project or engine().project_at_cwd(root)
        rows = load(root, name)
        if a.op == "show":
            item = rows.get(verify_id(a.item))
            if not matches(item):
                raise ValueError("找不到指定记录。")
            print(show(rows, item, True, root=root) + recovery_note(root, item))
            return
        selected = [t for t in rows.values() if matches(t) and (not a.kind or a.kind == t["kind"])
                    and (not a.date or any(e["time"].startswith(a.date) for e in t["history"]))
                    and (a.state == t["state"] if a.state else t["state"] != "archived")]
        by_project = {}
        for task in sorted(selected, key=lambda t: t["updated"], reverse=True):
            print(show(rows, task, root=root, marks=by_project.setdefault(task["project"], {})))
        print(f"共 {len(selected)} 项")
        return
    with edit(root, name, wait=2) as rows:
        if not project:
            project = engine().project_at_cwd(root)
        if a.op == "recover":
            task = recover(root, rows, a, project, session)
            check_dialog_owner(task)
        elif (a.op == "start" and name == TASKS) or a.op == "add":
            project = project or project_for(root, None).name
            if session and any(t["project"] == project and t["agent"] == (a.agent or "user")
                               and (t["session"] == session or session in t.get("previous_sessions", ()))
                               and t["state"] in OPEN for t in rows.values()):
                raise ValueError("会话已有未关闭任务，请用 records list 核对。")
            task = add(rows, project, a.item, a.agent or "user", "todo" if name == TODOS else a.kind or "task",
                       a.after, session, a.next_step)
            if name == TASKS:
                from workspace_team import check_actor
                check_actor(rows, project, session)
                check_dialog_owner(task)
                from workspace_project_sync import snapshot
                snapshot(root, task, starting=True)
        else:
            task = rows.get(verify_id(a.item))
            if not matches(task):
                raise ValueError("找不到指定记录。")
            if name == TASKS:
                check_dialog_owner(task)
            if task["state"] not in OPEN and not (task["state"] == "done" and a.op == "archive"):
                raise ValueError("已关闭，不能改写历史。")
            if a.op == "archive" and task["state"] != "done":
                raise ValueError("请先完成任务。")
            if blocked(rows, task) and a.op not in ("plan", "pause", "wait"):
                raise ValueError("依赖尚未完成。")
            if a.op in ("plan", "progress", "check", "wait"):
                required(a.text, "--text")
            if a.next_step:
                task["step"] = required(a.next_step)
            if a.op == "check" and name == TASKS and (task.get("session") or claimed_files(task)):
                from workspace_team import mark_verified
                mark_verified(root, task, a.text)
                task["checked_files"] = verification_files(root, task)
            if a.op == "finish" and name == TASKS:
                if task.get("stage_verified") is not None:
                    if task["stage_verified"] != verification_files(root, task):
                        raise ValueError("阶段验收后文件变化，请重新核验。")
                    task.pop("stage_verified")
                from workspace_team import require_accepted
                require_accepted(root, task)
                require_current_check(root, task)
                if task.get("checked_attempts", 0) != task.get("attempts", 0) or not any(
                        e["event"] in ("check", "checkpoint") for e in task["history"]):
                    raise ValueError("最近修改或接手后尚无验证记录，请先用 records check 编号 --text 记录实际结果。")
            state = {"wait": "waiting", "resume": "active", "start": "active", "finish": "done",
                     "archive": "archived", "pause": "paused"}.get(a.op)
            if state in ("paused", "waiting", "done") and (task.get("handoff_watch") or task.get("handoff_gap")):
                note = changed_note(root, task)
                if note:
                    record(task, "progress", note + "。具体结果见任务说明及核验记录。")
                    task.pop("handoff_recorded", None)
                if state == "done":
                    task.pop("handoff_watch", None)
                    task.pop("handoff_gap", None)
                else:
                    preserve_gap(root, task)
            if a.op == "resume" and name == TASKS:
                preserve_gap(root, task)
            if a.op == "wait":
                task["waiting_for"] = a.waiting_for
            record(task, a.op, a.text or LABEL.get(state, a.op), state)
            if name == TASKS and a.op == "check":
                bind_check(root, task)
        if constraint is not None:
            task["requirement"] = constraint
            task["had_temporary_scope"] = True
        elif getattr(a, "clear_requirement", False) or a.op == "finish":
            task.pop("requirement", None)
        if paths:
            if task["agent"] != "codex":
                raise ValueError("仅 Codex 任务可以登记协作文件，请指定 --agent codex。")
            from workspace_sync import resolve_files
            task["planned"] = resolve_files(root, project_for(root, task["project"]), paths)
            if task.get("team") and task["planned"] != task["team"]["paths"]:
                raise ValueError("使用 agent plan --task 重新安排协作范围。")
        if (name == TASKS and task["agent"] == "codex" and task.get("session")
                and a.op in ("start", "resume", "recover")
                and not (task["kind"] == "client" and task["title"] == "客户端工作，待核实进度")):
            normalized = " ".join(task["title"].casefold().split())
            for other in rows.values():
                if (other is not task and other["project"] == task["project"] and other["agent"] == "codex"
                        and other.get("session") and other["state"] in ("active", "review")
                        and normalized == " ".join(other["title"].casefold().split())
                        and not (claimed_files(task) and claimed_files(other))):
                    raise ValueError(f"已有同名任务 {other['id']}。请先核对分工，独立任务请区分标题或文件。")
        if name == TASKS and task["agent"] == "codex" and (paths or a.op in ("recover", "resume")):
            from workspace_sync import check_overlap
            check_overlap(rows, task["project"], task.get("session"),
                          claimed_files(task), exclude=task["id"],
                          extra=task.get("extra_paths", ()))
        if name == TASKS and a.op == "progress" and a.next_step:
            noted_handoff(root, task)
        elif name == TASKS and a.op in ("start", "recover"):
            remember_decisions(project_for(root, task["project"]), task)
        if name == TASKS and a.next_step and task["agent"] == "codex" and (a.op != "progress" or not task.get("session")):
            # A plan is not a report. Keep handoff gaps and observed edits intact.
            anchor_plan(root, task, project_for(root, task["project"]))
        result = show(rows, task, root=root)
        if (a.op == "start" or (a.op == "plan" and paths)) and name == TASKS and task.get("session"):
            from workspace_team import plan_hint
            cfg = metadata(project_for(root, task["project"]))
            suggestion = plan_hint(task, cfg["workflow"]) if cfg.get("profile", {}).get("roles") != [] else ""
            if suggestion:
                result += "\n  " + suggestion
    print(result)
    if name == TASKS and a.op == "check" and task.get("stage_base") and task.get("checked_files"):
        from workspace_stage import passed
        if passed(a.text):
            print("已记录通过的验收。核对提交范围请用 stage plan", task["id"])
    if name == TASKS and a.op == "finish":
        try:
            from workspace_memory import learn
            learn(root, task, a)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(f"任务已关闭，候选记忆保存失败，请用 knowledge inbox 核对。{exc}", file=sys.stderr)
        from workspace_project_sync import finish
        finish(root, task, getattr(a, "no_push", False) or task.get("stage_local_only", False))


def auto_event(root, project, agent, session, event, folder=None, targets=(), *, turn=None, continued=False):
    """No prompts, commands, outputs, transcripts or credentials in the ledger."""
    token = identity(session)
    with edit(root, TASKS, wait=2) as rows:
        task = next((r for r in rows.values() if r["project"] == project.name and r["session"] == token
                     and r["agent"] == agent and r["state"] in OPEN), None)
        if event == "PreToolUse":
            if agent == "codex":
                from workspace_team import check_actor
                check_actor(rows, project.name, token)
            if agent == "codex" and targets:
                from workspace_sync import check_overlap, path_hash
                if task and task.get("team") and not {path_hash(p) for p in targets}.issubset(
                        {path_hash(p) for p in task["team"]["paths"]}):
                    raise ValueError("编辑超出当前复核范围，请先重新安排。")
                check_overlap(rows, project.name, token, targets)
            if any(r["project"] == project.name and r["agent"] == agent and r["state"] in OPEN
                   and token in r.get("previous_sessions", ()) for r in rows.values()):
                raise ValueError("原任务已由新会话接手，请核对进展。")
            if not task:
                task = add(rows, project.name, "客户端工作，待核实进度", agent, "client", session=token)
                remember_decisions(project, task)
                from workspace_project_sync import snapshot
                snapshot(root, task, starting=True)
            if task["state"] in ("paused", "waiting") or blocked(rows, task):
                raise ValueError("任务暂停或依赖未完成，先核对记录再继续。")
            watch = task.get("handoff_watch")
            new_turn = turn and watch and watch.get("turn") and turn != watch["turn"]
            # A shell write often has no structured target. It must not consume a turn
            # boundary and erase the need to repair a previous observable edit.
            check_scope = targets or task.get("planned") or (new_turn and watch.get("before"))
            if (agent == "codex" and new_turn and not task.get("reported_files")
                    and check_scope and (task.get("handoff_gap") or changed_note(root, task))):
                watch["repair_turn"] = turn
                return (f"上一轮编辑中断，先核对差异并用 records progress {task['id']} "
                        "--text 实际进展 --next 下一步 补交接。")
            if agent == "codex" and task.get("reported_files") and (
                    task["state"] == "review" or not watch or new_turn):
                issue = handoff_issue(root, task, check_project=False)
                if issue and check_scope:
                    reason = ("上次报告的文件需要核对，请先读取差异，再用 records progress "
                              + task["id"] + " --text 核对结果 --next 新计划 补交接。")
                    if new_turn and watch.get("noted_at") != task.get("attempts"):
                        # Preserve the interrupted attempt and deliver its repair in the new
                        # turn. Never register the refused tool as a successful attempt.
                        watch["repair_turn"] = turn
                        return reason
                    raise ValueError(reason)
            if task["state"] == "review":
                record(task, "continue", "继续本次任务", "active")
            task["attempts"] = task.get("attempts", 0) + 1
            if targets and task.get("team"):
                task["team"]["edits"] = task["team"].get("edits", 0) + 1
            task["updated"] = task["attempted_at"] = timestamp(precise=True)
            if task.setdefault("location", identity(str(folder))) != identity(str(folder)):
                raise ValueError("任务原目录已变更，先核对并收尾。")
            if agent == "codex":
                watch_handoff(task, turn, folder, targets)
            if not targets:
                task["shell"] = True
            else:
                saved = task.setdefault("targets", {})
                for path in targets:
                    if path not in saved:
                        if len(saved) >= 8 or len(path) > 300:
                            task["truncated"] = True
                            if agent == "codex":
                                extra = task.setdefault("extra_files", {})
                                if path not in extra:
                                    if len(extra) >= 512 or len(path) > 4096:
                                        raise ValueError("编辑目标超过跟踪上限，先核对并收尾，再分批处理。")
                                    extra[path] = stamp(folder, path)
                        else:
                            saved[path] = stamp(folder, path)
        elif task and event == "Stop" and task["state"] == "active":
            if agent == "codex":
                return stop_codex(root, task, turn, continued, rows=rows)
            record(task, "stop", "本轮结束，尚未确认完成。请核对工作稿和最新交接。", "review")


def current_record(root, project, rows=None):
    """Never attach a Codex command to a different dialog or a standalone human task."""
    sid = os.environ.get("CODEX_THREAD_ID")
    if not sid:
        return None
    token = identity(identity(sid)[:24])
    if rows is None:
        rows = load(root, TASKS)
    opened = [r for r in rows.values() if r["project"] == project.name
              and r["agent"] == "codex" and r["state"] in OPEN]
    if any(token in r.get("previous_sessions", ()) for r in opened):
        raise ValueError("原任务已由新会话接手，请核对 sync。")
    matches = [r for r in opened if r.get("session") == token]
    if len(matches) > 1:
        raise ValueError("本对话有多项未关闭任务，请先核对记录并指定 --record。")
    if not matches:
        return None
    key = matches[0]["id"]
    if matches[0]["state"] != "active":
        raise ValueError(f"本对话任务暂未恢复，请先 records show {key} 核对，确认后 records resume {key}。")
    return key


def check_write_task(root, project, key, rows):
    """A Stop, recovery or new binding may have raced the initial selection."""
    if not key:
        if current_record(root, project, rows):
            raise ValueError("本对话新登记了任务，请核对后重试。")
        return None
    row = rows.get(verify_id(key))
    if not row or row.get("project") != project.name or row.get("state") != "active":
        raise ValueError("关联任务已变化，请先运行 records show 核对。")
    check_dialog_owner(row)
    return row


def checkpoint_task(root, project, args):
    """Recheck ownership inside the writer lock, before recording project decisions."""
    if not args.record and not os.environ.get("CODEX_THREAD_ID"):
        return
    row = check_write_task(root, project, args.record, load(root, TASKS))
    if not row:
        return
    if row.get("stage_verified") is not None and row["stage_verified"] != verification_files(root, row):
        raise ValueError("阶段验收后文件已变化，请重新核验。")
    args.record_time = row["updated"]
    args.receipts = {e["receipt"] for e in row["history"] if e.get("receipt")}
    if row["agent"] == "codex" and row.get("session"):
        args.prior_decisions = row.get("decision_versions")


def match_record(root, project, key):
    row = load(root, TASKS).get(verify_id(key))
    if row and row["project"] == project.name:
        check_dialog_owner(row)
    return row and row["project"] == project.name and row["state"] == "active"


def notify_progress(root, project, action, args, *, lock_held=False):
    """Never let a sidecar error turn a successful delivery into a failed retry."""
    try:
        if not private_root(root).is_dir() and not (action == "checkpoint" and getattr(args, "decision_key", None)):
            return
        with edit(root, TASKS, wait=2, lock_held=lock_held) as rows:
            key = getattr(args, "record", None)
            active = [r for r in rows.values() if r["project"] == project.name and r["state"] == "active"
                      and (r["id"] == key if key else not os.environ.get("CODEX_THREAD_ID") and not r.get("session"))]
            if key and len(active) != 1:
                raise ValueError("交接期间任务状态发生变化，未覆盖其进度。")
            if len(active) == 1:
                task = active[0]
                if action == "checkpoint" and (
                        task["updated"] != getattr(args, "record_time", task["updated"]) or
                        (hasattr(args, "checkpoint_mark") and project_mark(project) != args.checkpoint_mark)):
                    raise ValueError("交接期间任务或项目状态发生变化，未覆盖更新的进度。")
                check_dialog_owner(task)
                if action == "publish":
                    note = "已发布 " + args.version
                elif action == "verify":
                    note = "交接依据核验通过" if args.handoff else "核验命令成功"
                else:
                    note = {"checkpoint": "交接已保存", "register": "已登记依据", "import": "材料已接收"}[action]
                if action == "checkpoint":
                    note += " · " + args.done + " · " + args.checked
                    task["step"] = getattr(args, "next", "") or getattr(args, "next_step", "") or ""
                    if task["step"]:
                        noted_handoff(root, task)
                proof = getattr(args, "verified_receipt", None)
                if (action == "checkpoint" or task["history"][-1]["text"] != note
                        or (proof and task["history"][-1].get("verified_receipt") != proof) or
                        task.get("checked_attempts", 0) != task.get("attempts", 0)):
                    if action in ("verify", "checkpoint") and (task.get("session") or claimed_files(task)):
                        task["checked_files"] = verification_files(root, task)
                    record(task, "check" if action == "verify" else action, note)
                    if action == "checkpoint":
                        task["history"][-1]["acceptance"] = args.checked
                    if action == "checkpoint" and getattr(args, "receipt", None):
                        task["history"][-1]["receipt"] = args.receipt
                    if proof:
                        # Verification is not proof that this task wrote the checkpoint.
                        task["history"][-1]["verified_receipt"] = proof
                    if action in ("verify", "checkpoint"):
                        bind_check(root, task)
        if action == "checkpoint" and getattr(args, "decision_key", None) and getattr(args, "decision", None):
            from workspace_memory import candidate
            candidate(root, project, args.decision, "HANDOFF.md", args.decision_key,
                      kind="project", decision=True, checked=args.checked, lock_held=lock_held)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"主操作已保存，私人进展记录待核对：{exc}", file=sys.stderr)


def agenda(root):
    from workspace_resume import collect, short
    groups = {name: [] for name in ("可推进", "先核对", "等待或暂停", "状态未登记", "已完成")}
    from workspace_runtime import data_file
    from workspace_delivery import state_of

    def ledger_mark():
        try:
            return state_of(data_file(root, TASKS).lstat())
        except FileNotFoundError:
            return None

    snapshot = ledger_mark()
    ledger = load(root, TASKS)
    if not isinstance(ledger, dict):
        raise ValueError("任务记录格式异常，请先核对 health。")
    by_project = {}
    for key, task in ledger.items():
        if not isinstance(task, dict) or not isinstance(task.get("project"), str):
            raise ValueError("任务记录无法归属项目，请先核对 health。")
        by_project.setdefault(task["project"], {})[key] = task
    for name in engine().project_ids(root):
        try:
            data = collect(root, engine().existing_project(root, name), details=False, ledger=by_project.get(name, {}))
            action = data["action"]
            blocked_tasks = [t["label"] for t in data["tasks"] if not t["active"]]
            if not data["registered"]:
                group = "状态未登记"
                action = data["condition"] or "先核对交接并明确项目状态。"
            elif data["status"] == "done":
                group = "已完成"
            elif data["status"] == "paused" or data["mode"] == "hold":
                group = "等待或暂停"
            elif any(t["active"] for t in data["tasks"]):
                group = "先核对"
                if any(t["active"] and t["owner"] == "其他对话" for t in data["tasks"]):
                    action = "其他对话未收尾。 " + action
            elif blocked_tasks:
                group, action = "等待或暂停", "、".join(dict.fromkeys(blocked_tasks)) + "。 " + action
            else:
                group = "可推进" if data["mode"] == "plan" else "先核对"
            title = ("  " + data["title"]) if name != data["title"] else ""
            groups[group].append(f"  {name}{title}　{short(action, 220)}")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            groups["先核对"].append(f"  {name}　未能核验，先运行 doctor。{exc}")
    if snapshot != ledger_mark():
        raise ValueError("汇总期间任务记录已变化，请重新运行 today。")
    for group, lines in groups.items():
        if lines or group == "可推进":
            print(f"{group}（{len(lines)}）")
            for line in lines:
                print(line)


def run(root, args):
    if args.action == "today":
        agenda(root)
        print("私人任务与待办")
        if not pending(root, limit=100):
            print("没有未完成的记录。")
    elif args.action == "knowledge":
        from workspace_memory import run as memory
        memory(root, args)
    else:
        task_command(root, args)
