"""Separate, allowlisted public exports and private, restorable snapshots."""
import hashlib
import base64
import os
from pathlib import Path
import re
import subprocess
import zipfile

from workspace_bootstrap import DISTRIBUTION, checked_root
from workspace_common import decode_json, read_json, safe_child, timestamp, validate_slug, workspace_lock
from workspace_runtime import (audit, data_file, dump, file_digest, load, new_id, private_root, required, save,
                               verify_id)
from workspace_skills import files, digest, INDEX


def configure(p, key):
    if key == "release":
        p.add_argument("op", choices="preview build verify sync list".split())
        p.add_argument("--skill", action="append", help="单独分发指定个人技能，可重复")
        p.add_argument("--remote", help="明确指定 Git 仓库，默认仅创建本机副本")
        p.add_argument("--push", action="store_true", help="显式推送到新的唯一分支")
    else:
        p.add_argument("op", choices="backup verify restore list cache".split())
    p.add_argument("item", nargs="?", help="备份或发布编号")
    p.add_argument("--dest", type=Path, help="全新目标目录")
    p.add_argument("--apply", action="store_true", help="实际创建或恢复，默认只预览")


def signature(data):
    return hashlib.sha256(data).hexdigest()


def check_public(name, data):
    # Filenames and binary payloads require equal scrutiny. Unknown binary formats
    # are never silently assumed to be safe.
    if any(part.casefold() in {"projects", "materials", "deliverables", ".git", ".local",
                                ".env", "private", "backups", "sessions", "capabilities.json"}
           or part.casefold().startswith(".env.") for part in Path(name).parts):
        raise ValueError("禁止公开私人文件 " + name)
    try:
        text = data.decode("utf-8-sig")
    except UnicodeError:
        raise ValueError("二进制内容需单独人工审核 " + name) from None
    check = text
    if name in ("README.md", "workspace_archive.py"):
        for sample in (r"D:\代码\记账工具", r"E:\项目\记账工具", r"D:\下载\记录.csv"):
            check = check.replace(sample, "<示例>")
    if ("\x00" in text or re.search(
            r"(?i)(?<![\w])[a-z]:[\\/]|(?:api[_-]?key|password|access_token|secret)\s*[:=]\s*[\w+/=-]{8,}", check)
        or re.search(
            r"(?i)(?:[a-z]:[\\/]+(?:users|documents and settings)[\\/]|/(?:home|Users)/[^/\s]+/|"
            r"-----BEGIN (?:OPENSSH |RSA )?PRIVATE KEY|(?:api[_-]?key|password|access_token|secret)"
            r"""["']?\s*[:=]\s*["'][a-z0-9_+/=-]{8,}|(?:ghp_|github_pat_|sk-)[a-z0-9_-]{15,})""",
            name + "\n" + text) or str(Path.home()).casefold() in text.casefold()):
        raise ValueError("疑似私人路径、密钥或不透明内容，阻止公开 " + name)


def public_files(root, names):
    if not names:
        for name in DISTRIBUTION:
            yield name, safe_child(root, name)
        return
    state = load(root, INDEX).get("skills", {})
    for key in sorted(set(names)):
        folder = safe_child(root, "skills/" + validate_slug(key))
        if digest(folder) != state.get(key, {}).get("hash"):
            raise ValueError(f"{key} 尚未纳入管理或内容发生变化。")
        for rel, path in files(folder):
            yield "skills/" + key + "/" + rel, path


def private_files(root):
    # Local machine state, hook backups and audit files stay private. Never
    # recursively follow an external repository or arbitrary root-level files.
    for name in (*DISTRIBUTION, "STATUS.md", "workspace.json", "capabilities.json", "demo-manifest.json"):
        path = safe_child(root, name)
        if path.is_file():
            yield "workspace/" + name, path
    for name in ("projects", "knowledge", "skills", "examples"):
        base = safe_child(root, name)
        if base.is_dir():
            for rel, path in files(base):
                yield f"workspace/{name}/{rel}", path
    base = private_root(root)
    for name in ("records", "sessions", "todos", "knowledge-inbox", "audit", "backups/skills"):
        folder = safe_child(base, name)
        if folder.is_dir():
            for rel, path in files(folder):
                yield f"data/{name}/{rel}", path


def restore_original_instructions(root, sources):
    # Never activate the old workspace's client hooks inside a restored project.
    for project in safe_child(root, "projects").iterdir():
        if not project.is_dir() or project.name.startswith("."):
            continue
        state = load(root, f"backups/connections/{project.name}.json")
        if not state or state.get("directory") != str(project):
            continue
        if state.get("status") != "installed":
            raise ValueError("请先解决未完成的接入 " + project.name)
        for name, rec in state["files"].items():
            key = f"workspace/projects/{project.name}/{name}"
            if key not in sources or file_digest(sources[key]) != rec["hash"]:
                raise ValueError("项目接入文件变化，先核对 " + name)
            if rec["old"] is None:
                del sources[key]
            else:
                sources[key] = base64.b64decode(rec["old"], validate=True)


