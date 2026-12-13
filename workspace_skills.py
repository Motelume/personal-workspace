"""Inventory installed skills and maintain checked, reversible personal copies."""
from collections import defaultdict
import os
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from workspace_common import (linked, metadata, read_json, safe_child, timestamp, validate_slug, workspace_lock)
from workspace_profile import load_catalog
from workspace_runtime import (audit, data_file, file_digest, identity, load, new_id, project_for,
                               required, save, verify_id)

INDEX = "records/skills.json"
SOURCES = {"codex": ".codex/skills", "claude": ".claude/skills", "agents": ".agents/skills"}


def configure(p, key):
    p.add_argument("op", choices="list doctor select usage use init import adopt update sync versions restore disable enable pack bundle".split())
    p.add_argument("name", nargs="?", help="技能名称、搜索关键词或包名")
    p.add_argument("--source", type=Path, help="导入完整的个人技能目录")
    p.add_argument("--client", choices=SOURCES, default="codex")
    p.add_argument("--version", help="恢复点编号")
    p.add_argument("--description")
    p.add_argument("--project")
    p.add_argument("--include", action="append", help="包内的个人技能名")
    p.add_argument("--apply", action="store_true", help="确认保存、更新或同步")
    p.add_argument("--home", type=Path, help="隔离测试的客户端主目录，默认当前用户")


def header(folder):
    path = safe_child(folder, "SKILL.md")
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("缺少独立 SKILL.md")
    text = path.read_text(encoding="utf-8-sig")
    if not text.startswith("---\n") or "\n---" not in text[4:]:
        raise ValueError("缺少技能头部")
    head = text[4:].split("\n---", 1)[0]
    def field(key):
        match = re.search(r"(?m)^" + key + r":[ \t]*(.*)$", head)
        return match[1].strip().strip("'\"") if match else ""
    title = required(field("name"), "技能名")
    desc = field("description")
    if desc in (">", "|", ">-", "|-"):
        desc = " ".join(s.strip() for s in re.findall(r"(?m)^[ \t]+(.+)$", head))
    explicit = field("disable-model-invocation").lower() == "true"
    policy = safe_child(folder, "agents/openai.yaml")
    if policy.is_file():
        explicit |= bool(re.search(r"allow_implicit_invocation:\s*false", policy.read_text(encoding="utf-8-sig")))
    return title, required(desc, "技能说明"), explicit


def files(folder):
    if not folder.is_dir() or linked(folder):
        raise ValueError(f"需真实技能目录：{folder}")
    for directory, dirs, names in os.walk(folder, onerror=lambda e: (_ for _ in ()).throw(e)):
        for name in sorted(dirs + names):
            path = Path(directory) / name
            if linked(path) or (name in names and (not path.is_file() or path.stat().st_nlink != 1)):
                raise ValueError(f"拒绝打包链接或特殊文件：{path}")
            if name in (".git", ".env", ".ssh", ".local") or name.lower().endswith((".pem", ".key")):
                raise ValueError(f"请先分离凭据或内部数据：{name}")
            if name in names:
                yield path.relative_to(folder).as_posix(), path


def digest(folder):
    return identity(sorted((k, file_digest(p)) for k, p in files(folder)))


def expect(folder, name):
    title, desc, explicit = header(folder)
    if title != name:
        raise ValueError(f"技能目录 {name} 与声明名称 {title} 不符。")
    return dict(hash=digest(folder), description=desc, explicit=explicit)


def discover(root, home):
    roots = [("个人库", safe_child(root, "skills"))]
    roots += [(name, home / rel) for name, rel in SOURCES.items()]
    roots.append(("内置", home / ".codex/skills/.system"))
    cache = home / ".codex/plugins/cache"
    for category, base in roots:
        if base.is_dir() and not linked(base):
            for path in sorted(base.iterdir()):
                if not path.name.startswith(".") and path.is_dir() and (path / "SKILL.md").is_file():
                    yield category, path
    for parent in (cache, home / ".claude/plugins/cache"):
        if parent.is_dir() and not linked(parent):
            for path in sorted(parent.glob("*/*/*/skills/*/SKILL.md")):
                if not any(linked(p) for p in path.parents if p.is_relative_to(parent)):
                    yield "插件目录", path.parent


