"""Shared local paths and metadata for the personal research workspace."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import time
import uuid

BEIJING = timezone(timedelta(hours=8))
PROJECT_DIRS = ("materials", "work", "deliverables")
WORKFLOWS = ("analysis", "brief", "code")
DIRECTORY_MARKER = ".gitkeep"
RESERVED = {"con","prn","aux","nul",*(f"com{i}" for i in range(1,10)),*(f"lpt{i}" for i in range(1,10))}


def timestamp(*, precise=False):
    return datetime.now(BEIJING).isoformat(timespec="microseconds" if precise else "seconds")


def protected_component(part):
    """Keep workspace installs and connectors out of storage roots and sealed directories."""
    key = part.casefold()
    return (key in {".git", "materials", "deliverables", "_整理规则"} or
            bool(re.fullmatch(r"(?:private|personal)[ _-]?(?:vault|storage)", key)))


def validate_slug(value):
    if (not isinstance(value,str) or not re.fullmatch(r"[A-Za-z0-9\u3400-\u9fff][A-Za-z0-9_\-\u3400-\u9fff]{0,63}",value)
            or value.casefold() in RESERVED):
        raise ValueError("项目或版本名请用 1–64 个中英文、数字、下划线或短横线，避开 Windows 设备名。")
    return value


def linked(path):
    return path.is_symlink() or bool(path.exists() and getattr(path.lstat(),"st_file_attributes",0) & 1024)


def safe_child(root, relative):
    """Reject absolute paths, aliases, and Windows path components that normalize away."""
    path_text = str(relative).replace("\\","/")
    parts = path_text.split("/")
    if any(not part or part in (".","..") or part.rstrip(" .")!=part or
           re.search(r'[<>:"|?*\x00-\x1f]',part) or part.split(".")[0].casefold() in RESERVED for part in parts):
        raise ValueError(f"需要项目内的有效相对路径：{relative}")
    current = Path(root)
    if linked(current):
        raise ValueError(f"目录经过链接：{current}")
    for part in parts:
        current = current / part
        if linked(current):
            raise ValueError(f"路径经过链接：{relative}")
    if not current.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError(f"路径超出项目：{relative}")
    return current


def project_path(root,slug):
    return safe_child(root,"projects/"+validate_slug(slug))


def decode_json(payload):
    """Keep a manual merge from silently selecting the last of two conflicting fields."""
    def unique_fields(pairs):
        fields = {}
        for key, value in pairs:
            if key in fields:
                raise ValueError(f"字段 {key} 重复。请核对两处内容。")
            fields[key] = value
        return fields

    return json.loads(payload.decode("utf-8-sig"), object_pairs_hook=unique_fields)


def read_json(path, *, raw=None):
    try:
        if path.is_file() and path.stat().st_nlink > 1:
            raise ValueError(f"{path.name} 是多处共享的链接文件。请先核对来源，再恢复为独立的项目文件。")
        payload = path.read_bytes() if raw is None else raw
        return decode_json(payload)
    except FileNotFoundError:
        raise ValueError(f"缺少 {path}。请检查项目位置或从保留的副本恢复。") from None
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"无法读取 JSON 文件 {path}：{exc}") from None


def read_state(root, *, check_active=True, raw=None):
    state=read_json(safe_child(root,"workspace.json"),raw=raw)
    if not isinstance(state,dict) or state.get("schema")!=1:
        raise ValueError("workspace.json 的版本不受支持，请使用创建此工作区的程序。")
    if check_active and state.get("active") is not None:
        try:
            validate_slug(state["active"])
        except ValueError:
            raise ValueError("workspace.json 的 active 不是有效项目名。用 ws.cmd list 查看，再用 ws.cmd use 项目名 修复。") from None
    return state


def metadata(project, *, raw=None):
    config=read_json(safe_child(project,"project.json"),raw=raw)
    if not isinstance(config,dict) or config.get("schema")!=1 or not isinstance(config.get("title"),str) or not config["title"].strip():
        raise ValueError(f"{project.name}/project.json 缺少标题或版本不正确。")
    if config.get("workflow") not in WORKFLOWS:
        raise ValueError(f"{project.name}/project.json 的 workflow 应选自 " + "、".join(WORKFLOWS) + "。")
    for key in ("inputs","methods"):
        paths=config.get(key,[])
        if not isinstance(paths,list) or not all(isinstance(p,str) for p in paths):
            raise ValueError(f"project.json 中的 {key} 应是相对文件名列表。")
        for path in paths:safe_child(project,path)
    return config


PROJECT_STATES = {"active": "进行中", "paused": "已暂停", "done": "已完成"}


def state_reason(value):
    if not isinstance(value, str) or any(ord(c) < 32 or c in "\x7f\x85\u2028\u2029" for c in value):
        raise ValueError("项目状态的原因请使用一行文字。")
    return value.strip()


def project_state(config):
    """An absent field is a legacy active project. Keep faults local to the status display."""
    if "project_state" not in config:
        return "active", "", None
    record = config["project_state"]
    status = record.get("status") if isinstance(record, dict) else None
    if not isinstance(status, str) or status not in PROJECT_STATES:
        return None, "", "project.json 中 project_state.status 应为 active、paused 或 done。"
    try:
        reason = state_reason(record.get("reason", ""))
    except ValueError as exc:
        return None, "", f"project.json 中 project_state.reason 有误。{exc}"
    return status, reason, None


def state_label(status, reason):
    return PROJECT_STATES[status] + ("　" + reason if reason else "")


_UNCHECKED = object()


def atomic_text(path,text, *, expected_bytes=_UNCHECKED, prepared=None):
    """An explicit None is a first save. Never overwrite a file which appeared meanwhile."""
    if linked(path) or (path.exists() and path.stat().st_nlink>1):
        raise ValueError(f"拒绝改写链接文件：{path.name}")
    tmp = prepared or path.parent/(".writing-"+uuid.uuid4().hex)
    if prepared is not None and (linked(tmp) or not tmp.is_file() or tmp.stat().st_nlink != 1 or tmp.stat().st_size):
        raise ValueError("临时账本文件异常，已保留，请核对后重试。")
    opened = False
    try:
        with tmp.open("r+" if prepared else "x",encoding="utf-8",newline="\n") as stream:
            info = os.fstat(stream.fileno())
            if info.st_size or info.st_nlink != 1:
                raise ValueError("暂存文件已变化。")
            opened = True
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows readers can briefly deny replacement even while writers are serialized.
        # Retry the rename only, never replay the operation that produced the file.
        for delay in (0.01, 0.02, 0.04, 0.08, 0.16, None):
            if linked(path) or (path.exists() and path.stat().st_nlink > 1):
                raise ValueError(f"拒绝改写链接文件：{path.name}")
            if expected_bytes is not _UNCHECKED and expected_bytes is not None and path.read_bytes() != expected_bytes:
                raise ValueError(f"{path.name} 在保存期间已被编辑。请保留最新内容并重试。")
            try:
                if expected_bytes is not None:
                    tmp.replace(path)
                elif os.name == "nt":
                    tmp.rename(path)  # Windows rename fails if the destination exists.
                else:
                    os.link(tmp, path)
                    tmp.unlink()
                break
            except FileExistsError:
                raise ValueError(f"{path.name} 在保存期间已被创建，原文件已保留。请重新核对。") from None
            except PermissionError as exc:
                if delay is None or getattr(exc, "winerror", None) not in (5, 32, 33):
                    raise
                time.sleep(delay)
    finally:
        if opened:
            tmp.unlink(missing_ok=True)


@contextmanager
def workspace_lock(root, *, wait=0):
    # The lock file remains; OS releases its byte lock if a writer exits.
    cache=safe_child(root,".local")
    cache.mkdir(exist_ok=True)
    path=safe_child(root,".local/workspace.lock")
    if path.exists() and path.stat().st_nlink>1:raise ValueError("状态锁必须是独立文件")
    with path.open("a+b") as stream:
        if stream.seek(0,2)==0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if os.name=="nt":
            import msvcrt
            lock=lambda:msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            unlock=lambda:msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            lock=lambda:fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
            unlock=lambda:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)
        deadline = time.monotonic() + wait
        while True:
            try:
                lock()
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise ValueError("另一条命令正在更新工作区，稍后重试即可。") from None
                time.sleep(0.04)
        try:yield
        finally:
            stream.seek(0)
            unlock()
