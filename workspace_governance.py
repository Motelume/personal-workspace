"""Task-scoped authorization records and before/after change verification."""
from datetime import datetime, timedelta
from pathlib import Path
import os
import subprocess

from workspace_common import (BEIJING, linked, read_json, safe_child, timestamp, validate_slug, workspace_lock)
from workspace_connect import directory
from workspace_runtime import (audit, data_file, file_digest, identity, load, new_id, project_for,
                               required, save, verify_id)
from workspace_work import TASKS, blocked

PERMISSIONS = {
    "reader": {"read"}, "recorder": {"read", "record"},
    "developer": {"read", "record", "write", "delivery-audit"},
    "maintainer": {"read", "record", "write", "delivery-audit", "environment"},
}
ACCESS = "audit/grants.json"
PLANS = "records/scope.json"


def configure(p, key):
    if key == "agent":
        from workspace_team import OPS, configure as configure_team
        configure_team(p)
        p.add_argument("op", choices=["list", "roles", "show", "register", "lease", "request", "approve",
                                      "revoke", "validate", "delegate", "audit", *OPS])
        p.add_argument("item", nargs="?", help="平台名或授权编号")
        p.add_argument("--session")
        p.add_argument("--role", default="lead")
        p.add_argument("--level", choices=PERMISSIONS)
        p.add_argument("--permission", choices=sorted(PERMISSIONS["maintainer"]))
        p.add_argument("--minutes", type=int, default=60)
        p.add_argument("--confirm", action="store_true")
        p.add_argument("--target", help="相对项目目录的操作路径")
        p.add_argument("--parent", help="主任务的有效授权编号")
    else:
        p.add_argument("op", choices=("preflight", "plan", "verify"))
        p.add_argument("--project")
    p.add_argument("--task")
    p.add_argument("--path", action="append", help="拟修改的项目相对路径，可重复")


def registry(root):
    table = read_json(safe_child(root, "agents/registry.json"))
    table.update(load(root, "records/platforms.json"))
    for name, level in table.items():
        validate_slug(name)
        if level not in PERMISSIONS:
            raise ValueError("未知权限等级：" + str(level))
    return table


def roles(root):
    return read_json(safe_child(root, "governance/roles.json"))


def task_info(root, key):
    rows = load(root, TASKS)
    task = rows.get(verify_id(key))
    if not task or task["state"] != "active" or blocked(rows, task):
        raise ValueError("需要未被阻塞且进行中的任务，结束或暂停后授权失效。")
    project = project_for(root, task["project"])
    folder = directory(root, project)
    return task, project, folder


def allowed_path(project, folder, text, write=True):
    target = safe_child(folder, text)
    protected = {".git", ".codex", ".claude", ".env", ".local", "agents.md", "claude.md"}
    if write:
        here = target if target.is_dir() else target.parent
        while here != folder:
            if os.path.lexists(here / ".git"):
                raise ValueError(f"目标属于另一个嵌套仓库，请单独核对项目：{text}")
            here = here.parent
    if write and (any(part.casefold() in protected for part in target.relative_to(folder).parts) or
                  (folder == project and not target.is_relative_to(project / "work")) or
                  (target.is_file() and target.stat().st_nlink != 1)):
        raise ValueError(f"不能用项目写权限修改此处：{text}")
    return target


def valid(root, table, key):
    row = table.get(verify_id(key))
    if not row or row["status"] != "active" or row["expires"] <= timestamp():
        raise ValueError("授权未生效、已过期或已撤销。")
    if row["permission"] not in PERMISSIONS.get(registry(root).get(row["client"]), set()):
        raise ValueError("平台权限已变化。")
    task, project, folder = task_info(root, row["task"])
    if row.get("generation", 0) != task.get("generation", 0):
        raise ValueError("原授权已随任务暂停而失效。")
    if row["folder"] != str(folder) or row["project"] != project.name:
        raise ValueError("项目位置已变化，需重新签发授权。")
    if row.get("parent"):
        valid(root, table, row["parent"])
    return row, project, folder