def inventory(root, home, state, doctor=False):
    issues, seen, groups = [], defaultdict(list), defaultdict(set)
    main = state.get("skills", {})
    for category, path in discover(root, home):
        try:
            title, desc, explicit = header(path)
            key = path.name
            mark = "仅显式" if explicit else "按需"
            entry = main.get(key, {})
            if entry.get("disabled"):
                mark = "已停用（工作区）"
            if category in ("个人库", *SOURCES):
                data = expect(path, key)
                seen[data["hash"]].append(key)
                groups[key].add(data["hash"])
                if category == "个人库" and entry.get("hash") != data["hash"]:
                    issues.append(key + " 主版本待登记或已有直接修改")
                elif category in SOURCES and category in entry.get("copies", {}):
                    if entry["copies"][category] != data["hash"]:
                        issues.append(key + " 客户端有独立修改")
                    elif entry["hash"] != data["hash"]:
                        issues.append(key + " 可同步新版本")
                elif category in SOURCES:
                    mark += " · 新发现，待 adopt"
            yield dict(key=title, category=category, path=path, description=desc, mark=mark,
                       version=entry.get("hash", "")[:12])
        except (OSError, ValueError) as exc:
            issues.append(str(path) + " " + str(exc))
    for key, item in main.items():
        if not safe_child(root, "skills/" + validate_slug(key)).is_dir():
            issues.append(key + " 主版本丢失")
        for source in item.get("copies", {}):
            if source in SOURCES and not (home / SOURCES[source] / key / "SKILL.md").is_file():
                issues.append(f"{key} 在 {source} 的副本已丢失")
    for key, hashes in groups.items():
        if len(hashes) > 1:
            issues.append(key + " 同名内容不同")
    for keys in seen.values():
        if len(set(keys)) > 1:
            issues.append("内容重复 " + " ".join(keys))
    for issue in dict.fromkeys(issues):
        yield {"issue": issue}


def backup(root, name, folder, checksum):
    target = data_file(root, f"backups/skills/{name}/{new_id('ver')}", True)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(folder, target, symlinks=True)
    if digest(target) != checksum:
        raise ValueError(f"备份核对失败：{target}")
    return target.name


