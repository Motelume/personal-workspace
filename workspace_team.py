"""Bounded, host-driven read-only review. Each round lives in its owning task."""
from datetime import datetime, timedelta
import json
import os
import re

from workspace_common import BEIJING, metadata, safe_child, timestamp
from workspace_connect import directory
from workspace_runtime import edit, file_digest, identity, load, new_id, project_for, required, verify_id
from workspace_sync import check_overlap, clean, resolve_files
from workspace_work import (TASKS, OPEN, blocked, branch_changed, check_dialog_owner, claimed_files,
                            current_branch, record)

OPS = ("plan", "board", "start", "progress", "report", "accept")
STATES = {"pending": "待启动", "running": "复核中", "pass": "通过", "fail": "未通过", "blocked": "受阻"}
GOALS = {
    "analyst": "梳理入口与依赖，指出未证实的假设。",
    "reviewer": "独立查找实现缺陷，标注严重程度、触发条件和文件位置。",
    "tester": "核对正常、失败和恢复用例，列出已测和未测行为。",
    "evidence": "逐项比对原始依据、适用条件及当前结论，标出差异。",
    "delivery": "复核交付版本、依据清单和遗漏，禁止发布。",
    "privacy": "仅检查指定文件的隐私边界，不回传敏感正文。",
}


def configure(p):
    p.add_argument("--project")
    p.add_argument("--limit", type=int, choices=(0, 1, 2), default=2, help="最多安排几名只读助手")
    p.add_argument("--apply", action="store_true", help="保存分工，实际会话由宿主启动")
    p.add_argument("--replace-paths", action="store_true", help="确认重排时用新清单替换原范围")
    p.add_argument("--json", action="store_true")
    p.add_argument("--text", help="助手报告、重新安排原因或主 Agent 验收结论")
    p.add_argument("--result", choices=("pass", "fail", "blocked"))


def path_role(name):
    path = name.casefold()
    if re.search(r"(?:privacy|credential|secret|auth|\.env|\.pem|脱敏|隐私)", path):
        return "privacy"
    if re.search(r"(^|/)(?:test[s_./]|spec[s_./])|[_\.](test|spec)\.|测试", path):
        return "tester"
    if re.search(r"(^|/)(?:deliverables|release|dist)/|发布", path):
        return "delivery"
    if re.search(r"\.(?:csv|jsonl|tsv|xlsx|parquet)$|材料|数据", path):
        return "evidence"
    if re.search(r"\.(?:py|js|ts|rs|java|c|cpp|go|sh)$", path):
        return "reviewer"
    return "analyst"


def propose(title, paths, workflow, limit):
    text = title.casefold()
    signals = [
        ("privacy", r"隐私|脱敏|凭据|敏感|privacy"),
        ("delivery", r"交付|发布|封存|打包|release"),
        ("tester", r"测试|回归|验证|修复|故障|test|bug"),
        ("evidence", r"材料|依据|数据|引用|结论|统计|论文|evidence"),
        ("reviewer", r"审查|代码|实现|重构|开发|迁移|review|refactor"),
        ("analyst", r"架构|依赖|需求|调研|分析|设计"),
    ]
    intent = [key for key, rule in signals if re.search(rule, text)]
    risk = set(intent) | {path_role(p) for p in paths}
    private = "privacy" in risk
    no_helpers = re.search(
        r"(?:请勿|不要|不用|不可|不许|不允许|不需要|不|禁止|无需|不得|别)\s*(?:使用|安排|调用|启动|开|派出)?\s*"
        r"(?:子\s*agent|子代理|助手|并行|委派)|独立完成|(?:do not|don't|never)\s+delegate|"
        r"\b(?:no|without)\s+(?:helpers?|sub[- ]?agents?)\b", text)
    small = len(paths) <= 1 and re.search(r"错别字|改个字|改字|拼写|标点|typo", text)
    distinct = len({path_role(p) for p in paths})
    complex_work = (len(paths) >= 3 or distinct >= 2 or len(intent) >= 2 or private
                    or "delivery" in risk or bool(re.search(r"并发|回滚|迁移|跨模块|恢复|concurren|rollback", text)))
    solo = no_helpers or (small and not private and "delivery" not in risk)
    n = 0 if solo else min(limit, 2 if complex_work else int(bool(intent) or len(paths) > 1))
    fallback = ["reviewer", "tester"] if workflow == "code" else ["evidence", "analyst"]
    file_roles = [r for r in ("privacy", "delivery", "tester", "reviewer", "evidence", "analyst") if r in risk]
    priority = (["privacy"] if private else []) + intent + file_roles + fallback
    chosen = list(dict.fromkeys(priority))[:n]
    focus = {role: [] for role in chosen}
    for path in paths:
        if chosen:
            role = path_role(path)
            focus[role if role in focus else min(chosen, key=lambda r: len(focus[r]))].append(path)
    for role in chosen:
        if not focus[role] and paths:
            # A second pass on one file must ask a different question.
            largest = max(chosen, key=lambda r: len(focus[r]))
            focus[role].append(focus[largest].pop() if len(focus[largest]) > 1 else paths[0])
    complexity = "独立完成" if not n else "单项复核" if n == 1 else "多角度复核"
    return dict(goal=clean(title), paths=paths, limit=limit, roles=chosen, focus=focus, complexity=complexity,
                lead="主 Agent 负责全部修改、验证与收尾",
                reasoning=f"{complexity}，{len(paths)} 份文件，{distinct} 类范围，匹配职责 " +
                          ("、".join(intent) or "无") + f"，上限 {limit} 人")


