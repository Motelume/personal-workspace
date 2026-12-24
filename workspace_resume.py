"""Read a fresh handoff, project task ledger and authoritative release receipts."""
import json
import os
import re
import subprocess

from workspace_common import metadata, project_state, safe_child, state_label, validate_slug
from workspace_decisions import FINGERPRINTS, GIT_FIELD, latest_handoff, matching_stamp, parse_decisions
from workspace_delivery import check_version_details, state_of
from workspace_evidence import compare_snapshot, declared_repo_files
from workspace_locations import check_entries, read_locations
from workspace_profile import profile_text
from workspace_runtime import data_file, engine, identity, load, verify_id
from workspace_sources import handoff_material_note, material_context
from workspace_status import (compare_handoff, handoff_fields, latest_group, project_document,
                              scan_versions, time_window)
from workspace_sync import clean, summary
from workspace_work import INBOX, TASKS, OPEN, claimed_files, task_label, handoff_issue, inspection, recovery_files


def short(value, limit=145):
    value = clean(value)
    return value if len(value) <= limit else value[:limit-1] + "…"


def git_environment(folder):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GIT_CEILING_DIRECTORIES=str(folder.parent),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return env


def git_info(folder, *, tip_only=False):
    """Never let Git walk up to an enclosing repository or inherit another index."""
    if not folder:
        return None
    try:
        if not safe_child(folder, ".git").exists():
            return None
        env = git_environment(folder)
        git = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull]
        if tip_only:
            # Status scans tracked files even with --untracked-files=no. Most prompt
            # events need just the ref and object ID, including same-commit switches.
            tip = subprocess.run([*git, "rev-parse", "HEAD", "--symbolic-full-name", "HEAD"],
                                 cwd=folder, env=env, capture_output=True, timeout=2)
            fields = tip.stdout.decode("utf8", "replace").splitlines()
            if not tip.returncode and len(fields) == 2 and re.fullmatch(r"[0-9a-f]{40,64}", fields[0]):
                commit, ref = fields
                if ref == "HEAD" or ref.startswith("refs/heads/"):
                    branch = "(detached)" if ref == "HEAD" else ref[len("refs/heads/"):]
                    return dict(branch=clean(branch), commit=commit)
            # No commit yet, or a nonstandard ref. Preserve the porcelain fallback.
        cmd = [*git, "status", "--porcelain=v2", "--branch", "-z", "--ignore-submodules=all",
               "--untracked-files=no" if tip_only else "--untracked-files=normal"]
        result = subprocess.run(cmd, cwd=folder, env=env, capture_output=True, timeout=2 if tip_only else 5, check=True)
        lines = iter(result.stdout.decode("utf8", "replace").split("\0"))
        branch = commit = ""
        changed = untracked = conflicts = staged = unstaged = 0
        paths, work_marks = [], []
        def sample(code, path):
            if len(paths) < 8:
                paths.append({"status": code, "path": short(path, 150)})
            # Porcelain does not change when a dirty file is edited again.
            # Keep only a bounded metadata digest. Never open arbitrary worktree files.
            if not tip_only and len(work_marks) < 128:
                try:
                    info = safe_child(folder, path.rstrip("/")).lstat()
                    work_marks.append((info.st_size, info.st_mtime_ns))
                except (ValueError, OSError):
                    work_marks.append(None)
        for line in lines:
            if line.startswith("# branch.head "):
                branch = line[14:]
            elif line.startswith("# branch.oid "):
                commit = line[13:]
            elif line.startswith("? "):
                untracked += 1
                sample("?", line[2:])
            elif line.startswith(("1 ", "2 ", "u ")):
                changed += 1
                conflicts += int(line.startswith("u "))
                xy = line[2:4]
                if line[0] != "u":
                    staged += int(xy[0] != ".")
                    unstaged += int(xy[1] != ".")
                sample(xy, line.split(" ", {"1": 8, "2": 9, "u": 10}[line[0]])[-1])
                if line.startswith("2 "):
                    next(lines, None)  # original name in a rename record
        if not branch:
            raise ValueError("无法识别分支")
        return dict(branch=clean(branch), commit=commit, changed=changed, untracked=untracked, conflicts=conflicts,
                    staged=staged, unstaged=unstaged, paths=paths, shape=identity(result.stdout),
                    work_mark=identity(work_marks), sampled=len(work_marks))
    except (ValueError, OSError, subprocess.SubprocessError):
        return {"error": "Git 状态不可用，请在原目录核对分支与差异。"}


