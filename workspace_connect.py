"""Opt-in integrations. The only supported roots are existing project bindings."""
import base64
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from workspace_common import (atomic_text, decode_json, linked, safe_child, timestamp,
                              protected_component, validate_slug, workspace_lock)
from workspace_locations import location_issue, read_locations
from workspace_runtime import (audit, data_file, dump, identity, load, project_for, required, save)
from workspace_work import auto_event

CLIENTS = {"codex": ("AGENTS.md", ".codex/hooks.json"),
           "claude": ("CLAUDE.md", ".claude/settings.local.json")}
EVENTS = ("SessionStart", "PreToolUse", "Stop")


def configure(p, key):
    if key == "hook":
        p.add_argument("client", choices=CLIENTS)
        p.add_argument("project")
        return
    if key == "migration":
        p.add_argument("op", choices=("check", "baseline", "history"))
    p.add_argument("project", help="已登记项目的 ID 或标题")
    if key == "connect":
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--apply", action="store_true", help="按预览写入项目配置")
        mode.add_argument("--remove", action="store_true", help="只撤销本工作区安装的配置")
        mode.add_argument("--check", action="store_true")
        p.add_argument("--client", action="append", choices=CLIENTS)
        p.add_argument("--skip-sessions", action="store_true")
    else:
        p.add_argument("--save", action="store_true", help="保存此次对照结果，不覆盖基线")
    p.add_argument("--claude-index", type=Path, help="指定 Claude projects 索引根目录")
    p.add_argument("--opencode-db", type=Path, help="指定 OpenCode SQLite 索引文件")


def guard_rebind(root, name):
    if load(root, f"backups/connections/{validate_slug(name)}.json"):
        raise ValueError(f"请先在原位置运行 connect {name} --remove 撤销接入。")


def directory(root, project):
    folder = read_locations(root).get(project.name, project)
    issue = location_issue(folder)
    if issue:
        raise ValueError(str(issue))
    if any(protected_component(part)
           for part in folder.parts) or folder == Path.home() or folder == folder.parent:
        raise ValueError("请使用独立项目目录。")
    return folder


def session_snapshot(folder, args):
    home = Path.home()
    index = args.claude_index or home / ".claude/projects"
    db = args.opencode_db or home / ".local/share/opencode/opencode.db"
    result = {}
    # Only the project's directory entries, never open a Claude transcript.
    try:
        prefix = re.sub(r"[^a-zA-Z0-9]", "-", str(folder))
        path = safe_child(index, prefix)
        if not path.is_dir() or linked(index):
            raise ValueError("缺少匹配目录")
        ids = {identity(f.stem) for f in path.glob("*.jsonl") if f.is_file() and not linked(f)}
        result["claude"] = dict(ids=sorted(ids), status="文件名对照，目录映射可能重名")
    except (OSError, ValueError) as exc:
        result["claude"] = {"status": "未核验 · " + str(exc)}
    try:
        if not db.is_file() or linked(db) or db.stat().st_nlink != 1:
            raise ValueError("无独立会话索引")
        conn = sqlite3.connect(db.absolute().as_uri() + "?mode=ro", uri=True, timeout=0.1)
        try:
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA trusted_schema = OFF")
            rows = conn.execute("SELECT id FROM session WHERE directory IN (?, ?)",
                                (str(folder), folder.as_posix()))
            result["opencode"] = dict(ids=sorted(identity(row[0]) for row in rows), status="按目录核对")
        finally:
            conn.close()
    except (sqlite3.Error, ValueError, OSError) as exc:
        result["opencode"] = {"status": "未核验 · " + str(exc)}
    result["codex"] = {"status": "未核验 · 不扫描会话正文"}
    return dict(time=timestamp(), directory=str(folder), clients=result)


def migration(root, project, folder, args, op):
    name = f"sessions/{project.name}.json"
    history = load(root, name, [])
    if op == "history":
        for row in history:
            print(row["time"], row["directory"], {k: len(v.get("ids", [])) if "ids" in v else "未核验"
                                                    for k, v in row["clients"].items()})
        return
    now = session_snapshot(folder, args)
    if op == "baseline" and history:
        raise ValueError("已有接入基线，请用 migration check 项目名 --save 保留新记录。")
    print("会话索引", folder, "对照各平台最近有效索引" if history else "尚无旧基线")
    lost = False
    for client, info in now["clients"].items():
        old = next((h["clients"][client] for h in reversed(history) if "ids" in h["clients"].get(client, {})), {})
        if "ids" in old and "ids" not in info:
            lost = True
        msg = info["status"]
        if "ids" in info:
            msg += f" · {len(info['ids'])} 项"
            if "ids" in old:
                missing = set(old["ids"]) - set(info["ids"])
                msg += f" · 缺失 {len(missing)} · 新增 {len(set(info['ids'])-set(old['ids']))}"
                lost |= bool(missing)
        print(client, msg)
    if op == "baseline" or getattr(args, "save", False):
        save(data_file(root, name, True), [*history, now])
    return 2 if lost else 0