def plan_hint(task, workflow="code"):
    if task.get("team") or task["agent"] != "codex" or task["state"] != "active":
        return ""
    plan = propose(task["title"], claimed_files(task), workflow, 2)
    if plan["roles"]:
        return "建议只读复核 " + "、".join(plan["roles"]) + "，先预览 agent plan --task " + task["id"]
    return ""


def job_status(team):
    if team.get("accepted"):
        return "主验收已记录"
    jobs = team["jobs"]
    if any(j["state"] in ("fail", "blocked") for j in jobs):
        return "复核未通过或受阻"
    if team["expires"] <= timestamp():
        return "已超时，需重新安排"
    if all(j["state"] == "pass" for j in jobs):
        return "等待主验收" if team.get("verified") else "等待主 Agent 验证"
    return "等待助手交回"


def binding(root, task, team):
    project = project_for(root, task["project"])
    folder = directory(root, project)
    if (team["location"] != identity(str(folder)) or task.get("generation", 0) != team["generation"]
            or task.get("session") != team["owner"] or task.get("planned") != team["paths"]):
        raise ValueError("任务、目录或范围已变化，需重新安排复核。")
    return project, folder


def scope(root, task, team, *, explicit=None, marks=None):
    from workspace_governance import allowed_path
    project, folder = binding(root, task, team)
    if branch_changed(root, project, team.get("branch_mark"), marks):
        raise ValueError("复核分支或游离检出已变化或无法确认，需重新安排复核。")
    hashes = {}
    for rel in team["paths"]:
        file = allowed_path(project, folder, rel)
        if not file.is_file() or file.stat().st_nlink != 1:
            raise ValueError(f"复核依据缺失或不独立　{rel}")
        hashes[rel] = file_digest(file)
    # Test commands are also logged as possible Shell writes. Rehash every scoped file
    # before accepting a review. A later write attempt always invalidates the lead check.
    from workspace_sources import review_basis
    return identity((hashes, team.get("edits", 0), review_basis(project, explicit=explicit)))


def assess(root, task, team, *, explicit=None, marks=None):
    if not team["jobs"]:
        raise ValueError("没有可验收的复核结果。")
    snapshot = scope(root, task, team, explicit=explicit, marks=marks)
    for job in team["jobs"]:
        if job.get("snapshot") and job["snapshot"] != snapshot:
            raise ValueError("复核后文件或写入轮次变化，或登记依据、约定变化，需重新安排复核。")
    return snapshot


def brief(task, root=None, *, marks=None):
    team = task.get("team")
    if not team:
        return ""
    result = job_status(team)
    if root and task["state"] in OPEN and any(j.get("snapshot") for j in team["jobs"]):
        try:
            assess(root, task, team, marks=marks)
            if team.get("verified") and not verified_now(task, team):
                result = "主验证后有新操作，需重新核对"
        except (OSError, ValueError):
            result = "复核范围或依据变化，需重新核对"
    parts = []
    for job in team["jobs"]:
        text = job["role"] + " " + STATES[job["state"]]
        if job["state"] == "running" and job.get("progress"):
            text += "（" + job["progress"]["text"][:40] + "）"
        parts.append(text)
    return result + "　" + "、".join(parts)