def revision_label(info):
    return "尚无提交" if info["commit"] == "(initial)" else info["commit"][:8]


def branch_marker(info):
    """A plan follows a branch across normal commits. Detached checkouts follow the object."""
    if not info:
        return "none"
    branch = info.get("branch", "")
    if info.get("error") or not branch or "[已隐藏]" in branch:
        return "!unknown"
    return identity((branch, info.get("commit") if branch == "(detached)" else None))[:24]


def git_marker(info):
    """Bind the branch, tip and porcelain status, never a patch, message or remote URL."""
    if not info or info.get("error"):
        return {"unknown": True}
    return {k: info[k] for k in ("branch", "commit", "shape", "work_mark") if k in info}


def git_drift(latest, current):
    markers = [line[len(GIT_FIELD):] for line in latest.prose() if line.startswith(GIT_FIELD)]
    if not markers:
        return ""
    try:
        previous = json.loads(markers[0])
        if len(markers) != 1 or not isinstance(previous, dict) or previous.get("unknown"):
            raise ValueError()
        if not current or current.get("error"):
            return "交接时有 Git 仓库，当前无法核实。"
        if previous["branch"] != current["branch"]:
            return "Git 分支已切换，先核对当前分支对应的任务。"
        if previous["commit"] != current["commit"]:
            return "Git 提交已变化，先对照交接后的提交。"
        if previous["shape"] != current["shape"]:
            return "Git 变更清单已变化，先核对暂存、未暂存和新增文件。"
        if "work_mark" in previous and previous["work_mark"] != current.get("work_mark"):
            return "Git 未提交文件属性有变化，先重新核对实际差异。"
    except (KeyError, ValueError, TypeError, RecursionError):
        return "交接中的 Git 现场无法确认，先核对当前工作树。"
    return ""


def dialogs(root, name, since, *, session=None, ledger, git):
    """This is a read, never consume the per-dialog notification cursor."""
    sid = os.environ.get("CODEX_THREAD_ID")
    token = identity(session) if session else identity(identity(sid)[:24]) if sid else None
    result, recent, marks = [], None, {"_branch": branch_marker(git)}
    for task in ledger.values():
        if task["project"] != name:
            continue
        if task["state"] in ("done", "archived"):
            # A closure immediately following this task's own checkpoint adds no work.
            # An independent task may complete with just a check and a finish event.
            if not since:
                continue
            later = []
            for row in reversed(task["history"]):
                if row["event"] == "checkpoint" or time_window(row["time"])[0] <= since:
                    break
                later.append(row)
            relevant = next((r for r in later if r["event"] in
                             ("progress", "publish", "register", "import", "team-accept")), None)
            checked = next((r for r in later if r["event"] == "check"), None)
            closure = next((r for r in later if r["event"] == "finish"), None)
            if closure and (relevant or checked or any(r["event"] == "start" for r in later)):
                when = time_window(closure["time"])[0]
                if recent is None or when > recent[0]:
                    progress = closure["text"]
                    if progress == "已完成":
                        progress = (relevant or checked or closure)["text"]
                    recent = (when, dict(id=verify_id(task["id"]), progress=short(progress)))
            continue
        if task["state"] not in OPEN:
            raise ValueError("未知的任务状态")
        mine = bool(token and task.get("session") == token and task["agent"] == "codex")
        bound = bool(task.get("session"))
        owner = "本对话" if mine else "其他对话" if bound else "项目记录"
        warnings = []
        problem = handoff_issue(root, task, warnings=warnings, marks=marks)
        gap = bool(problem)
        observed = {}
        if gap:
            try:
                current = recovery_files(root, task)
                observed = {clean(k): v for k, v in inspection(task, current).items()}
            except (ValueError, OSError):
                problem = "原目录无法确认，请核对关联。"
        active = task["state"] in ("active", "review")
        files = claimed_files(task)
        info = summary(task, root, problem=problem, marks=marks)
        result.append(dict(id=verify_id(task["id"]), owner=owner, agent=task["agent"],
                           title=short(task["title"]), state=task["state"], label=task_label(task),
                           active=active, gap=gap, team=info.get("分工", ""), recovery=clean(problem), observed=observed, updated=task["updated"], files=[clean(f) for f in files],
                           requirement=info.get("仅本任务", ""), observation=info.get("文件观察", ""),
                           delivery=info.get("交付历史", ""),
                           partial=bool(task.get("truncated") or task.get("shell")),
                           step=info.get("下一步", "") if mine and not gap and active else "",
                           progress=short(info.get("进展", "")) if not gap else "本轮进度待核对",
                           check=short(info.get("核验", "")), warning=short(info.get("核对提示", "") or ("无法独立核实文件内容，请回读　" +
                                      clean("、".join(warnings)) if warnings else ""))))
    result.sort(key=lambda r: (r["active"], r["gap"], r["owner"] != "本对话", r["updated"]), reverse=True)
    return result, recent[1] if recent else None