def command(root, project, client):
    # Commands run through a client shell. Reject characters interpreted inside
    # quotes by either cmd, PowerShell, or Git Bash.
    path = root.as_posix()
    if re.search(r'["$%!\x00-\x1f' + chr(96) + ']', path):
        raise ValueError("启动器路径包含 shell 特殊字符，请换用普通工作区路径。")
    exe = "py -3" if os.name == "nt" else "python3"
    return f'{exe} -X utf8 -B "{path}/ws.py" --root "{path}" hook {client} {project.name}'


def instructions(root, project, client):
    call = command(root, project, client).rsplit(" hook ", 1)[0]
    return (f"\n<!-- personal-workspace {identity(root)[:16]} begin -->\n"
            f"本目录关联项目 {project.name}。使用当前终端，以下命令在项目目录运行。\n"
            f"接续时先运行 `{call} resume {project.name} --here`，核对最新交接、有效决定和可信成果。\n"
            f"工作区命令前缀为 `{call}`。修改前检查 records list --project {project.name}，"
            "缺少本次记录时用 records start 标题 --project " + project.name + "。"
            "仅使用当前项目和已授权路径。按任务调用 skill select 关键词，遵循技能的显式授权要求。"
            "复杂任务最多同时安排两名只读助手。用 records check 编号 --text 结果 保存验证。"
            f"收尾用 checkpoint --project {project.name} --done 进展 --checked 验证 --next 下一步，"
            "再用 records finish 编号 或 records pause 编号。可复用方法只交 knowledge suggest 待审核。\n"
            "<!-- personal-workspace end -->\n")


def install_content(root, project, client, name, raw):
    if name.endswith(".md"):
        text = raw.decode("utf8")
        if "<!-- personal-workspace " in text:
            raise ValueError("已有工作区接入标记，请核对原接入记录。")
        return text + instructions(root, project, client)
    obj = decode_json(raw) if raw else {}
    if not isinstance(obj, dict) or not isinstance(obj.setdefault("hooks", {}), dict):
        raise ValueError(f"{name} 的 hooks 格式异常。")
    hooks = obj["hooks"]
    cmd = command(root, project, client)
    for event in EVENTS:
        items = hooks.setdefault(event, [])
        if not isinstance(items, list) or any("ws.py" in str(item) and " hook " in str(item) for item in items):
            raise ValueError(f"{name} 已存在工作区动作或不是列表。")
        group = {"hooks": [{"type": "command", "command": cmd, "timeout": 10}]}
        if event == "PreToolUse":
            group["matcher"] = "^(Bash|Edit|Write|MultiEdit|NotebookEdit|apply_patch|shell_command|PowerShell)$"
        items.append(group)
    return dump(obj)


def contents(path):
    if not path.exists():
        return None
    if not path.is_file() or path.stat().st_nlink != 1 or path.stat().st_size > 4_000_000:
        raise ValueError(f"需独立的小型配置文件：{path}")
    return path.read_bytes()


def replace_exact(path, before, after):
    if contents(path) != before or linked(path):
        raise ValueError(f"文件已变化，已停止：{path}")
    if after is None:
        path.unlink()
    elif before is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(after)
    else:
        atomic_text(path, after.decode("utf8"), expected_bytes=before)


def managed_files(root, project, folder, clients):
    return {name: (client, safe_child(folder, name)) for client in clients for name in CLIENTS[client]}


