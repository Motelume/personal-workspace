"""Shared local storage and command routing. No client discovery at import time."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
import hashlib
import importlib
import json
import os
from pathlib import Path
import re
import secrets
import sys

from workspace_common import atomic_text, read_json, safe_child, timestamp, workspace_lock

MODULES = {
    "workspace_consistency": {"reconcile": "核对项目状态与失效记录"},
    "workspace_stage": {"stage": "按任务核验改动、提交、交接与收尾"},
    "workspace_autosync": {"autosync": "管理项目验收后的推送和框架公开同步"},
    "workspace_push": {"privacy": "核对发布隐私、管理本机 Git 推送前检查"},
    "workspace_sync": {"sync": "查看同一项目的 Codex 对话进展和重叠文件"},
    "workspace_context": {"context": "按任务和字数准备接续资料", "explain": "查找入口、机制与资料位置",
                          "workflow": "检查项目、待办、授权与交付状态"},
    "workspace_work": {
        "records": "任务登记、计划、进展与恢复", "todo": "私人待办与依赖",
        "knowledge": "按来源整理、审核和查找方法", "today": "可推进事项和中断提醒"},
    "workspace_connect": {"connect": "项目接入、检查或撤销", "hook": "客户端项目事件（读取标准输入）",
                          "migration": "定位和核验本机项目会话"},
    "workspace_skills": {"skill": "发现、选择、校验、备份和维护 Skill"},
    "workspace_governance": {"agent": "注册、委派、授权与审计", "changes": "变更预检和范围核对"},
    "workspace_ops": {"summary": "工作区总览", "health": "检查工作区和平台", "setup": "初始化私有数据与本机清单",
                      "report": "报告生成和时效", "release": "分发包预览、核验、发布和同步",
                      "integration": "MCP、通知、运行环境和网关", "maintenance": "备份、迁移及恢复"},
}


def register(sub, argv):
    # Keep the cost of ordinary commands independent of optional integrations.
    offset = 2 if argv and argv[0] == "--root" else int(bool(argv and argv[0].startswith("--root=")))
    selected = argv[offset] if len(argv) > offset else None
    for name, group in MODULES.items():
        for key, help_text in group.items():
            if selected == "hook" and key != selected:
                continue
            parser = sub.add_parser(key, help=help_text, description=help_text, allow_abbrev=False)
            if key == selected:
                module = importlib.import_module(name)
                module.configure(parser, key)
                parser.set_defaults(extension=module.run)
    return selected


def identity(text):
    return hashlib.sha256(text if isinstance(text, bytes) else str(text).encode("utf8")).hexdigest()


def new_id(prefix):
    return prefix + "-" + secrets.token_hex(6)


def required(value, label="内容"):
    if not isinstance(value, str) or not value.strip() or len(value) > 4000 or "\0" in value:
        raise ValueError(f"请提供{label}（1–4000 字符）。")
    return value.strip()


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_text(path, dump(value))


def private_root(root, create=False):
    base = safe_child(root.parent, root.name + "-data")
    marker = safe_child(base, ".workspace-owner.json")
    if marker.is_file():
        owner = read_json(marker)
        if owner != {"schema": 1, "workspace": str(root)}:
            raise ValueError(f"私人数据归属不同，请核对搬迁路径：{base}")
    elif base.exists() and (not base.is_dir() or any(base.iterdir())):
        raise ValueError(f"私人目录非空且没有归属凭据，已保留：{base}")
    elif create:
        base.mkdir(exist_ok=True)
        with marker.open("x", encoding="utf8") as stream:
            stream.write(dump({"schema": 1, "workspace": str(root)}))
    return base


def data_file(root, name, create=False):
    return safe_child(private_root(root, create=create), name)


class RecordIssue(ValueError):
    """Safe operator diagnostics with only the file, row number and problem type."""


def check_dependencies(name, pending):
    # Walk iteratively so a long, valid history cannot exhaust the Python call stack.
    complete = set()
    for start in pending:
        if start in complete:
            continue
        stack, visiting = [(start, False)], set()
        while stack:
            key, leaving = stack.pop()
            if leaving:
                visiting.remove(key)
                complete.add(key)
            elif key in visiting:
                raise RecordIssue(f"{name} 发现任务依赖循环，请按任务编号核对 after。")
            elif key not in complete:
                visiting.add(key)
                stack.append((key, True))
                stack.extend((dep, False) for dep in pending[key] if dep in pending)


def valid_scope(row):
    for key in ("planned", "extra_paths"):
        if key in row and (not isinstance(row[key], list) or
                           any(not isinstance(p, str) or not p for p in row[key])):
            return False
    for key in ("targets", "extra_files", "shell_targets", "checked_files", "reported_files"):
        if key in row and (not isinstance(row[key], dict) or
                           any(not path or not isinstance(mark, str) for path, mark in row[key].items())):
            return False
    return True


def check_store(name, rows, *, deep=False):
    """Validate private records without reflecting their untrusted text in diagnostics."""
    tasks = name in ("records/tasks.json", "todos/items.json")
    if not tasks and name not in ("knowledge-inbox/items.json", "audit/grants.json", "records/skills.json"):
        return
    if not isinstance(rows, dict):
        raise ValueError(f"记录格式异常，已保留 {name}")
    if name == "records/skills.json":
        if any(not isinstance(rows.get(k, {}), dict) for k in ("skills", "external_usage", "groups")):
            raise ValueError(f"技能记录格式异常，已保留 {name}")
        return
    if not deep and not tasks:
        return
    pending, owners = {}, set()
    for i, (key, row) in enumerate(rows.items(), 1):
        problem = ""
        if not isinstance(row, dict) or not isinstance(row.get("project"), str):
            problem = "缺少项目归属"
        elif tasks:
            if row.get("id") != key or row.get("state") not in ("active", "waiting", "paused", "review", "done", "archived"):
                problem = "编号或状态异常"
            elif not (isinstance(row.get("history"), list) and row["history"] and isinstance(row.get("after"), list)):
                problem = "历史或依赖缺失"
            elif any(not isinstance(dep, str) or dep == key or dep not in rows or not isinstance(rows[dep], dict)
                     or rows[dep].get("project") != row["project"] for dep in row["after"]):
                problem = "依赖缺失、循环或跨项目"
            elif (not isinstance(row["history"][-1], dict)
                  or row["history"][-1].get("state", row["state"]) != row["state"]):
                problem = "任务状态与末条历史不符"
            elif not valid_scope(row):
                problem = "文件范围格式异常"
            elif row.get("session") is not None and not isinstance(row["session"], str):
                problem = "会话绑定异常"
            elif deep:
                if any(not isinstance(row.get(k), str) for k in ("title", "updated", "agent", "kind", "step")):
                    problem = "任务字段缺失"
                elif any(not isinstance(e, dict) or not all(isinstance(e.get(k), str) for k in ("time", "event", "text"))
                         for e in row["history"]):
                    problem = "历史条目异常"
            if not problem:
                if row["after"]:
                    pending[key] = row["after"]
                if row.get("agent") == "codex" and row.get("session") and row["state"] not in ("done", "archived"):
                    owner = (row["project"], row["session"])
                    if owner in owners:
                        problem = "同项目未关闭任务的会话重复绑定"
                    owners.add(owner)
        elif name == "knowledge-inbox/items.json":
            if (row.get("state") not in ("pending", "approved", "local", "rejected", "retired")
                    or any(not isinstance(row.get(k), str) for k in ("topic", "text", "source", "hash"))):
                problem = "记忆来源或状态缺失"
        elif not all(isinstance(row.get(k), str) for k in ("task", "session", "client", "expires", "status")):
            problem = "授权字段缺失"
        if problem:
            raise RecordIssue(f"{name} 第 {i} 项{problem}，请核对原始记录。")
    if pending:
        check_dependencies(name, pending)


_event_reads = ContextVar("workspace_event_reads", default=None)


@contextmanager
def event_reads():
    """Share decoded read-only ledgers for one event only. Writers bypass this context."""
    token = _event_reads.set({})
    try:
        yield
    finally:
        _event_reads.reset(token)


def load(root, name, default=None):
    path = data_file(root, name)
    if not path.exists():
        return default if default is not None else {}
    cache = _event_reads.get() if name in ("records/tasks.json", "knowledge-inbox/items.json") else None
    raw = None
    if cache is not None:
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError(f"{name} 需要是独立普通文件。")
        # The cursor lock can race another process. Compare bytes, even on equal size/mtime.
        raw = path.read_bytes()
        if path in cache and cache[path][0] == raw:
            return cache[path][1]
    rows = read_json(path, raw=raw)
    check_store(name, rows)
    if cache is not None:
        cache[path] = (raw, rows)
    return rows


def audit(root, event, **details):
    row = dict(time=timestamp(precise=True), event=event, **details)
    save(data_file(root, "audit/" + new_id("log") + ".json", True), row)


def task_stage(root, alias):
    return data_file(root, f"cache/task-writes/{identity(alias)}.tmp", True)


def prepare_task_write(root, alias):
    """Create an empty, host-readable file before a Windows sandbox writes its turn."""
    with workspace_lock(root, wait=2):
        slot = task_stage(root, alias)
        slot.parent.mkdir(parents=True, exist_ok=True)
        if slot.exists():
            if not slot.is_file() or slot.stat().st_nlink != 1:
                raise ValueError("写入暂存文件不独立，已保留，请先运行 health。")
            if slot.stat().st_size:
                # The writer lock rules out an in-flight staged transaction. Keep
                # these bytes for investigation, never interpret or replay them.
                preserved = data_file(root, "recovery/" + new_id("interrupted") + ".tmp", True)
                preserved.parent.mkdir(parents=True, exist_ok=True)
                if preserved.exists():
                    raise ValueError("恢复副本重名，已保留原文件。")
                slot.rename(preserved)
        if not slot.exists():
            slot.touch(exist_ok=False)


@contextmanager
def edit(root, name, *, wait=0, lock_held=False):
    """Callers already inside workspace_lock may update related records before unlocking."""
    with nullcontext() if lock_held else workspace_lock(root, wait=wait):
        path = data_file(root, name)
        original = path.read_bytes() if path.exists() else None
        old = read_json(path, raw=original) if original is not None else {}
        if not isinstance(old, dict):
            raise ValueError(f"记录格式异常，已保留 {name}")
        check_store(name, old, deep=True)
        before = dump(old)
        yield old
        after = dump(old)
        if after != before:
            target = data_file(root, name, True)
            target.parent.mkdir(parents=True, exist_ok=True)
            sid = os.environ.get("CODEX_THREAD_ID")
            slot = None
            if name == "records/tasks.json" and os.name == "nt" and sid:
                candidate = task_stage(root, identity(sid)[:24])
                if candidate.exists():
                    slot = candidate
            atomic_text(target, after, prepared=slot, expected_bytes=original)


def engine():
    # Reuse the exact CLI routing functions, including when launched as a script.
    if hasattr(sys.modules["__main__"], "routed_project"):
        return sys.modules["__main__"]
    import ws
    return ws


def project_for(root, label):
    return engine().selected(root, label)


def file_digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_id(value):
    if not re.fullmatch(r"[a-z]+-[a-f0-9]{12}", value or ""):
        raise ValueError("请提供清单中的完整编号。")
    return value