def release_info(project, versions, problems, cfg, inputs, replacements, decisions, scope_issue):
    """Apply the same evidence and scope tests as verify --history, newest first."""
    answer = dict(latest=[item[1] for item in latest_group(versions)], version=None, files=[], reasons=[],
                  methods=[], ambiguous=False)
    if problems or scope_issue or decisions is None:
        if problems or versions:
            answer["reasons"].append("交付记录、材料或约定不完整，无法选定相符版本。")
        return answer
    matched = []
    for window, name, receipt in versions:
        if matched and window[1] < matched[0][0][0]:
            # A coarse timestamp later in the list can still overlap the first.
            continue
        try:
            check = check_version_details(project, name, registered_inputs=inputs, replacements=replacements,
                                          current_decisions=decisions, registered_methods=cfg.get("methods", []))
            if check.receipt != receipt or time_window(check.created_at) != window:
                raise ValueError("核验期间凭据变化")
        except (ValueError, OSError, RecursionError):
            answer["reasons"].append(f"{name} 成果或凭据无法核验")
            continue
        issues = []
        if not check.sources_match:
            issues.append("所列依据变化或无法读取")
        if not check.materials.matches:
            issues.append(check.materials.summary())
        if not check.decisions.matches:
            issues.append(check.decisions.summary())
        if issues:
            answer["reasons"].append(name + "　" + "，".join(issues))
        else:
            matched.append((window, name, check))
    if len(matched) > 1 or len(answer["latest"]) > 1:
        answer["ambiguous"] = True
        answer["reasons"].append("多份交付时间重叠，需人工核对先后。")
    elif matched:
        _, name, check = matched[0]
        answer.update(version=name, files=list(map(str, check.preview_files)), methods=list(check.methods))
    return answer


def changes(root, project):
    """Detect stale reads without writing a lock, ledger, or cached report."""
    files = (project / "project.json", project / "HANDOFF.md", project / "TASK.md",
             root / "workspace.json", data_file(root, TASKS), data_file(root, INBOX))
    def mark(file):
        try:
            return state_of(file.lstat())
        except FileNotFoundError:
            return None

    try:
        folder = safe_child(project, "deliverables")
        versions = frozenset((p.name, mark(p)) for p in folder.iterdir() if not p.name.startswith("."))
    except (ValueError, OSError):
        versions = None
    return (tuple(mark(file) for file in files), versions)


def evidence_info(project, folder, checkpoint):
    issues = []
    declared = checkpoint.evidence(issues=issues)
    external = declared_repo_files(checkpoint)
    if issues:
        raise ValueError("交接依据路径异常，请核对 HANDOFF.md。")
    if not any(line.startswith(FINGERPRINTS) for line in checkpoint.prose()):
        return dict(passed=0, total=len(declared) + len(external), status="未保存指纹", failures=[])
    rows = list(compare_snapshot(project, folder, checkpoint))
    failed = [clean(text) for ok, text in rows if not ok]
    return dict(passed=len(rows)-len(failed), total=len(rows), status="待核对" if failed else "相符",
                failures=failed)