def swap(src, dest, checksum, old):
    """Only swap exact snapshots. Interrupted original copies remain in the same parent."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    staged = dest.parent / ("." + new_id("stage"))
    original = dest.parent / ("." + new_id("preserved"))
    if src.is_relative_to(dest) or dest.is_relative_to(src):
        raise ValueError("来源和目标不能互相包含。")
    shutil.copytree(src, staged, symlinks=True)
    if digest(staged) != checksum or digest(src) != checksum:
        raise ValueError("复制时来源发生变化，保留暂存目录供核对。")
    if old:
        if digest(dest) != old:
            raise ValueError("目标在同步期间发生变化。")
        dest.rename(original)
    try:
        if dest.exists() or linked(dest):
            raise ValueError("目标已存在，拒绝覆盖。")
        staged.rename(dest)
    except (OSError, ValueError):
        if old and not dest.exists():
            original.rename(dest)
        raise
    if old and digest(original) == old:
        shutil.rmtree(original)


def register_profile(root, key, meta, *, preview=False):
    catalog = load_catalog(root)
    old = catalog["skills"].get(key, {})
    path = f"skills/{key}/SKILL.md"
    if old and old.get("host_skill") != key and old.get("path") != path:
        raise ValueError(f"个人清单里有其他同名入口 {key}，请先核对。")
    if preview:
        return
    catalog["skills"][key] = dict(path=path, description=meta["description"])
    save(safe_child(root, "capabilities.json"), catalog)


def select(root, a, rows):
    text = required(a.name, "任务关键词").casefold()
    catalog = load_catalog(root)
    pref = catalog["defaults"].get("skills", [])
    if a.project:
        pref = metadata(project_for(root, a.project)).get("profile", {}).get("skills", pref)
    hints = {"论文": "paper", "绘图": "figure", "图表": "figure", "审校": "quality",
             "审稿": "quality", "写作": "workflow", "访谈": "grilling", "提问": "grilling"}
    terms = {t for t in re.findall(r"[\w-]+", text) if len(t) > 1}
    terms.update(word for token, word in hints.items() if token in text)
    scores = {}
    for row in rows:
        if "issue" in row or "停用" in row["mark"]:
            continue
        key = row["key"]
        if row["category"] == "插件目录" and key not in pref and text != key.casefold():
            continue
        if "仅显式" in row["mark"] and key.casefold() != text:
            continue
        hay = (key + " " + row["description"]).casefold()
        weight = sum(4 if term in key.lower() else 1 for term in terms if term in hay)
        weight += 100 if text == key.lower() else 2 if key in pref else 0
        if weight and key not in scores:
            scores[key] = (weight, row)
    for _, row in sorted(scores.values(), key=lambda x: -x[0])[:4]:
        print(row["key"], row["mark"], row["path"] / "SKILL.md", "\n ", row["description"][:350])
    if not scores:
        print("无匹配技能。")
    print("建议仅供选择。使用前读取原技能要求，核对显式授权，实际调用后用 skill use 记录。")


def pack(root, state, a):
    names = [validate_slug(a.name)] if a.op == "pack" else [validate_slug(s) for s in a.include or []]
    if not names:
        raise ValueError("用 --include 选择个人技能。")
    selected = {}
    for key in dict.fromkeys(names):
        folder = safe_child(root, "skills/" + key)
        if digest(folder) != state.get("skills", {}).get(key, {}).get("hash"):
            raise ValueError("请先核对技能版本。")
        selected[key] = folder
        print("个人备份包", key, digest(folder))
    if a.apply:
        out = data_file(root, "backups/packages/" + new_id("skills") + ".zip", True)
        out.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out, "x", zipfile.ZIP_DEFLATED) as z:
            for key, folder in selected.items():
                for rel, path in files(folder):
                    z.write(path, f"{key}/{rel}")
        print(out, file_digest(out))


def change(root, a, state, home, key, source):
    validate_slug(key)
    target = safe_child(root, "skills/" + key)
    item = state.setdefault("skills", {}).get(key, {})
    if a.op in ("disable", "enable", "use", "versions", "sync", "restore") and not item:
        raise ValueError("请先将技能纳入个人库。")
    if a.op == "versions":
        for version, desc in item["versions"].items():
            print(version, desc["time"], desc["hash"])
        return
    if a.op in ("disable", "enable", "use"):
        if a.op == "use":
            if item.get("disabled"):
                raise ValueError("此技能已停用。")
            project = project_for(root, a.project)
            item.setdefault("usage", []).append(dict(time=timestamp(), project=project.name))
        else:
            item["disabled"] = a.op == "disable"
        save(data_file(root, INDEX, True), state)
        print(key, a.op)
        return
    if a.op == "sync":
        source = target
        target = safe_child(home, SOURCES[a.client] + "/" + key)
    if a.op == "restore":
        version = verify_id(a.version)
        if version not in item["versions"]:
            raise ValueError("版本不属于这个技能。")
        source = data_file(root, f"backups/skills/{key}/{version}")
    if not source:
        raise ValueError("需要 --source 目录。")
    info = expect(source, key)
    register_profile(root, key, info, preview=True)
    signature = info["hash"]
    old = digest(target) if target.exists() else None
    if a.op == "restore" and signature != item["versions"][version]["hash"]:
        raise ValueError("备份内容已变化。")
    if a.op == "sync" and (signature != item["hash"] or
                            (old and old not in (signature, item.get("copies", {}).get(a.client)))):
        raise ValueError("检测到独立修改，拒绝覆盖。请先核对两边内容。")
    if a.op in ("adopt", "import", "init") and old and old != signature:
        raise ValueError(f"{key} 已有不同主版本。请先用 doctor 查看。")
    if a.op in ("update", "restore") and old and old != item.get("hash") and source != target:
        raise ValueError("主版本存在未登记的独立修改，请先用 update 名称 --apply 收录。")
    print(key, a.op, signature[:12], "→", target)
    if not a.apply:
        print("仅预览。确认后加 --apply。")
        return
    versions = item.setdefault("versions", {})
    def snapshot(folder, checksum):
        def intact(version, record):
            if record["hash"] != checksum:
                return False
            path = data_file(root, f"backups/skills/{key}/{verify_id(version)}")
            return path.is_dir() and digest(path) == checksum
        if not any(intact(v, record) for v, record in versions.items()):
            key_id = backup(root, key, folder, checksum)
            versions[key_id] = dict(hash=checksum, time=timestamp())
            print("恢复点", key_id)
    if old and old != signature:
        snapshot(target, old)
    snapshot(source, signature)
    if old != signature:
        swap(source, target, signature, old)
    if digest(target) != signature:
        raise ValueError("目标验证未通过。")
    copies = item.setdefault("copies", {})
    if a.op in ("sync", "adopt"):
        copies[a.client] = signature
    if a.op != "sync":
        item.update(info, time=timestamp())
        item.setdefault("origin", str(source) if a.op != "init" else "自建")
    state["skills"][key] = item
    save(data_file(root, INDEX, True), state)
    register_profile(root, key, item)
    audit(root, "skill." + a.op, skill=key, hash=signature)


def run(root, a):
    home = (a.home or Path.home()).resolve(strict=True)
    state = load(root, INDEX)
    if a.op in ("list", "doctor", "select"):
        rows = list(inventory(root, home, state, a.op == "doctor"))
        if a.op == "select":
            return select(root, a, rows)
        errors = [r["issue"] for r in rows if "issue" in r]
        for row in rows:
            if "issue" in row:
                print("待核对", row["issue"])
            elif a.op == "list" and (not a.name or a.name.casefold() in str(row).casefold()):
                print(row["key"], row["category"], row["mark"], row["version"], row["path"])
        print(f"共 {len(rows)-len(errors)} 处入口，个人库 {len(state.get('skills', {}))} 项，待核对 {len(errors)} 项。插件目录仅表示本机可见。")
        return 2 if errors and a.op == "doctor" else 0
    if a.op == "usage":
        for key, item in state.get("skills", {}).items():
            if not a.name or a.name == key:
                print(key, item.get("origin"), len(item.get("usage", [])), "次", item.get("usage", [])[-5:])
        return
    with workspace_lock(root):
        state = load(root, INDEX)
        if a.op in ("pack", "bundle"):
            return pack(root, state, a)
        if a.op == "adopt":
            base = safe_child(home, SOURCES[a.client])
            names = [validate_slug(a.name)] if a.name else [p.name for p in sorted(base.iterdir())
                      if not p.name.startswith(".") and (p / "SKILL.md").is_file()]
            for name in names:
                change(root, a, state, home, name, safe_child(base, name))
            return
        if a.op == "init":
            key = validate_slug(a.name)
            desc = required(a.description, "--description")
            if "\n" in desc or "\r" in desc:
                raise ValueError("技能说明应为一行。")
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp)
                (src / "SKILL.md").write_text(f"---\nname: {key}\ndescription: {desc}\n---\n\n# {key}\n\n{desc}\n", encoding="utf8")
                change(root, a, state, home, key, src)
            return
        source = a.source.absolute() if a.source else None
        key = validate_slug(a.name or (source.name if source else ""))
        if a.op == "update" and not source:
            source = safe_child(root, "skills/" + key)
        change(root, a, state, home, key, source)
