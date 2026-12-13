"""Private task history and explicit publication of reusable knowledge."""
import sys

from workspace_common import metadata, safe_child, timestamp, workspace_lock
from workspace_runtime import (audit, data_file, edit, engine, file_digest, identity, load, new_id,
                               private_root, project_for, required, save, verify_id)

TASKS = "records/tasks.json"
TODOS = "todos/items.json"
INBOX = "knowledge-inbox/items.json"
OPEN = {"active", "waiting", "paused", "review"}
LABEL = dict(active="进行中", waiting="等待", paused="暂停", review="待补交接", done="已完成", archived="已归档")


def configure(p, key):
    if key == "today":
        return
    commands = {
        "records": "list start plan progress check pause wait resume finish archive show",
        "todo": "list add start pause wait resume finish archive show",
        "knowledge": "inbox suggest approve reject list find retire",
    }
    p.add_argument("op", choices=commands[key].split())
    p.add_argument("item", nargs="?", help="编号，新建时为标题，find 时为关键词")
    p.add_argument("--project", help="项目名，列表默认跨项目")
    p.add_argument("--text", help="进展、计划、经人工整理的通用方法或原因")
    if key == "knowledge":
        p.add_argument("--source", help="本项目中用于追溯的相对文件名")
        p.add_argument("--topic", default="通用")
        p.add_argument("--confirm", action="store_true", help="确认已检查隐私和适用范围")
    else:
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
    task = dict(id=new_id("task" if kind != "todo" else "todo"), project=project,
                title=required(title, "标题"), agent=agent, kind=kind, after=list(after),
                session=session, step=step or "", history=[], state="active")
    rows[task["id"]] = task
    record(task, "start", title, "waiting" if blocked(rows, task) else "active")
    return task


def record(task, event, text, state=None):
    if state in ("paused", "waiting", "done", "archived"):
        task["generation"] = task.get("generation", 0) + 1
    if state:
        task["state"] = state
    task["updated"] = timestamp(precise=True)
    task["history"].append(dict(time=task["updated"], event=event, text=text, state=task["state"]))


def blocked(rows, task):
    return [key for key in task["after"] if rows[key]["state"] not in ("done", "archived")]


def show(rows, task, detail=False):
    deps = blocked(rows, task)
    msg = (f"{task['id']}  {task['project']}  {LABEL[task['state']]}  {task['title']}  "
           f"({task['agent']} · {task['kind']} · {task['updated'][:16]})")
    if deps:
        msg += "\n  依赖 " + ", ".join(deps)
    if task["step"]:
        msg += "\n  下一步 " + task["step"]
    if detail:
        for entry in task["history"]:
            msg += f"\n  {entry['time'][:19]} {entry['event']}  {entry['text']}"
    elif len(task["history"]) > 1:
        msg += "\n  最近记录 " + task["history"][-1]["text"]
    return msg


def pending(root, name=None, limit=8):
    result = []
    for path in (TASKS, TODOS):
        rows = load(root, path)
        for task in rows.values():
            if task["state"] in OPEN and (not name or task["project"] == name):
                result.append((task["updated"], show(rows, task)))
    if result:
        for _, line in sorted(result, reverse=True)[:limit]:
            print(line)
        if len(result) > limit:
            print(f"另有 {len(result)-limit} 项，运行 records list 或 todo list。")
    return len(result)


def task_command(root, a):
    name = TASKS if a.action == "records" else TODOS
    project = project_for(root, a.project).name if a.project else None
    if a.op in ("list", "show"):
        rows = load(root, name)
        if a.op == "show":
            item = rows.get(verify_id(a.item))
            if not item or (project and item["project"] != project):
                raise ValueError("找不到指定记录。")
            print(show(rows, item, True))
            return
        selected = [t for t in rows.values() if (not project or t["project"] == project)
                    and (not a.agent or a.agent == t["agent"]) and (not a.kind or a.kind == t["kind"])
                    and (not a.date or any(e["time"].startswith(a.date) for e in t["history"]))
                    and (a.state == t["state"] if a.state else t["state"] != "archived")]
        for task in sorted(selected, key=lambda t: t["updated"], reverse=True):
            print(show(rows, task))
        print(f"共 {len(selected)} 项")
        return
    with edit(root, name) as rows:
        if not project:
            project = engine().project_at_cwd(root)
        if (a.op == "start" and name == TASKS) or a.op == "add":
            project = project or project_for(root, None).name
            session = identity(a.session) if a.session else None
            if session and any(t["project"] == project and t["session"] == session and t["state"] in OPEN
                               for t in rows.values()):
                raise ValueError("会话已有未关闭任务，请用 records list 核对。")
            task = add(rows, project, a.item, a.agent or "user", "todo" if name == TODOS else a.kind or "task",
                       a.after, session, a.next_step)
        else:
            task = rows.get(verify_id(a.item))
            if not task or (project and task["project"] != project):
                raise ValueError("找不到指定记录。")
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
            if a.op == "finish" and name == TASKS and not any(e["event"] in ("check", "checkpoint")
                                                                for e in task["history"]):
                raise ValueError("尚无验证记录，请先用 records check 编号 --text 记录实际结果。")
            state = {"wait": "waiting", "resume": "active", "start": "active", "finish": "done",
                     "archive": "archived", "pause": "paused"}.get(a.op)
            record(task, a.op, a.text or LABEL.get(state, a.op), state)
        result = show(rows, task)
    print(result)