def condition(step):
    """Only flag a clear opening condition in the latest next step. Never write state."""
    text = step.strip()
    if re.match(r"^(?:(?:本项|这项|本轮|该)?(?:工作|任务|研究|项目))?(?:已|暂时|继续|仍然|仍)?(?:暂停|暂缓|停止推进|冻结项目)", text):
        return "交接提示暂停，先确认是否恢复。"
    if re.match(r"^(?:项目已完成|工作已结束|本项目已结项|本轮已结束|无需继续)", text):
        return "交接提示已经结束，先确认是否有新任务。"
    if re.match(r"^(?:等待|等候|待|需|请先)(?:其他|另一|其它)?(?:对话|会话|窗口|Agent)", text, re.I):
        return "等待其他对话，先核对进度和文件范围。"
    if re.match(r"^(?:等待|等候|待|需|请先)(?:用户|你|本人)?(?:确认|选择|决定|审批|授权|回复|答复|批准)", text):
        return "等待用户决定，先确认授权或选择。"
    if re.match(r"^(?:等待|等候|待|取得|等到|收到|拿到|补齐后|需)(?:用户)?(?:提供|补充|补齐)?[^，。；]{0,22}(?:材料|资料|样本|数据|回执|附件|凭据|原件|文件)", text):
        return "等待材料，先确认输入是否齐全。"
    return ""


