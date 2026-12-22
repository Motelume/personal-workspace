"""Local readiness, reports and optional service integrations."""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

from workspace_bootstrap import DISTRIBUTION
from workspace_common import read_json, safe_child, timestamp, workspace_lock
from workspace_governance import registry, roles
from workspace_locations import check_entries, read_locations
from workspace_runtime import (audit, data_file, dump, engine, file_digest, identity, load, new_id,
                               private_root, required, save, verify_id)
from workspace_work import TASKS, TODOS, INBOX, OPEN, pending
from workspace_skills import INDEX


def configure(p, key):
    if key in ("summary", "health", "setup"):
        if key == "health":
            p.add_argument("--clients", action="store_true", help="安装位置和已接入客户端配置检查")
        return
    if key == "report":
        p.add_argument("op", choices=("status", "refresh", "show"))
        return
    if key == "integration":
        p.add_argument("op", choices="list mcp check notify cancel timer gateway-start gateway-stop gateway-status tasks-clean".split())
        p.add_argument("item", nargs="?", help="服务名、提醒文字或计时编号")
        p.add_argument("--seconds", type=int, default=0)
        p.add_argument("--apply", action="store_true")
        p.add_argument("--quiet", action="store_true", help="仅写入本机通知记录")
        p.add_argument("--exe", type=Path, help="明确指定网关可执行文件")
        p.add_argument("--arg", action="append", default=[])
        return
    from workspace_archive import configure as archive_args
    archive_args(p, key)


def overview(root):
    tasks, todos = load(root, TASKS), load(root, TODOS)
    return {"工作区": str(root), "私人数据": str(private_root(root)), "项目": engine().project_ids(root),
            "原目录关联": list(read_locations(root)),
            "未完成任务": sum(t["state"] in OPEN for t in tasks.values()),
            "待办": sum(t["state"] in OPEN for t in todos.values()),
            "经验待审核": sum(t["state"] == "pending" for t in load(root, INBOX).values()),
            "个人技能": sorted(load(root, INDEX).get("skills", {})), "平台登记": len(registry(root)),
            "角色": list(roles(root))}