def verified_now(task, team):
    return bool(team.get("verified")) and team["verified"].get("attempts") == task.get("attempts", 0)


def mark_verified(root, task, text):
    team = task.get("team")
    if team and not team.get("accepted") and all(j["state"] == "pass" for j in team["jobs"]):
        if set(team["paths"]) != {p for job in team["jobs"] for p in job["evidence"]}:
            raise ValueError("助手报告未覆盖计划中的全部文件，需补充复核并重新安排。")
        assess(root, task, team)
        team["verified"] = dict(text=clean(text), time=timestamp(precise=True), attempts=task.get("attempts", 0))


def require_accepted(root, task, *, explicit=None):
    team = task.get("team")
    if not team:
        return
    if not team.get("accepted") or not verified_now(task, team) or not all(
            j["state"] == "pass" for j in team["jobs"]):
        raise ValueError("协作尚未验收，请先核对 agent board --task " + task["id"])
    if assess(root, task, team, explicit=explicit) != team["accepted"]["snapshot"]:
        raise ValueError("主验收依据变化，请重新复核。")


def publication_guard(root, project, record_id, files, *, explicit=None):
    from workspace_work import check_write_task, require_current_check
    rows = load(root, TASKS)
    bound = check_write_task(root, project, record_id, rows)
    if bound:
        require_current_check(root, bound)
    teams = {k: t for k, t in rows.items() if t["project"] == project.name and t.get("team")
             and t["state"] in OPEN}
    if not teams:
        return
    folder = directory(root, project)
    outputs = {safe_child(project, name).resolve() for name in files}
    if folder != project:
        # A copied deliverable can have any name in work/. Its pathname cannot identify the task.
        if record_id not in teams:
            raise ValueError("外部项目有未关闭的复核，请用 --record 指定对应复核任务。")
        task = teams[record_id]
        require_accepted(root, task, explicit=explicit)
        reviewed = {file_digest(safe_child(folder, p)) for p in task["team"]["paths"]}
        if any(file_digest(path) not in reviewed for path in outputs):
            raise ValueError("工作稿与原目录的已复核文件内容不一致。")
        return
    for key, task in teams.items():
        involved = {safe_child(project, name).resolve() for name in task["team"]["paths"]}
        if record_id == key or outputs.intersection(involved):
            require_accepted(root, task, explicit=explicit)
        if record_id == key and not outputs.issubset(involved):
            raise ValueError("交付包含复核范围外的工作稿。")


def active_helpers(task):
    team = task.get("team")
    if not team or task["state"] not in OPEN or team.get("accepted") or team["expires"] <= timestamp():
        return []
    if team["generation"] != task.get("generation", 0):
        return []
    return [j for j in team["jobs"] if j["state"] in ("pending", "running")]


def check_actor(rows, project, token):
    if token and any(j.get("worker") == token for t in rows.values() if t["project"] == project
                     for team in [*t.get("team_history", []), t.get("team", {})] for j in team.get("jobs", [])):
        raise ValueError("已分配的只读助手不能写入项目或新增写入任务。")


def view(root, task, team):
    output = dict(task=task["id"], project=task["project"], round=team["id"], goal=team["goal"],
                  status=brief(task, root), paths=team["paths"], expires=team["expires"],
                  verification=team.get("verified"), acceptance=team.get("accepted", {}).get("text"),
                  jobs=[], history=len(task.get("team_history", [])))
    def reports(group):
        return [{k: v for k, v in j.items() if k not in ("worker", "snapshot")} for j in group["jobs"]]
    output["jobs"] = reports(team)
    output["previous"] = [dict(round=g["id"], paths=g["paths"], reason=g["replaced"], jobs=reports(g),
                               verification=g.get("verified"), acceptance=g.get("accepted", {}).get("text"))
                          for g in task.get("team_history", [])]
    return output