def collect(root, project, *, query="", session=None, details=True, ledger=None, receipts=None):
    """A conservative recommendation. Commands are generated from known IDs, never from notes."""
    initial = changes(root, project)
    name = validate_slug(project.name)
    cfg = metadata(project)
    status, reason, issue = project_state(cfg)
    risks = [issue] if issue else []
    folder = read_locations(root).get(name)
    routes = check_entries(root, name)
    if not folder and cfg.get("external_work"):
        routes.append("外部工作目录尚未关联，请确认原目录。")
    risks.extend(routes)
    git = git_info(folder) if not routes else None
    if git and git.get("error"):
        risks.append(git["error"])
    if git and git.get("conflicts"):
        risks.append("Git 存在未合并的文件。")
    goal, goal_issue, _ = project_document(project, "TASK.md", limit=1200)
    note, note_issue, _ = project_document(project, "HANDOFF.md")
    risks.extend(x for x in (goal_issue, note_issue) if x)
    latest = latest_handoff(note or "")
    drift = git_drift(latest, git)
    if drift:
        risks.append(drift)
    since = None
    if latest.date is not None:
        try:
            since = time_window(latest.date)[1]
        except (ValueError, OverflowError):
            risks.append("交接日期无法核对，请查阅原记录。")
    damaged = False
    if len(latest.lines) > 1 and latest.lines[1][0].startswith("<!-- workspace-checkpoint:"):
        if not matching_stamp(latest):
            damaged = True
            risks.append("最新交接保存后发生变化，请核对原记录。")
    fields = handoff_fields(latest, markdown=False, limit=4096)
    registered = "project_state" in cfg
    caution = condition(fields.get("next", "")) if not damaged else ""
    if caution and status == "active":
        risks.append(caution + ("请核对登记状态和交接是否一致。" if registered else "旧项目尚未登记状态。"))
    decisions = parse_decisions(note or "")
    agreements = decisions.snapshot() if note is not None and not damaged else None
    if agreements is None:
        risks.append("具名约定有缺口，先核对原始记录。")
    inputs, replacements, scope_issue = material_context(cfg)
    if scope_issue:
        risks.append(scope_issue)
    revision = handoff_material_note(latest, replacements)
    if revision:
        risks.append(revision)
    try:
        if ledger is None:
            ledger = load(root, TASKS)
        records, recent = dialogs(root, name, since, session=session, ledger=ledger, git=git)
        ledger_issue = None
    except (ValueError, OSError, TypeError, AttributeError, KeyError):
        records, recent = [], None
        ledger_issue = "无法读取任务记录，请先运行 health 检查。"
        risks.append(ledger_issue)
    active = [task for task in records if task["active"]]
    if recent:
        risks.append("另有已关闭任务在交接后登记过进展，先确认原计划是否还适用。")
    if not active and records:
        risks.append("仍有暂停或等待中的任务，需核对条件。")
    try:
        evidence = evidence_info(project, folder if not routes else None, latest)
    except (OSError, ValueError, TypeError) as exc:
        evidence = dict(status="待核对", failures=[short(str(exc))], total=0, passed=0)
    if evidence["failures"]:
        risks.append("最新交接依据与现场不一致或无法核验。")
    if evidence["total"] and evidence["status"] == "未保存指纹":
        risks.append("交接列出的文件没有指纹，需要回读。")
    versions, problems = scan_versions(project)
    if not problems and not (project / "deliverables").is_dir():
        problems.append("deliverables/ 目录缺失。")
    if problems:
        risks.append("deliverables/ 文件或目录不完整，请先核实。")
    newer, uncertain = compare_handoff(latest, latest_group(versions))
    if newer or uncertain:
        risks.append("交接后有新成果或交付先后待核，避免重复发布。")
    release = release_info(project, versions, problems, cfg, inputs, replacements, agreements, scope_issue)
    if release["reasons"]:
        risks.append("有正式成果需要重新核对适用范围。")
    if status != "active":
        risks.append("项目未处于进行中状态，先确认是否继续。")
    try:
        profile = profile_text(root, cfg) if details else ""
    except (ValueError, OSError):
        profile = "项目能力配置未能加载，请运行 doctor 检查。"
    from workspace_memory import recall
    try:
        memory = []
        if details:
            memory = recall(root, project, query, ledger=ledger)
        elif session:
            memory = recall(root, project, "", ledger=ledger, only_kind="preference", limit=1, receipts=receipts)
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        memory = []
        risks.append("记忆来源无法核对，本次跳过。请检查 knowledge audit。")
    from workspace_consistency import warnings
    risks.extend(warnings(root, name, git=git, ledger=ledger))
    if active:
        # An open task alone is expected on resume. Separate it from substantive hazards.
        if risks or len(active) > 1:
            for task in records:
                task["step"] = ""
        risks.append("有尚未收尾的任务，先核对范围，避免覆盖或重复执行。")
    if changes(root, project) != initial or (folder and not routes and git_info(folder) != git):
        raise ValueError("核对期间项目、任务或 Git 状态已变化，请重新运行智能接续。")
    cli = engine().invocation(root, absolute=True)
    follow = ""
    proposal = None
    mode = "review"
    if routes or ledger_issue or issue:
        step, follow = "先检查目录关联与工作区状态。", "health"
    elif status != "active":
        step = "先确认是否恢复此项目。" + reason
        mode = "hold"
    elif goal_issue or note_issue or agreements is None or scope_issue:
        step, follow = "先查阅缺失或异常的项目记录。", f"resume {name}"
    elif active:
        task = active[0]
        step = f"核对{task['owner']} {task['id']} 的进展和文件范围。"
        if task["gap"]:
            step += "本轮交接不完整，先检查实际差异。"
        if task["owner"] != "本对话":
            step += "不要直接接手或覆盖。"
        follow = "records show " + task["id"]
    elif caution:
        step, mode, follow = caution, "hold", f"state {name}"
    elif not registered:
        step, follow = "旧项目未登记状态，先核对交接和恢复条件。", f"state {name}"
    elif git and (git.get("error") or git.get("conflicts")):
        step = "在原项目目录核对 Git 状态，先处理未合并的文件或读取问题。"
    elif drift:
        step = drift
    elif evidence["failures"]:
        step, follow = "先核对发生变化的交接依据。", f"verify --handoff --project {name}"
    elif revision:
        step, follow = "先按替换记录确认当前输入，再重算受影响的部分。", f"resume {name}"
    elif release["reasons"] or newer or uncertain:
        step, follow = "核对交付凭据和有效约定，再判断能否引用已有成果。", f"verify --history --project {name}"
        # A later checkpoint can explicitly revise the plan when changing a named decision.
        # Keep it distinct from the safety check; never substitute a superseded release's plan.
        if (since and versions and not problems and not recent and not records and not newer and not uncertain
                and latest.date and time_window(latest.date)[0] > max(window[1] for window, _, _ in versions)
                and any(event.date == latest.date for event in decisions.active.values())
                and fields.get("next") and not fields["next"].endswith("…")):
            proposal = clean(fields["next"])
    elif recent:
        step, follow = "核对交接后已完成的工作，避免重复执行。", "records show " + recent["id"]
    elif records:
        step, follow = "先核对任务的暂停或等待条件。", "records show " + records[0]["id"]
    elif risks:
        step, follow = "回读最新交接与所列依据。", f"resume {name}"
    elif fields.get("next") and not fields["next"].endswith("…"):
        step = clean(fields["next"])
        mode = "plan"
    else:
        step = "查阅 TASK.md 与 HANDOFF.md，明确本轮目标。"
    return dict(project=name, title=clean(cfg["title"]), registered=registered, condition=caution,
                status=status if registered else None, reason=clean(reason),
                workdir=str(folder or project / "work") if not routes else None, record_dir=str(project),
                goal=short(next((line for line in (goal or "").splitlines()
                                 if line.strip() and not line.lstrip().startswith("#")), ""), 260),
                workflow=cfg["workflow"], profile=profile, recent=recent, memories=memory,
                git=git, git_drift=drift, date=latest.date, done=clean(fields.get("done", "")) if not damaged else "",
                decisions={k: clean(v) for k, v in agreements.items()} if agreements is not None else None,
                evidence=evidence, release=release, inputs=inputs, tasks=records, risks=list(map(clean, risks)),
                mode=mode, action=step, proposal=proposal, command=f"{cli} {follow}" if follow else None)