def build(root, a, public):
    key = new_id("release" if public else "backup")
    sources = dict(public_files(root, a.skill) if public else private_files(root))
    if not public:
        restore_original_instructions(root, sources)
    manifest = {}
    for name, path in sources.items():
        if not isinstance(path, bytes) and (not path.is_file() or path.stat().st_nlink != 1):
            raise ValueError("拒绝共享链接文件 " + name)
        data = path if isinstance(path, bytes) else path.read_bytes()
        if public:
            check_public(name, data)
        manifest[name] = signature(data)
        if public:
            print(name, manifest[name][:12])
    print("公开候选" if public else "仅限私人恢复，关联的外部项目原件需独立备份", len(manifest), "文件")
    if not a.apply or a.op == "preview":
        print("仅预览，不创建归档。")
        return
    directory = data_file(root, "backups/packages", True)
    directory.mkdir(parents=True, exist_ok=True)
    path = safe_child(directory, key + ".zip")
    with zipfile.ZipFile(path, "x", zipfile.ZIP_DEFLATED) as dest:
        for name, source in sources.items():
            data = source if isinstance(source, bytes) else source.read_bytes()
            if signature(data) != manifest[name]:
                raise ValueError("文件在备份期间变化，未登记该归档：" + name)
            dest.writestr(name, data)
    record = dict(files=manifest, time=timestamp(), sha256=file_digest(path), public=public)
    save(safe_child(directory, key + ".json"), record)
    audit(root, "release.build" if public else "backup", item=key, count=len(manifest))
    print(key, path, record["sha256"])


def checked_files(root, key, public):
    key = verify_id(key)
    if key.split("-")[0] != ("release" if public else "backup"):
        raise ValueError("归档类型不符。")
    name = "backups/packages/" + key
    record = load(root, name + ".json")
    path = data_file(root, name + ".zip")
    if not record or record.get("public") is not public or record["sha256"] != file_digest(path):
        raise ValueError("归档来源或指纹不符。")
    with zipfile.ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(record["files"]):
            raise ValueError("清单与实际内容不符。")
        for name in archive.namelist():
            if "\\" in name or any(part in ("", ".", "..") for part in name.split("/")):
                raise ValueError("非法归档路径。")
            data = archive.read(name)
            if signature(data) != record["files"][name]:
                raise ValueError("文件指纹不符。")
            if public:
                if name not in DISTRIBUTION and not name.startswith("skills/"):
                    raise ValueError("不属于允许分发的内容。")
                check_public(name, data)
            elif not name.startswith(("workspace/", "data/")):
                raise ValueError("未知恢复范围。")
            yield name, data


def restore(root, a, public):
    if not a.dest:
        raise ValueError("请提供 --dest 指向新目录。")
    target = checked_root(a.dest, destination=True)
    if (target.exists() or target.is_relative_to(root) or target.is_relative_to(private_root(root))
            or (not public and private_root(target).exists())):
        raise ValueError("请选择工作区与私人目录以外的全新位置。")
    if public and a.push:
        remote = required(a.remote, "--remote")
        if not (remote.startswith("https://") or Path(remote).is_absolute()) or "@" in remote:
            raise ValueError("远程地址须为无内嵌凭据的 HTTPS 地址或本机绝对路径。")
    print("新目录", target)
    if not a.apply:
        return
    target.mkdir(parents=True)
    if not public:
        private_root(target, True)
        (target / "projects").mkdir()
    for name, raw in checked_files(root, a.item, public):
        base = target
        if not public:
            prefix, name = name.split("/", 1)
            if prefix == "data":
                base = private_root(target)
                if name in ("records/machine.json", "records/gateway.json", "records/scheduled.json"):
                    continue
                if name == "audit/grants.json":
                    grants = decode_json(raw)
                    for row in grants.values():
                        row["status"] = "revoked"
                    raw = dump(grants).encode()
            elif name == "workspace.json":
                state = decode_json(raw)
                state.pop("locations", None)
                raw = dump(state).encode()
        file = safe_child(base, name)
        file.parent.mkdir(parents=True, exist_ok=True)
        with file.open("xb") as out:
            out.write(raw)
    if not public:
        from workspace_ops import setup
        setup(target)
        print("已还原到新位置。外部关联、客户端和运行授权请重新核对。")
    elif a.push:
        branch = "codex/" + a.item
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_TERMINAL_PROMPT="0", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
        def git(*args, payload=None):
            return subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull,
                                   "-c", "user.name=Workspace", "-c", "user.email=workspace@localhost",
                                   "-C", target, *args], check=True, timeout=90,
                                  capture_output=True, input=payload, env=env).stdout
        git("init", "-b", branch)
        for name, data in checked_files(root, a.item, True):
            blob = git("hash-object", "-w", "--stdin", payload=data).strip().decode("ascii")
            git("update-index", "--add", "--cacheinfo", "100644", blob, name)
        git("commit", "-m", "Publish " + a.item)
        git("push", "--", remote, "HEAD:refs/heads/" + branch)
    audit(root, "sync" if public else "restore", item=a.item, target=str(target))


def run(root, a):
    public = a.action == "release"
    with workspace_lock(root):
        if a.op == "list":
            folder = data_file(root, "backups/packages")
            for p in sorted(folder.glob(("release" if public else "backup") + "-*.json")):
                row = read_json(safe_child(folder, p.name))
                print(p.stem, row["time"], len(row["files"]), row["sha256"])
        elif a.op in ("preview", "build", "backup"):
            build(root, a, public)
        elif a.op == "cache":
            # Quarantine instead of permanent deletion. Ignore OS and client caches.
            cache = data_file(root, "cache")
            if cache.exists():
                print("本工作区缓存", sum(p.stat().st_size for _, p in files(cache)), "字节")
                if a.apply:
                    out = data_file(root, "backups/" + new_id("cache"), True)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    cache.rename(out)
                    cache.mkdir()
                    print("已移到", out)
        else:
            count = sum(1 for _ in checked_files(root, a.item, public))
            print("核验通过", count, "文件")
            if a.op != "verify":
                restore(root, a, public)