def display(data, as_json):
    if as_json:
        print(json.dumps(data, ensure_ascii=False))
        return
    if "roles" in data:
        print(data["lead"], data["reasoning"])
        print("建议", "、".join(data["roles"]) or "主 Agent 独立完成")
        for role in data["roles"]:
            print(role, GOALS[role], "优先核对", "、".join(data["focus"][role]) or "待声明路径")
        return
    print(data["task"], data["project"], data["goal"], data["status"], "截止", data["expires"])
    print("范围", "、".join(data["paths"]), "历史轮次", data["history"])
    for job in data["jobs"]:
        print(job["id"], job["role"], STATES[job["state"]], job["instruction"])
        if job.get("focus"):
            print("  优先核对", "、".join(job["focus"]))
        if job.get("progress"):
            print("  最近进展", job["progress"]["text"], job["progress"]["time"])
        if job.get("text"):
            print("  ", job["text"], "依据", "、".join(job["evidence"]), job["via"])
    if data["verification"]:
        print("主验证", data["verification"]["text"])
    if data["acceptance"]:
        print("主验收", data["acceptance"])


def plan_for(root, a, task=None):
    project = project_for(root, task["project"] if task else a.project)
    if task and a.project and project_for(root, a.project) != project:
        raise ValueError("项目与任务不符。")
    default = task.get("team", {}).get("goal", task["title"]) if task else None
    title = required(a.item if a.item is not None else default, "目标或 --task")
    if a.replace_paths and (not task or not task.get("team") or not a.path):
        raise ValueError("替换范围需给已有分工指定新的 --path。")
    existing = [] if a.replace_paths else claimed_files(task or {})
    paths = resolve_files(root, project, list(dict.fromkeys([*existing, *(a.path or ())])))
    cfg = metadata(project)
    limit = 0 if cfg.get("profile", {}).get("roles") == [] else a.limit
    return propose(title, paths, cfg["workflow"], limit)


def create(root, a, task, rows, project):
    from workspace_governance import ACCESS, roles, valid
    plan = plan_for(root, a, task)
    if not plan["roles"]:
        if task.get("team"):
            raise ValueError("不能用零名额取消已开始的复核。")
        return plan
    if task.get("team") and not (a.confirm and a.text and a.text.strip()):
        raise ValueError("重排前核实旧助手已停止，使用 --confirm 和 --text 保存原因。")
    if task.get("truncated") and not task.get("team"):
        from workspace_sync import path_hash
        legacy = set(task.get("extra_paths", ()))
        if ((not legacy and not task.get("extra_files"))
                or legacy - {path_hash(p) for p in plan["paths"]}):
            raise ValueError("部分已登记编辑未纳入复核，请补齐 --path。")
    if not plan["paths"] or not 1 <= a.minutes <= 1440:
        raise ValueError("需要 1 至 32 个明确的计划文件，时限为 1 至 1440 分钟。")
    grants = load(root, ACCESS)
    for key, row in grants.items():
        if row["task"] == task["id"] and row.get("parent"):
            try:
                valid(root, grants, key)
            except ValueError:
                continue
            raise ValueError("任务已有手工委派，先核实并结束旧委派。")
    policy = roles(root)
    if any(role not in policy for role in plan["roles"]):
        raise ValueError("缺少计划所需的只读角色。")
    check_overlap(rows, project.name, task["session"], plan["paths"], exclude=task["id"])
    if task.get("team"):
        task.setdefault("team_history", []).append(dict(**task["team"], replaced=clean(required(a.text))))
    task["planned"] = plan["paths"]
    jobs = [dict(id=new_id("job"), role=role, state="pending", focus=plan["focus"][role],
                 instruction="只读，不执行项目脚本、不写文件。仅复核本次范围。" + GOALS[role] +
                             " 交回结论、文件位置和未核实项。") for role in plan["roles"]]
    team = task["team"] = dict(id=new_id("round"), goal=plan["goal"], paths=plan["paths"],
        location=identity(str(directory(root, project))), owner=task["session"],
        branch_mark=current_branch(root, project),
        generation=task.get("generation", 0), jobs=jobs, created=timestamp(),
        expires=(datetime.now(BEIJING)+timedelta(minutes=a.minutes)).isoformat(timespec="seconds"))
    record(task, "team-plan", team["id"] + " " + "、".join(plan["roles"]))
    return view(root, task, team)