def connect(root, project, folder, a):
    ledger = f"backups/connections/{project.name}.json"
    existing = load(root, ledger)
    clients = list(dict.fromkeys(a.client or existing.get("clients") or CLIENTS))
    files = managed_files(root, project, folder, clients)
    if existing and (existing["directory"] != str(folder) or set(existing["clients"]) != set(clients)):
        raise ValueError("目录或客户端与原接入不一致。请先在原位置撤销旧接入。")
    if (a.remove or a.check) and not existing:
        raise ValueError("尚未接入。")
    changes = []
    receipt = dict(directory=str(folder), clients=clients, files={}, status="installing")
    for name, (client, path) in files.items():
        raw = contents(path)
        if existing:
            rec = existing["files"][name]
            backup = base64.b64decode(rec["old"]) if rec["old"] is not None else None
            if raw == backup and existing["status"] != "installed" and a.remove:
                continue
            if raw is None or identity(raw) != rec["hash"]:
                raise ValueError(f"{path} 有后续修改。已保留，请先核对并手动合并。")
            if a.remove:
                changes.append((path, raw, backup))
        else:
            new = install_content(root, project, client, name, raw or b"").encode()
            changes.append((path, raw, new))
            receipt["files"][name] = dict(old=base64.b64encode(raw).decode() if raw is not None else None,
                                          hash=identity(new))
        print(client, path, "已核对" if existing else "追加" if raw is not None else "新建")
    if existing and not a.remove:
        if existing["status"] != "installed":
            raise ValueError("上次接入中断，用 --remove 恢复。")
        print("配置完整，客户端信任与实际事件需另行验证。")
        return
    if not a.apply and not a.remove:
        for client in clients:
            print(command(root, project, client))
        print("仅预览。确认后加 --apply，启用 SessionStart、PreToolUse 和 Stop。"
              "原配置备份在私人目录，可加 --skip-sessions 跳过会话索引核对。")
        return
    journal = data_file(root, ledger, True)
    save(journal, {**existing, "status": "removing"} if existing else receipt)
    applied = []
    try:
        for path, before, after in changes:
            replace_exact(path, before, after)
            applied.append((path, before, after))
        if a.remove:
            journal.unlink()
        else:
            save(journal, {**receipt, "status": "installed"})
    except (OSError, ValueError):
        for path, before, after in reversed(applied):
            replace_exact(path, after, before)
        if existing:
            save(journal, existing)
        else:
            journal.unlink(missing_ok=True)
        raise
    audit(root, "disconnect" if a.remove else "connect", project=project.name, clients=clients)
    if a.remove:
        print("已撤销项目配置，保留私人历史。")
        return
    print("项目配置已写入。需在客户端信任项目并核对 /hooks，未获信任时使用项目指令。")
    if not a.skip_sessions:
        op = "check" if load(root, f"sessions/{project.name}.json") else "baseline"
        return migration(root, project, folder, a, op)


def is_write(payload):
    tool = payload.get("tool_name")
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "apply_patch"):
        return True
    command = str(payload.get("tool_input", {}).get("command", "")).strip()
    if not command:
        return False
    # Reads and the workspace's own commands should not create phantom tasks.
    if not re.search(r"[;&|><\r\n]|\$\(", command):
        if re.match(r'(?i)^(ls|pwd|rg|cat|dir|type|get-content|get-childitem|select-string|git\s+(status|log|diff|show))(\s|$)', command):
            return False
        if re.search(r'(?i)(?:ws\.cmd|ws\.py)["' + "'" + r']?\s', command):
            return False
    return True


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": str(reason)}}))


def targets(payload):
    data = payload.get("tool_input", {})
    if not isinstance(data, dict):
        raise ValueError("编辑参数格式异常。")
    if payload.get("tool_name") == "apply_patch":
        paths = re.findall(r"(?m)^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+)$",
                           data.get("command") or data.get("patch") or "")
        if not paths:
            raise ValueError("无法确认批量补丁的目标。")
        return [p.strip() for p in paths]
    if payload.get("tool_name") in ("Edit", "MultiEdit", "NotebookEdit", "Write"):
        return [required(data.get("file_path") or data.get("notebook_path"), "编辑目标")]
    return []


def hook(root, project, folder, a):
    raw = sys.stdin.buffer.read(2_000_001)
    if len(raw) > 2_000_000:
        return deny("事件过大，需拆分修改。")
    payload = decode_json(raw)
    if not isinstance(payload, dict):
        raise ValueError("无效事件。")
    event = payload.get("hook_event_name")
    cwd = Path(required(payload.get("cwd"), "cwd"))
    connection = load(root, f"backups/connections/{project.name}.json")
    if (not cwd.is_absolute() or not cwd.resolve().is_relative_to(folder) or
            connection.get("directory") != str(folder) or connection.get("status") != "installed"
            or a.client not in connection.get("clients", []) or event not in EVENTS):
        return deny("事件目录、项目或接入信息不匹配。")
    session = identity(required(payload.get("session_id"), "session_id"))[:24]
    if event == "SessionStart":
        cmd = command(root, project, a.client).rsplit(" hook ", 1)[0]
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event,
            "additionalContext": f"请先在项目目录执行 {cmd} resume {project.name} --here。仅处理该项目。"
            f"需要修改时，用 records start 标题 --project {project.name} --agent {a.client} --session {session} "
            "登记本次任务，已有本会话任务则复用。交接、发布和核验命令附加 --record 本次任务编号。"}}))
        return
    try:
        if event == "PreToolUse":
            paths = targets(payload)
            if not is_write(payload):
                print("{}")
                return
            if payload.get("agent_id"):
                return deny("子 Agent 仅允许只读检查。")
            from workspace_governance import check_edit
            check_edit(root, project, folder, a.client, session, [(cwd / target).absolute() for target in paths])
        auto_event(root, project, a.client, session, event)
    except (ValueError, OSError, TypeError) as exc:
        if event == "PreToolUse":
            return deny(exc)
        raise
    print("{}")


def run(root, args):
    project = project_for(root, args.project)
    if args.action == "hook":
        return hook(root, project, directory(root, project), args)
    with workspace_lock(root):
        folder = directory(root, project)
        if args.action == "migration":
            return migration(root, project, folder, args, args.op)
        return connect(root, project, folder, args)