def issue(root, a, table, platforms, policy):
    task, project, folder = task_info(root, a.task)
    if a.item not in platforms or a.role not in policy:
        raise ValueError("请先核对 agent list 与 agent roles。")
    session = identity(required(a.session, "--session"))
    if a.op != "delegate":
        if (task.get("session") and task["session"] != session) or task["agent"] not in ("user", a.item):
            raise ValueError("只有本任务的原会话与平台可申请主授权。")
        if any(row["task"] == task["id"] and (row["session"] != session or row["client"] != a.item)
               and not row["parent"] for row in table.values()):
            raise ValueError("该任务已有其他主身份，拒绝越权。")
    permission = a.permission or "read"
    if permission not in PERMISSIONS[platforms[a.item]]:
        raise ValueError("超过该平台的权限上限。")
    if not 1 <= a.minutes <= 1440:
        raise ValueError("授权时间应为 1 到 1440 分钟。")
    if permission == "write" and not a.path:
        raise ValueError("项目写入必须用 --path 标出允许的范围。")
    paths = [str(allowed_path(project, folder, p, permission == "write").relative_to(folder)) for p in a.path or ()]
    parent = None
    if a.op == "delegate":
        from workspace_work import check_dialog_owner
        from workspace_team import active_helpers
        check_dialog_owner(task)
        if task.get("team") or any(j.get("worker") == session for t in load(root, TASKS).values()
                                   for j in active_helpers(t)):
            raise ValueError("已有复核分工，不可混用手工委派。")
        owner, _, _ = valid(root, table, a.parent)
        if (owner["task"] != a.task or owner["role"] != "lead" or permission != "read" or a.role == "lead"
                or owner["session"] == session):
            raise ValueError("委派必须属于同一主任务，使用独立会话和只读角色。")
        if owner["paths"]:
            if paths and any(not any((folder/p).is_relative_to(folder/s) for s in owner["paths"]) for p in paths):
                raise ValueError("子任务不能扩大主任务范围。")
            paths = paths or owner["paths"]
        parent = a.parent
        count = 0
        for key, entry in table.items():
            if entry["task"] == a.task and entry.get("parent"):
                try:
                    valid(root, table, key)
                except ValueError:
                    continue
                if entry["session"] == session:
                    raise ValueError("同一只读助手不能重复占用名额。")
                count += 1
        if count >= 2:
            raise ValueError("同一任务最多两名只读助手。")
    elif a.role != "lead" or a.parent:
        raise ValueError("请用 delegate 为只读角色登记委派。")
    if permission == "environment" and a.op != "request":
        raise ValueError("环境变更需独立申请并明确授权。")
    if a.item == "hermes" and permission != "read" and a.op != "request":
        raise ValueError("Hermes 写入需先申请。")
    key = new_id("grant")
    expiry = (datetime.now(BEIJING) + timedelta(minutes=a.minutes)).isoformat(timespec="seconds")
    table[key] = dict(task=task["id"], project=project.name, folder=str(folder), client=a.item,
                      role=a.role, session=session, permission=permission, paths=paths, generation=task.get("generation", 0),
                      expires=min(expiry, owner["expires"]) if parent else expiry, parent=parent,
                      status="requested" if a.op == "request" else "active")
    return key


def agents(root, a):
    platforms, policy = registry(root), roles(root)
    if a.op == "roles":
        for role, label in policy.items():
            print(role, label)
        return
    if a.op in ("show", "list"):
        if a.op == "show" and a.item not in platforms:
            raise ValueError("未登记的平台。")
        for name, level in platforms.items():
            if not a.item or a.item == name:
                print(name, level, ", ".join(sorted(PERMISSIONS[level])))
        print("工作区内核验；外部终端不受此权限表控制。")
        return
    if a.op == "register":
        if not a.confirm or not a.level or a.item in platforms:
            raise ValueError("登记新平台需指定 --level 并 --confirm，不覆盖已有身份。")
        entries = load(root, "records/platforms.json")
        entries[validate_slug(a.item)] = a.level
        save(data_file(root, "records/platforms.json", True), entries)
        audit(root, "platform.register", client=a.item, level=a.level)
        print(a.item, a.level)
        return
    table = load(root, ACCESS)
    if a.op == "audit":
        for key, row in table.items():
            if not a.task or row["task"] == a.task:
                status = row["status"]
                if status == "active":
                    try:
                        valid(root, table, key)
                    except ValueError:
                        status = "失效"
                print(key, row["task"], row["client"], row["role"], row["permission"], status, row["expires"])
        return
    if a.op in ("lease", "request", "delegate"):
        key = issue(root, a, table, platforms, policy)
    else:
        key = verify_id(a.item)
        if key not in table:
            raise ValueError("授权不存在。")
        row = table[key]
        if a.op == "revoke":
            row["status"] = "revoked"
        elif a.op == "approve":
            if row["status"] != "requested" or not a.confirm:
                raise ValueError("只能确认待审批项，请核对后使用 --confirm。")
            row["status"] = "active"
            valid(root, table, key)
        else:
            row, project, folder = valid(root, table, key)
            if identity(required(a.session, "--session")) != row["session"] or a.task != row["task"]:
                raise ValueError("会话或任务不匹配。")
            if a.permission != row["permission"]:
                raise ValueError("授权不包含此操作。")
            if row["paths"] or a.target:
                target = allowed_path(project, folder, required(a.target, "--target"), a.permission == "write")
                if row["paths"] and not any(target.is_relative_to(folder/p) for p in row["paths"]):
                    raise ValueError("超出授权路径。")
    if a.op != "validate":
        save(data_file(root, ACCESS, True), table)
    row = table[key]
    audit(root, "agent." + a.op, grant=key, task=row["task"])
    print(key, row["status"], row["permission"], row["expires"], row["paths"])
    if a.op == "delegate":
        print("委派说明（由宿主启动）", policy[row["role"]], "仅只读，交回证据与未决项。")