def handle(root, a, rows, task):
    project = project_for(root, task["project"])
    if a.project and project_for(root, a.project) != project:
        raise ValueError("项目与任务不符。")
    from workspace_common import project_state
    cfg = metadata(project)
    status, _, issue = project_state(cfg)
    if (task["agent"] != "codex" or not task.get("session") or task["state"] != "active"
            or blocked(rows, task) or "project_state" not in cfg or issue or status != "active"):
        raise ValueError("需要处于进行中、无阻塞、已绑定 Codex 会话的任务及明确进行中的项目。")
    if a.op not in ("progress", "report") or a.confirm:
        check_dialog_owner(task)
    if a.op == "plan":
        return create(root, a, task, rows, project)
    team = task.get("team")
    if not team or team.get("accepted") or team["expires"] <= timestamp():
        raise ValueError("分工不存在、已验收或已超时，请核对 agent board。")
    binding(root, task, team)
    if a.op == "accept":
        if not a.confirm or not all(j["state"] == "pass" for j in team["jobs"]) or not verified_now(task, team):
            raise ValueError("所有助手通过后，主 Agent 须独立运行验证并 records check，再 --confirm 验收。")
        team["accepted"] = dict(snapshot=assess(root, task, team), text=clean(required(a.text)), time=timestamp())
        record(task, "team-accept", team["accepted"]["text"])
    else:
        job = next((j for j in team["jobs"] if j["id"] == a.item), None)
        if not job:
            raise ValueError("该分工不属于当前任务和轮次。")
        session = identity(required(a.session, "--session 助手别名"))
        if a.op == "start":
            if job["state"] != "pending" or any(j.get("worker") == session for j in team["jobs"]):
                raise ValueError("助手或分工已经绑定。")
            if any(t.get("session") == session or session in t.get("previous_sessions", ())
                   or any(j.get("worker") == session for j in active_helpers(t)) for t in rows.values()):
                raise ValueError("需要独立、未占用的只读助手会话。")
            from workspace_governance import ACCESS, valid
            grants = load(root, ACCESS)
            for key, row in grants.items():
                if row["session"] == session:
                    try:
                        valid(root, grants, key)
                    except ValueError:
                        continue
                    raise ValueError("助手会话已有授权，需独立会话。")
            job.update(state="running", worker=session, snapshot=assess(root, task, team), started=timestamp())
            record(task, "team-start", job["id"] + " " + job["role"])
        else:
            if job["state"] != "running" or job["worker"] != session or (a.op == "report" and not a.result):
                raise ValueError("会话、分工或结果不匹配，不能重复交回。")
            sid = os.environ.get("CODEX_THREAD_ID")
            if not a.confirm and sid and identity(identity(sid)[:24]) != session:
                raise ValueError("由原助手交回，或由主会话核实真实报告后用 --confirm 转录。")
            if a.op == "progress":
                if a.result or a.path:
                    raise ValueError("进展仅用 --text 记录，最终结果与依据请用 report。")
                job["progress"] = dict(text=clean(required(a.text)), time=timestamp(precise=True),
                                       via="主会话转录" if a.confirm else "助手交回")
                record(task, "team-progress", job["id"] + " " + job["progress"]["text"])
                return view(root, task, team)
            if a.result == "pass":
                assess(root, task, team)
            paths = resolve_files(root, project, a.path or [])
            if (not paths and a.result == "pass") or not set(paths).issubset(team["paths"]):
                raise ValueError("助手通过时须列出依据，依据须在分工范围内。")
            job.update(state=a.result, text=clean(required(a.text)), evidence=paths, ended=timestamp(),
                       via="主会话转录" if a.confirm else "助手交回")
            record(task, "team-report", job["id"] + " " + STATES[a.result] + " " + job["text"])
    return view(root, task, team)


def run(root, a):
    if a.op == "plan" and not a.task:
        if a.apply:
            raise ValueError("保存分工需指定 --task。")
        return display(plan_for(root, a), a.json)
    key = verify_id(a.task)
    if a.op == "board" or (a.op == "plan" and not a.apply):
        task = load(root, TASKS).get(key)
        if not task or (a.project and project_for(root, a.project).name != task["project"]):
            raise ValueError("找不到指定任务。")
        if a.op == "plan":
            return display(plan_for(root, a, task), a.json)
        if not task.get("team"):
            raise ValueError("尚未保存分工。")
        return display(view(root, task, task["team"]), a.json)
    with edit(root, TASKS, wait=2) as rows:
        task = rows.get(key)
        if not task:
            raise ValueError("找不到指定任务。")
        output = handle(root, a, rows, task)
    display(output, a.json)