def session_brief(root, project, session, source, *, receipts=None):
    """Codex hooks know their session through the event, even without CODEX_THREAD_ID."""
    shown = {}
    data = collect(root, project, session=session, details=False, receipts=shown)
    rows = ["项目资料，仅供核对。", data["project"]]

    def offer(line):
        # Do not cut the end off a condition, negation or command to fit the budget.
        if len(" · ".join(rows + [line])) <= 510:
            rows.append(line)
            return True
        return False

    def bounded(value, limit, fallback):
        return value if len(value) <= limit and not value.endswith("…") else fallback

    mine = next((t for t in data["tasks"] if t["owner"] == "本对话"), None)
    if mine and mine["requirement"]:
        offer("仅本任务 " + mine["requirement"])
    if mine and source in ("compact", "resume"):
        offer("本对话 " + mine["id"] + " " + mine["label"])
        if mine["gap"]:
            offer(bounded(mine["recovery"], 85, "需补交接，请查 records show " + mine["id"]))
        elif mine["step"]:
            offer(bounded("待核实原计划 " + mine["step"], 80, "计划较长，先查 records show " + mine["id"]))
    distinct_risk = next((v for v in data["risks"] if v not in data["action"]), None)
    if distinct_risk:
        offer(bounded(distinct_risk, 70, "有待核对的风险，请读智能接续。"))
    if data["decisions"]:
        key, value = next(reversed(data["decisions"].items()))
        offer(bounded(f"约定 [{key}] {value}", 70, "约定较长，先查 decisions " + data["project"]))
    if mine and mine["id"] in data["action"] and source not in ("resume", "compact"):
        offer("已登记本会话任务，先核对进展与范围。")
    else:
        prefix = "下一步 " if data["mode"] == "plan" else ""
        offer(prefix + bounded(data["action"], 100, "先用智能接续读取完整条件。"))
    git = data["git"]
    if git and not git.get("error"):
        branch = bounded(git["branch"], 40, "分支名见智能接续")
        offer(f"{branch}@{revision_label(git)} 变更{git['changed']} 未跟踪{git['untracked']}")
    if mine and not mine["gap"] and mine["progress"] and source in ("compact", "resume"):
        offer(bounded(mine["progress"], 80, "进展较长，查 records show " + mine["id"]))
    if data["release"]["version"]:
        offer(bounded("已核验 deliverables/" + data["release"]["version"], 70, "已核验版本见智能接续。"))
    if data["done"]:
        offer("已做 " + bounded(data["done"], 85, "见最近交接。"))
    elif data["goal"]:
        offer("目标 " + bounded(data["goal"], 80, "见 TASK.md。"))
    if data["recent"]:
        offer("交接后 " + bounded(data["recent"]["progress"], 60, "另有进展，请核对任务记录。"))
    if data["memories"]:
        preference = data["memories"][0]
        hint = f'{preference["scope"]}偏好 {preference["text"]}'
        if offer(bounded(hint, 90, "有较长偏好，先核对 knowledge show " + preference["id"])):
            if receipts is not None:
                receipts.update(shown)
    return " · ".join(rows)