def auto_event(root, project, agent, session, event, tool=""):
    """No prompts, commands, outputs, transcripts or credentials in the ledger."""
    token = identity(session)
    with edit(root, TASKS) as rows:
        task = next((r for r in rows.values() if r["project"] == project.name and r["session"] == token
                     and r["agent"] == agent and r["state"] in OPEN), None)
        if event == "PreToolUse":
            if not task:
                task = add(rows, project.name, "客户端工作，待核实进度", agent, "client", session=token)
            if task["state"] in ("paused", "waiting") or blocked(rows, task):
                raise ValueError("任务暂停或依赖未完成，先核对记录再继续。")
            if task["state"] == "review":
                record(task, "continue", "继续本次任务", "active")
        elif task and event == "Stop" and task["state"] == "active":
            record(task, "stop", "本轮结束，尚未确认完成。请核对工作稿和最新交接。", "review")


def match_record(root, project, key):
    row = load(root, TASKS).get(verify_id(key))
    return row and row["project"] == project.name and row["state"] == "active"


def notify_progress(root, project, action, args):
    """Never let a sidecar error turn a successful delivery into a failed retry."""
    try:
        if not private_root(root).is_dir():
            return
        with edit(root, TASKS) as rows:
            key = getattr(args, "record", None)
            active = [r for r in rows.values() if r["project"] == project.name and r["state"] == "active"
                      and (r["id"] == key if key else not r.get("session"))]
            if len(active) == 1:
                task = active[0]
                note = {"checkpoint": "交接已保存", "publish": "已发布 " + getattr(args, "version", ""),
                        "verify": "核验命令成功", "register": "已登记依据", "import": "材料已接收"}[action]
                if action == "checkpoint":
                    note += " · " + args.done + " · " + args.checked
                    task["step"] = getattr(args, "next", "") or getattr(args, "next_step", "") or ""
                if task["history"][-1]["text"] != note:
                    record(task, "check" if action == "verify" else action, note)
        if action == "checkpoint" and getattr(args, "decision_key", None) and getattr(args, "decision", None):
            candidate(root, project, args.decision, "HANDOFF.md", args.decision_key)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"主操作已保存，私人进展记录待核对：{exc}", file=sys.stderr)


def candidate(root, project, text, source, topic):
    path = safe_child(project, required(source, "--source"))
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("请提供存在的项目依据文件。")
    text = required(text, "候选方法")
    topic = required(topic, "主题")
    with edit(root, INBOX) as items:
        for key, value in items.items():
            if (value["project"], value["text"], value["source"], value["topic"]) == (project.name, text, source, topic):
                return key
        key = new_id("idea")
        items[key] = dict(project=project.name, text=text, source=source, hash=file_digest(path),
                          topic=topic, state="pending", time=timestamp())
    return key


def public_entries(root):
    from workspace_common import read_json
    directory = safe_child(root, "knowledge")
    for path in sorted(directory.glob("idea-*.json")):
        entry = read_json(safe_child(directory, path.name))
        if entry.get("state") == "approved":
            yield path.stem, entry


def knowledge(root, a):
    if a.op in ("list", "find"):
        term = required(a.item, "关键词").casefold() if a.op == "find" else ""
        for key, item in public_entries(root):
            if term in (item["topic"] + item["text"]).casefold():
                print(key, item["topic"], item["text"])
        return
    if a.op == "suggest":
        print(candidate(root, project_for(root, a.project), a.text or a.item, a.source, a.topic))
        return
    if a.op == "inbox":
        for key, item in load(root, INBOX).items():
            if item["state"] == "pending" and (not a.project or a.project == item["project"]):
                print(key, item["project"], item["topic"], item["text"], item["source"], item["hash"][:12])
        return
    key = verify_id(a.item)
    with edit(root, INBOX) as items:
        item = items.get(key)
        if not item or (a.project and a.project != item["project"]):
            raise ValueError("找不到知识候选。")
        if a.op == "reject" and item["state"] == "pending":
            item["state"] = "rejected"
        elif a.op in ("approve", "retire") and a.confirm:
            path = safe_child(root, f"knowledge/{key}.json")
            if a.op == "approve":
                if item["state"] != "pending" or path.exists():
                    raise ValueError("仅能批准未发布的候选。")
                src = safe_child(project_for(root, item["project"]), item["source"])
                if file_digest(src) != item["hash"] and not a.text:
                    raise ValueError("依据有变化，请重新核对并用 --text 指定确认后的通用方法。")
                text = required(a.text or item["text"])
                if any(e["text"] == text for _, e in public_entries(root)):
                    raise ValueError("公共知识已有同样的方法。")
                public = dict(text=text, topic=a.topic if a.topic != "通用" else item["topic"],
                              state="approved", time=timestamp())
            else:
                if item["state"] != "approved":
                    raise ValueError("仅能停用已确认条目。")
                public = dict(public_entries(root)).get(key)
                if not public:
                    raise ValueError("无法核对公共版本。")
                public["state"] = "retired"
            save(path, public)
            item["state"] = public["state"]
        else:
            raise ValueError("发布或停用需核对来源和隐私后加 --confirm。")
        audit(root, "knowledge." + a.op, item=key)
    print(key, item["state"])


def run(root, args):
    if args.action == "today":
        print("进行中及旧项目（未登记状态时请核对下一步中的暂停条件）")
        engine().list_projects(root, show_next=True, state_filter="active", find=None)
        print("私人任务与待办")
        if not pending(root, limit=100):
            print("没有未完成的记录。")
    elif args.action == "knowledge":
        knowledge(root, args)
    else:
        task_command(root, args)