def snapshot(folder):
    result = {}
    def error(exc):
        raise exc
    for base, dirs, files in os.walk(folder, onerror=error):
        if any(linked(Path(base)/d) for d in dirs):
            raise ValueError("变更范围含目录链接，无法安全完成核对。")
        dirs[:] = [d for d in dirs if d not in (".git", "__pycache__")]
        for name in files:
            path = Path(base) / name
            relative = path.relative_to(folder).as_posix()
            if linked(path):
                raise ValueError("变更范围含文件链接 " + relative)
            elif path.is_file() and path.stat().st_nlink == 1:
                result[relative] = file_digest(path)
            else:
                raise ValueError("无法核对特殊文件 " + relative)
    return result


def preflight(folder):
    if not (folder / ".git").exists():
        print("非独立 Git 仓库，按文件指纹核对。")
        return
    from workspace_resume import git_environment
    def git(*args):
        result = subprocess.run(["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=" + os.devnull,
                                 "--no-optional-locks", "-C", folder, *args],
                                capture_output=True, timeout=25, env=git_environment(folder))
        if result.returncode:
            raise ValueError("Git 预检未通过，请检查仓库。")
        return result.stdout.decode("utf8", "replace").strip()
    status = git("status", "--short", "--branch")
    print(status or "干净工作树")
    if git("ls-files", "-u") or any(Path(git("rev-parse", "--path-format=absolute", "--git-path", f)).exists()
                                   for f in ("MERGE_HEAD", "rebase-merge", "rebase-apply", "CHERRY_PICK_HEAD")):
        raise ValueError("存在未解决冲突或未完成的合并，停止变更。")


def changes(root, a):
    if a.op == "preflight" and not a.task:
        preflight(directory(root, project_for(root, a.project)) if a.project else root)
        return
    task, project, folder = task_info(root, a.task)
    if a.project and project_for(root, a.project) != project:
        raise ValueError("项目与任务不符。")
    preflight(folder)
    if a.op == "preflight":
        return
    plans = load(root, PLANS)
    key = task["id"]
    if a.op == "plan":
        if not a.path or key in plans:
            raise ValueError("请声明 --path，每个任务只能建立一份变更基线。")
        paths = [str(allowed_path(project, folder, p).relative_to(folder)) for p in a.path]
        plans[key] = dict(folder=str(folder), scope=paths, hashes=snapshot(folder))
        save(data_file(root, PLANS, True), plans)
        print("已保存范围", paths)
        return
    row = plans.get(key)
    if not row or row["folder"] != str(folder):
        raise ValueError("缺少与当前位置匹配的变更计划。")
    now, before = snapshot(folder), row["hashes"]
    bad = []
    for path in sorted(set(now) | set(before)):
        if now.get(path) != before.get(path):
            if not any((folder/path).is_relative_to(folder/p) for p in row["scope"]):
                bad.append(path)
            print("范围外" if path in bad else "已改变", path)
    audit(root, "changes.verify", task=key, outside=bad)
    if bad:
        raise ValueError("检测到范围外变更，请核对来源，不要覆盖或回退。")
    print("范围核对通过。")


def check_edit(root, project, folder, client, session, targets):
    """Enforce existing scope commitments for structured edits, never general shell commands."""
    token = identity(session)
    grants = load(root, ACCESS)
    rows = load(root, TASKS)
    from workspace_team import check_actor
    check_actor(rows, project.name, token)
    if any(g["session"] == token and g["parent"] and g["project"] == project.name for g in grants.values()):
        raise ValueError("只读助手不能修改项目。")
    task = next((t for t in rows.values() if t["session"] == token and t["agent"] == client
                 and t["project"] == project.name and t["state"] not in ("done", "archived")), None)
    plans = load(root, PLANS).get(task["id"]) if task else None
    relevant = [(k, g) for k, g in grants.items() if task and g["task"] == task["id"]
                and g["session"] == token and g["client"] == client and not g["parent"]]
    for path in targets:
        if task and task.get("team") and not any(path == folder/p for p in task["team"]["paths"]):
            raise ValueError("编辑超出协作计划，请先核对并重新安排。")
        if not path.is_relative_to(folder):
            raise ValueError("编辑超出项目。")
        allowed_path(project, folder, str(path.relative_to(folder)))
        if plans and (plans["folder"] != str(folder) or
                      not any(path.is_relative_to(folder/s) for s in plans["scope"])):
            raise ValueError("编辑超出任务计划。")
        if relevant:
            for key, row in relevant:
                if row["permission"] == "write" and any(path.is_relative_to(folder/s) for s in row["paths"]):
                    try:
                        valid(root, grants, key)
                    except ValueError:
                        continue
                    break
            else:
                raise ValueError("暂无此路径的有效写入授权。")


def run(root, a):
    from workspace_team import OPS, run as team_run
    if a.action == "agent" and a.op in OPS:
        return team_run(root, a)
    with workspace_lock(root):
        if a.action == "changes":
            return changes(root, a)
        return agents(root, a)
