"""Shared local storage and command routing. No client discovery at import time."""
from contextlib import contextmanager
import hashlib
import importlib
import json
from pathlib import Path
import re
import secrets
import sys

from workspace_common import atomic_text, read_json, safe_child, timestamp, workspace_lock

MODULES = {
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
            parser = sub.add_parser(key, help=help_text, description=help_text, allow_abbrev=False)
            if key == selected:
                module = importlib.import_module(name)
                module.configure(parser, key)
                parser.set_defaults(extension=module.run)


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


def load(root, name, default=None):
    path = data_file(root, name)
    if not path.exists():
        return default if default is not None else {}
    return read_json(path)


def audit(root, event, **details):
    row = dict(time=timestamp(precise=True), event=event, **details)
    save(data_file(root, "audit/" + new_id("log") + ".json", True), row)


@contextmanager
def edit(root, name):
    with workspace_lock(root):
        old = load(root, name)
        if not isinstance(old, dict):
            raise ValueError(f"记录格式异常，已保留 {name}")
        before = dump(old)
        yield old
        if dump(old) != before:
            save(data_file(root, name, True), old)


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