def render(data):
    state = state_label(data["status"], "") if data["status"] else "状态待核对"
    if not data["registered"]:
        state = "状态未登记"
    title = "" if data["title"] == data["project"] else " · " + data["title"]
    rows = [f"{data['project']} · {state} · 智能接续{title}", "优先动作　" + data["action"]]
    if data["command"]:
        rows.append("只读核对　" + data["command"])
    if data["proposal"]:
        rows.append("新约定附带的计划（核对后再采用）　" + data["proposal"])
    rows.append("工作目录　" + (data["workdir"] or "待核对，勿在其他目录代做"))
    if data["reason"]:
        rows.append("项目状态说明　" + data["reason"])
    if data["goal"]:
        rows.append("任务目标　" + data["goal"])
    git = data["git"]
    if git and not git.get("error"):
        rows.append(f"Git　{git['branch']} · {revision_label(git)} · 受管变更 {git['changed']} · 未跟踪项 {git['untracked']}")
        rows.append(f"已暂存 {git['staged']} · 未暂存 {git['unstaged']} · 冲突 {git['conflicts']}")
        if git.get("sampled", 128) < git["changed"] + git["untracked"]:
            rows.append("仅抽查前 128 项文件属性。关键依据须单独核验。")
        if git["paths"]:
            rows.append("变更示例　" + "、".join(p["status"] + " " + p["path"] for p in git["paths"][:4]))
    if data["risks"]:
        rows.append("注意　" + " ".join(data["risks"]))
    for task in data["tasks"][:6]:
        row = f"{task['owner']} {task['id']} · {task['label']} · {task['title']}"
        if task["progress"]:
            row += "　" + task["progress"]
        rows.append(row)
        if task.get("requirement"):
            rows.append("  仅本任务　" + task["requirement"])
        if task.get("observation") and not task["gap"]:
            rows.append("  文件观察　" + short(task["observation"]))
        if task.get("delivery"):
            rows.append("  交付历史　" + short(task["delivery"]))
        if task.get("step") and data["status"] == "active" and not data["condition"]:
            rows.append("  本对话原计划（核实后续做）　" + task["step"])
        if task["files"]:
            files = "、".join(task["files"][:4])
            suffix = f" 等 {len(task['files'])} 项" if len(task["files"]) > 4 else ""
            rows.append(("  涉及文件　" if task["active"] else "  历史范围　") + files + suffix)
        if task.get("team"):
            rows.append("  分工　" + task["team"] + "　agent board --task " + task["id"])
        if task["gap"]:
            rows.append("  " + short(task["recovery"]))
            changed = [(k, v) for k, v in task["observed"].items() if v not in ("未见变化", "仅登记计划，无原始指纹")]
            if changed:
                rows.append("  与最初记录比较（归属待核）　" + "、".join(v + " " + k for k, v in changed[:4]))
        if task["partial"]:
            rows.append("  另有 Shell 或未列全的目标，请核对实际差异。")
        if task["check"] or task["warning"]:
            rows.append("  " + " ".join(filter(None, [task["check"], task["warning"]])))
    if len(data["tasks"]) > 6:
        rows.append(f"其余 {len(data['tasks'])-6} 项请查 records list。")
    if data["recent"]:
        rows.append(f"交接后的已完成任务　{data['recent']['id']}　{data['recent']['progress']}")
    rows.append("上次交接　" + (data["date"] or "无日期") + "　" + (data["done"] or "请核对项目任务"))
    ev = data["evidence"]
    result = f"{ev['passed']}/{ev['total']} " if ev["total"] and ev["status"] != "未保存指纹" else ""
    rows.append("交接依据　" + result + ev["status"])
    rows.extend("  " + text for text in ev["failures"][:4])
    if data["decisions"] is None:
        rows.append("现行约定　待核对")
    else:
        rows.append("现行约定　" + ("无具名约定" if not data["decisions"] else ""))
        rows.extend(f"  [{key}] {value}" for key, value in data["decisions"].items())
    if data["inputs"]:
        rows.append("当前输入　" + "、".join(data["inputs"][:8]))
    rel = data["release"]
    if rel["version"]:
        rows.append("最近核验相符的版本　" + rel["version"] + "（请核对方法是否适用）")
        rows.extend("  " + f for f in rel["files"])
        if rel["methods"]:
            rows.append("  凭据所列方法　" + "、".join(rel["methods"]))
    elif rel["latest"] or rel["reasons"]:
        rows.append("正式成果　暂无法推荐可引用的版本。")
        rows.extend("  待核对　deliverables/" + name + "/" for name in rel["latest"][:5])
    else:
        rows.append("正式成果　尚无交付凭据。")
    rows.extend("  " + line for line in rel["reasons"][:4])
    rows.append("工作区记录　" + data["record_dir"] + "　流程 " + data["workflow"])
    if data.get("memories"):
        rows.append("已确认记忆（仅作参考，不改变项目约定或授权）")
        for item in data["memories"]:
            text = item["text"] if len(item["text"]) <= 160 else "内容较长，查 knowledge show " + item["id"]
            rows.append(f"  {item['id']} {item['scope']} · {item['label']}　{text}")
    if data["profile"]:
        rows.append(data["profile"])
    return "\n".join(rows)