def health(root, clients=False):
    from workspace_connect import directory, linked_checkout, managed_files
    from workspace_skills import inventory
    from workspace_push import coverage_issues
    issues = check_entries(root)
    issues.extend(coverage_issues(root))
    for name in DISTRIBUTION:
        path = safe_child(root, name)
        if not path.is_file() or path.stat().st_nlink > 1:
            issues.append("缺少独立分发文件 " + name)
    from workspace_runtime import RecordIssue, check_store
    damaged = False
    parents = set()
    for name in (TASKS, TODOS, INBOX, "audit/grants.json", INDEX):
        try:
            parents.add(data_file(root, name).parent)
            check_store(name, load(root, name), deep=True)
        except RecordIssue as exc:
            damaged = True
            issues.append(str(exc))
        except (OSError, ValueError, TypeError, KeyError):
            damaged = True
            issues.append(f"{name} 私人记录无法完整核对，保留原件，从已核验的备份副本检查。")
    for folder in parents:
        if any(folder.glob(".writing-*")):
            issues.append(f"{folder.name} 存在写入暂存文件，请确认写入是否仍在进行。")
    try:
        slots = data_file(root, "cache/task-writes")
        if any(f.lstat().st_size for f in slots.glob("*.tmp")):
            issues.append("cache/task-writes 存在未完成写入。下一次同会话写入准备时隔离保留，勿直接覆盖任务账。")
        saved = sum(1 for _ in data_file(root, "recovery").glob("interrupted-*.tmp"))
        if saved:
            print(f"recovery 中保留了 {saved} 份中断写入副本，未自动应用。")
    except (ValueError, OSError):
        issues.append("无法检查 cache/task-writes 或 recovery，请确认目录独立。")
    if not damaged:
        try:
            for key, val in overview(root).items():
                print(key, val)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            issues.append("工作区概览读取失败，请检查项目和角色配置。")
    for project in engine().project_ids(root):
        cursor = f"cache/dialogs-{project}.json"
        try:
            readers = load(root, cursor)
            if not isinstance(readers, dict) or any(not isinstance(seen, dict) or
                    not all(isinstance(s, str) for s in seen.values()) for seen in readers.values()):
                raise ValueError()
        except (OSError, ValueError):
            issues.append(f"{cursor} 同步游标不可用，先查 sync {project}，任务原件独立保留。")
        receipt = f"backups/connections/{project}.json"
        try:
            if not data_file(root, receipt).exists():
                continue
            state = load(root, receipt)
            if (not isinstance(state, dict) or not isinstance(state.get("clients"), list)
                    or not isinstance(state.get("files"), dict)):
                raise ValueError()
            folder = directory(root, engine().existing_project(root, project))
            if state.get("status") != "installed" or str(folder) != state.get("directory"):
                issues.append("项目接入中断或已移动 " + project)
            codex_root = state.get("codex_root")
            if "codex" in state["clients"] and not codex_root and linked_checkout(folder):
                issues.append(f"{project} Codex 需要使用 Git 主检出目录的钩子。")
            for path, (_, file) in managed_files(folder, state["clients"], codex_root, state.get("codex_entry")).items():
                if not file.is_file() or file_digest(file) != state["files"][path]["hash"]:
                    issues.append(f"{project} 接入配置变化 {path}")
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            issues.append(f"{receipt} 无法核对接入配置，请检查登记位置和接入凭据。")
    if clients:
        for name in ("codex", "claude", "opencode", "hermes", "dsh"):
            print(name, shutil.which(name) or "未发现命令行入口")
        print("安装或配置存在不代表授权或实际执行成功。")
        try:
            for row in inventory(root, Path.home(), load(root, INDEX)):
                if "issue" in row:
                    issues.append(row["issue"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            issues.append("无法盘点客户端技能，请先检查技能记录。")
    for issue in issues:
        print("待核对", issue)
    if issues:
        return 2
    engine().doctor(root)
    print("基础设施检查通过。")


def fingerprint(root):
    parts = list(DISTRIBUTION) + ["workspace.json", "capabilities.json"]
    for name in engine().project_ids(root):
        parts.extend(f"projects/{name}/{p}" for p in ("project.json", "TASK.md", "HANDOFF.md"))
    sources = [safe_child(root, path) for path in parts]
    for item in safe_child(root, "knowledge").glob("idea-*.json"):
        sources.append(safe_child(root, "knowledge/" + item.name))
    for item in safe_child(root, "skills").glob("*/SKILL.md"):
        sources.append(safe_child(root, item.relative_to(root).as_posix()))
    sources += [data_file(root, rel) for rel in (INDEX, TASKS, TODOS, INBOX, "audit/grants.json")]
    return identity([(str(p), file_digest(p)) for p in sources if p.is_file()])


def report(root, op):
    path = "records/report.json"
    last = load(root, path)
    if op == "refresh":
        with workspace_lock(root):
            last = dict(time=timestamp(), digest=fingerprint(root), summary=overview(root))
            save(data_file(root, path, True), last)
    if not last:
        print("尚无报告，运行 report refresh。")
        return 2
    current = last["digest"] == fingerprint(root)
    print(last["time"], "与当前记录相符" if current else "已过期，请运行 report refresh。")
    if op != "status":
        print(dump(last["summary"]))
    return 0 if current else 2


def setup(root):
    with workspace_lock(root):
        base = private_root(root, True)
        for sub in ("records", "sessions", "todos", "knowledge-inbox", "audit", "backups", "cache"):
            safe_child(base, sub).mkdir(exist_ok=True)
        for sub in ("skills", "knowledge"):
            safe_child(root, sub).mkdir(exist_ok=True)
        manifest = {"workspace": str(root), "data": str(base), "launcher": str(root / "ws.cmd"),
                    "roles": "governance/roles.json", "agents": "agents/registry.json",
                    "skills": "skills", "settings": "capabilities.json", "projects": "workspace.json"}
        save(data_file(root, "records/machine.json"), manifest)
        print(dump(manifest))


def templates(root, a):
    all_items = read_json(safe_child(root, "integrations/templates.json"))
    if a.op == "list":
        for key, spec in all_items.items():
            print(key, spec["type"], spec.get("url") or spec["command"])
        return
    if a.item not in all_items:
        raise ValueError("用 integration list 查看模板。")
    item = all_items[a.item]
    needed = re.findall(r"\$\{([A-Z0-9_]+)\}", dump(item))
    if a.op == "check":
        missing = [k for k in needed if not os.environ.get(k) or
                   (k.endswith("EXECUTABLE") and not shutil.which(os.environ[k]))]
        print("未配置 " + ", ".join(missing) if missing else "本机参数齐全，未连接真实服务。")
        return 2 if missing else 0
    cfg = {"mcpServers": {a.item: item}}
    print(dump(cfg))
    if a.apply:
        target = data_file(root, f"records/mcp/{a.item}.json", True)
        save(target, cfg)
        print("仅生成本机模板，无凭据值。", target)


def notification(root, a):
    if a.op in ("cancel", "timer"):
        key = verify_id(a.item)
        name = f"records/notices/{key}.json"
        rec = load(root, name)
        if not rec or rec["status"] != "pending":
            raise ValueError("无待触发的计时记录。")
        if a.op == "timer":
            time.sleep(max(0, min(86400, rec["at"] - time.time())))
    else:
        if not 0 <= a.seconds <= 86400:
            raise ValueError("延迟须为 0–86400 秒。")
        key = new_id("notice")
        name = f"records/notices/{key}.json"
        rec = dict(text=required(a.item), status="pending", at=time.time() + a.seconds, quiet=a.quiet)
        if not a.apply:
            print("仅预览本地提醒", rec["text"], a.seconds, "秒后。")
            return
        save(data_file(root, name, True), rec)
        print(key)
        if a.seconds:
            subprocess.Popen([sys.executable, "-X", "utf8", "-B", str(root / "ws.py"), "--root", str(root),
                              "integration", "timer", key], creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    with workspace_lock(root):
        rec = load(root, name)
        if rec["status"] != "pending":
            return
        if a.op == "cancel":
            rec["status"] = "cancelled"
        else:
            rec["status"] = "logged"
            if os.name == "nt" and not rec["quiet"]:
                # Treat all notification text strictly as data, independent of shell syntax.
                script = ("$msg = New-Object -ComObject WScript.Shell; "
                          "$null=$msg.Popup($env:WS_NOTICE,8,'Personal Workspace',64)")
                subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                               env={**os.environ, "WS_NOTICE": rec["text"]}, check=True, timeout=15,
                               creationflags=subprocess.CREATE_NO_WINDOW)
                rec["status"] = "shown"
        save(data_file(root, name), rec)
        print(rec["status"])


def gateway(root, a):
    name = "records/gateway.json"
    with workspace_lock(root):
        info = load(root, name)
        if a.op == "tasks-clean":
            # Never enumerate/delete arbitrary scheduled tasks. Only exact registered names.
            tasks = load(root, "records/scheduled.json", [])
            if not all(re.fullmatch(r"PersonalWorkspace-Hermes-[a-z0-9-]+", task) for task in tasks):
                raise ValueError("计划任务不属于本工作区。")
            for index, task in enumerate(tasks):
                print("计划移除", task)
                if a.apply:
                    subprocess.run(["schtasks.exe", "/delete", "/tn", task, "/f"], check=True, timeout=10)
                    save(data_file(root, "records/scheduled.json", True), tasks[index+1:])
            print("已登记计划任务", len(tasks))
            return
        if a.op == "gateway-start":
            if info:
                raise ValueError("已有网关记录，请先核对状态。")
            exe = a.exe or shutil.which("hermes")
            if not exe or not Path(exe).is_file():
                raise ValueError("未安装 Hermes，可用 --exe 指定本机网关。")
            cmd = [str(Path(exe).resolve()), *(a.arg or ["gateway", "run"])]
            print("本地网关", cmd[0], "参数数量", len(cmd)-1)
            if a.apply:
                proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                birth = process_birth(proc.pid)
                if not birth:
                    if proc.poll() is None:
                        proc.terminate()
                    raise ValueError("网关未能启动或无法核实进程身份。")
                info = dict(pid=proc.pid, exe=cmd[0], born=birth)
                save(data_file(root, name, True), info)
            return
        if not info:
            print("未登记运行中的网关。")
            return
        pid = int(info["pid"])
        birth = process_birth(pid)
        print("进程", pid, "匹配" if birth and birth == info["born"] else "已退出或身份不符")
        if a.op == "gateway-stop" and a.apply:
            if birth and birth != info["born"]:
                raise ValueError("进程身份改变，未停止。")
            if birth:
                import signal
                os.kill(pid, signal.SIGTERM)
            save(data_file(root, name), {})


def process_birth(pid):
    if os.name == "nt":
        out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                              f"(Get-Process -Id {pid} -ErrorAction SilentlyContinue).StartTime.Ticks"],
                             capture_output=True, timeout=8, creationflags=subprocess.CREATE_NO_WINDOW)
        return out.stdout.decode("ascii", "ignore").strip()
    path = Path(f"/proc/{pid}/stat")
    return path.read_text().split()[21] if path.exists() else ""


def run(root, args):
    try:
        if args.action == "summary":
            print(dump(overview(root)))
            pending(root)
        elif args.action == "setup":
            setup(root)
        elif args.action == "health":
            return health(root, args.clients)
        elif args.action == "report":
            return report(root, args.op)
        elif args.action == "integration":
            if args.op in ("list", "mcp", "check"):
                return templates(root, args)
            if args.op in ("notify", "cancel", "timer"):
                return notification(root, args)
            return gateway(root, args)
        else:
            from workspace_archive import run as archive
            return archive(root, args)
    except subprocess.SubprocessError as exc:
        raise ValueError(f"本地工具执行失败 {exc}") from None
