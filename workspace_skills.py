"""Inventory installed skills and maintain checked, reversible personal copies."""
from collections import defaultdict
import os
import sys
import json
from pathlib import Path
import re
import shutil
import tempfile
import zipfile

from workspace_common import (linked, metadata, read_json, safe_child, timestamp, validate_slug, workspace_lock)
from workspace_profile import load_catalog
from workspace_skill_index import (SearchCache, TOPICS, classify, recommend, references, similar, tokens,
                                   usage_summary)
from workspace_runtime import (audit, data_file, file_digest, identity, load, new_id, project_for,
                               required, save, verify_id, engine)

INDEX = "records/skills.json"
SOURCES = {"codex": ".codex/skills", "claude": ".claude/skills", "agents": ".agents/skills"}


def configure(p, key):
    p.add_argument("op", choices="list scan doctor audit select similar group usage use init import adopt update sync versions restore disable enable pack bundle".split())
    p.add_argument("name", nargs="?", help="技能名称、搜索关键词或包名")
    p.add_argument("--category", choices=(*TOPICS, "其他"), help="按用途筛选")
    p.add_argument("--json", action="store_true", help="输出扫描统计与入口编号")
    p.add_argument("--full", action="store_true", help="本次不复用文件指纹")
    p.add_argument("--group", help="限定在指定组合内推荐")
    p.add_argument("--remove", action="store_true", help="移除组合，保留技能")
    p.add_argument("--result", choices=("verified", "failed", "unverified"), help="本次使用结果")
    p.add_argument("--source", type=Path, help="导入完整的个人技能目录")
    p.add_argument("--client", choices=SOURCES, default="codex")
    p.add_argument("--version", help="恢复点编号，或 use 时核对实际使用的版本指纹")
    p.add_argument("--available", action="append", help="本次宿主明确提供的技能名、插件名:技能名或入口编号，可重复")
    p.add_argument("--evidence-task", help="use 的核验依据，已完成的同项目任务编号")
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
    explicit = bool(re.search(r"""(?im)^disable-model-invocation:[ \t]*['"]?(?:true|yes|on|1)\b""", head))
    policy = safe_child(folder, "agents/openai.yaml")
    if policy.is_file():
        if policy.stat().st_nlink != 1:
            raise ValueError("技能授权策略需要独立文件。")
        explicit |= bool(re.search(r"""(?i)allow_implicit_invocation['"]?\s*:\s*['"]?(?:false|no|off|0)\b""",
                                   policy.read_text(encoding="utf-8-sig")))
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
    """Only supported installation layouts. Never walk dependencies looking for instructions."""
    def children(folder):
        if folder.is_dir() and not linked(folder):
            for path in sorted(folder.iterdir()):
                if not path.name.startswith(".") and not linked(path) and path.is_dir():
                    yield path

    def roots():
        yield "个人库", safe_child(root, "skills")
        for key, relative in (*SOURCES.items(), ("内置", ".codex/skills/.system")):
            yield key, safe_child(home, relative)
        for client in (".codex", ".claude"):
            for store in children(safe_child(home, client + "/plugins/cache")):
                for name in children(store):
                    for version in children(name):
                        yield "插件目录", version / "skills"

    def entries(category, base, depth=0):
        for path in children(base):
            if not (path / "SKILL.md").is_file():
                continue
            yield category, path, depth
            if depth < 3:
                for sub in ("subskills", "skills"):
                    yield from entries(category, path / sub, depth+1)

    for category, base in roots():
        yield from entries(category, base)


def inventory(root, home, state, doctor=False, *, cache=None, fast=False):
    issues, seen, groups = [], defaultdict(list), defaultdict(set)
    main = state.get("skills", {})
    cache = cache or SearchCache(root, home, full=doctor)
    blocked = set()
    for category, path, depth in discover(root, home):
        try:
            title, desc, explicit = header(path)
            key = path.name
            owned = category in ("个人库", *SOURCES)
            managed = owned and not depth
            plugin = category == "插件目录"
            label = category + ("子技能" if depth else "")
            origin = root if category == "个人库" else home
            location = path.relative_to(origin).as_posix()
            entry_id = "s-" + identity((category, location, title))[:12]
            if managed and key != title:
                raise ValueError(f"技能目录 {key} 与声明名称 {title} 不符。")
            parent = path.parents[depth*2-1] if depth else path
            master = main.get(parent.name, {}) if owned else {}
            disabled = bool(master.get("disabled"))
            explicit |= bool(master.get("explicit"))
            if depth:
                explicit |= any(header(path.parents[i*2-1])[2] for i in range(1, depth+1))
            mark = "已停用（工作区）" if disabled else "仅显式" if explicit else "按需"
            if plugin:
                mark += " · 缓存可见，启用状态未知"
            if managed and fast and not master and category in SOURCES and (
                    entry_id not in state.get("external_usage", {})):
                # Advice about an unadopted installation is not proof of its package
                # version. Do not scan unrelated runtimes or dependency trees.
                signature = ""
                mark += " · 新发现，尚未核验包版本"
            elif managed:
                signature = identity(sorted((k, cache.fingerprint(p)) for k, p in files(path)))
                seen[signature].append(key)
                groups[key].add(signature)
                if (master or category == "个人库") and master.get("hash") != signature:
                    blocked.add(path)
                if category == "个人库" and master.get("hash") != signature:
                    issues.append(key + " 主版本待登记或已有直接修改")
                elif category in SOURCES and category in master.get("copies", {}):
                    if master["copies"][category] != signature:
                        issues.append(key + " 客户端有独立修改")
                    elif master["hash"] != signature:
                        issues.append(key + " 可同步新版本")
                elif category in SOURCES:
                    mark += " · 新发现，待 adopt"
            else:
                # External read-only entries are not installable packages.
                policy = safe_child(path, "agents/openai.yaml")
                signature = identity((cache.fingerprint(path / "SKILL.md"),
                                      cache.fingerprint(policy) if policy.is_file() else None, explicit))
            review = parent in blocked
            if review:
                mark += " · 版本待核对"
            body = None
            if not fast:
                raw = (path / "SKILL.md").read_text(encoding="utf-8-sig").split("\n---", 1)[-1]
                body = identity(" ".join((desc + " " + raw).split()))
            tags = classify(title, desc)
            cache.entries[entry_id] = [title + " " + entry_id, signature]
            client = None if category == "个人库" else location.split("/", 1)[0].lstrip(".")
            host = f"{parent.parents[2].name}:{title}" if plugin else title
            yield dict(key=title, category=label, path=path, description=desc, mark=mark,
                       client=client, host=host, available=None, library=bool(master),
                       installed=None if plugin else category != "个人库",
                       version=signature[:12], hash=signature, entry=entry_id, disabled=disabled,
                       managed=managed, plugin=plugin, explicit=explicit, body=body, review=review,
                       topics=tags, terms=tokens(desc))
        except (OSError, ValueError) as exc:
            blocked.add(path)
            issues.append(str(path) + " " + str(exc))
    for key, item in main.items():
        if not safe_child(root, "skills/" + validate_slug(key) + "/SKILL.md").is_file():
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


def select(root, a, rows, state=None):
    state = load(root, INDEX) if state is None else state
    catalog = load_catalog(root)
    pref = catalog["defaults"].get("skills", [])
    project = a.project or engine().project_at_cwd(root)
    text = a.name
    if project:
        selected_project = project_for(root, project)
        cfg = metadata(selected_project)
        project = selected_project.name
        pref = cfg.get("profile", {}).get("skills", pref)
        if not text:
            text = {"code": "开发 测试", "analysis": "数据 分析", "brief": "文档 写作"}.get(
                cfg.get("workflow"), cfg["title"])
    text = required(text, "任务关键词或 --project")
    group = getattr(a, "group", None)
    selected = None
    if group:
        saved = state.get("groups", {}).get(group)
        if not saved:
            raise ValueError("未找到该组合。")
        selected = set()
        lookup = {r["entry"]: r for r in rows if "issue" not in r}
        for item in saved:
            row = lookup.get(item["entry"])
            if row and row["managed"] and not row["hash"]:
                try:
                    row["hash"] = digest(row["path"])
                    row["version"] = row["hash"][:12]
                    row["mark"] = row["mark"].replace(" · 新发现，尚未核验包版本", "")
                except (ValueError, OSError):
                    row = None
            if not row or not row["hash"] or row["version"] != item["version"] or row["review"]:
                print("跳过组合成员", item["entry"], "缺失或版本变化，请先核对 skill group。")
                continue
            selected.add(item["entry"])
    from workspace_skill_index import preferred_entries, host_context, validated_feedback, with_mirrors
    rows = host_context(rows, getattr(a, "client", "codex"), getattr(a, "available", None), filter_client=True)
    preferred = preferred_entries(catalog, pref, rows)
    validated_feedback(root, rows, state, project)
    if getattr(a, "available", None):
        preferred = with_mirrors(preferred, rows)
        if selected is not None:
            selected = with_mirrors(selected, rows)
        rows = [row for row in rows if row["available"] is True]
    if getattr(a, "category", None):
        rows = [row for row in rows if a.category in row["topics"]]
    results = recommend(rows, text, preferred, selected)
    for _, row, why in results:
        print(row["key"], row["entry"], row["category"], row["mark"], row["path"] / "SKILL.md")
        print("  匹配", " · ".join(why), "\n ", row["description"][:350])
    if not results:
        print("无匹配技能。")
    print("建议仅供选择。使用前读取原技能要求，核对显式授权，实际调用后用 skill use 记录。")


def prompt_skill(root, cfg, text, topics, project=None):
    """One candidate name. Never load the dependency tree or trust a cached plugin."""
    from workspace_skill_index import tokens
    base = safe_child(Path.home(), SOURCES["codex"])
    if not base.is_dir():
        return ""
    catalog = load_catalog(root)
    keys = cfg.get("profile", {}).get("skills", catalog["defaults"].get("skills", []))
    if not keys and "skills" in cfg.get("profile", {}):
        return ""
    state = load(root, INDEX)
    masters = state.get("skills", {})
    preferred = set()
    for key in keys:
        item = catalog["skills"].get(key, {})
        if "host_skill" in item:
            preferred.add(item["host_skill"])
        elif key in masters and item.get("path") == f"skills/{key}/SKILL.md":
            preferred.add(key)
    words = tokens(text)
    choices = []
    for i, folder in enumerate(sorted(base.iterdir())):
        if i >= 64:
            break
        if (folder.name.startswith(".") or not folder.is_dir() or linked(folder)
                or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}", folder.name)):
            continue
        master = masters.get(folder.name, {})
        if master.get("disabled") or master.get("explicit"):
            continue
        try:
            manifest = safe_child(folder, "SKILL.md")
            policy = safe_child(folder, "agents/openai.yaml")
            if manifest.stat().st_size > 65536 or (policy.is_file() and policy.stat().st_size > 16384):
                continue
            title, desc, explicit = header(folder)
            if explicit or title != folder.name or not topics.intersection(classify(title, desc)):
                continue
            if master:
                # No version or effectiveness claim here. Skip a visibly divergent installation.
                library = safe_child(root, "skills/" + title + "/SKILL.md")
                if (master.get("copies", {}).get("codex") != master.get("hash")
                        or library.stat().st_size > 65536 or file_digest(library) != file_digest(manifest)):
                    continue
            overlap = len(words & tokens(title + " " + desc[:155].split("不适用")[0]))
            if overlap >= 2 or (overlap and title in preferred):
                # Never walk a dependency tree during a prompt. Reuse feedback only
                # for a provably identical single-manifest package.
                entry = "s-" + identity(("codex", folder.relative_to(Path.home()).as_posix(), title))[:12]
                events = state.get("external_usage", {}).get(entry, {}).get("usage", []) + master.get("usage", [])
                bonus = 0
                if project and events and all(child.name == "SKILL.md" for child in folder.iterdir()):
                    from workspace_skill_index import feedback_valid, outcome
                    version = identity([("SKILL.md", file_digest(manifest))])
                    cache = {}
                    prior = [e for e in events if e.get("project") == project and e.get("hash") == version
                             and feedback_valid(root, e, cache)]
                    bonus, _ = outcome(sorted(prior, key=lambda e: e["time"]))
                    if bonus <= -8:
                        continue
                choices.append((title in preferred, overlap * 4 + bonus, title))
        except (ValueError, OSError):
            continue
    choices.sort(reverse=True)
    if not choices or (len(choices) > 1 and choices[0][:2] == choices[1][:2]):
        return ""
    return choices[0][2]


def group_command(root, a, state, rows):
    groups = state.get("groups", {})
    if a.include or a.remove:
        name = validate_slug(a.name or "")
        if a.remove and (a.include or name not in groups):
            raise ValueError("请选择一个已保存的组合移除，不要同时使用 --include。")
        members = references(rows, a.include or ())
        plan = [dict(entry=r["entry"], key=r["key"], version=r["version"]) for r in members]
        print("移除组合" if a.remove else "更新组合" if name in groups else "新建组合", name)
        for r in members:
            print(" ", r["key"], r["entry"], r["mark"], r["category"])
        if not a.apply:
            print("仅预览。确认后加 --apply。")
            return
        if a.remove:
            del groups[name]
        else:
            groups[name] = plan
        state["groups"] = groups
        save(data_file(root, INDEX, True), state)
        return
    lookup = {r["entry"]: r for r in rows if "issue" not in r}
    if a.name and a.name not in groups:
        raise ValueError("未找到该组合。")
    if not groups:
        print("尚无组合。用 skill group 组合名 --include 技能名 --apply 保存。")
    for name, items in groups.items():
        if a.name and a.name != name:
            continue
        print(name, len(items), "项")
        for item in items:
            current = lookup.get(item["entry"])
            status = "入口缺失" if not current else current["mark"]
            if current and current["version"] != item["version"]:
                status += " · 自保存后有变化"
            print(" ", item["key"], item["entry"], status)


def usage(root, a, state):
    project = project_for(root, a.project).name if a.project else None
    from workspace_skill_index import feedback_valid
    cache = {}
    def overview(events):
        linked = [e for e in events if e.get("task") and (not project or e.get("project") == project)]
        valid = sum(feedback_valid(root, e, cache) for e in linked)
        return usage_summary(events, project) + f"　任务可追溯 {valid}　依据待核对 {len(linked)-valid}"
    for key, item in state.get("skills", {}).items():
        if not a.name or a.name == key:
            print(key, "个人库", overview(item.get("usage", [])))
    for entry, item in state.get("external_usage", {}).items():
        if not a.name or a.name in (item["key"], entry):
            print(item["key"], entry, item["category"], overview(item["usage"]))


def use(root, a, state, rows):
    name = required(a.name, "技能名或入口编号")
    project = project_for(root, a.project)
    row, = references(rows, [name])
    signature = row["hash"]
    if a.version is not None and a.version not in (signature, signature[:12]):
        raise ValueError("与指定技能版本不符，未记录使用情况。")
    event = dict(time=timestamp(precise=True), project=project.name, hash=signature,
                 result=a.result or "unverified")
    if a.evidence_task:
        from workspace_work import TASKS
        from workspace_memory import end_hash
        task = load(root, TASKS).get(verify_id(a.evidence_task))
        if not task or task["project"] != project.name or not any(
                e["event"] in ("check", "checkpoint") for e in task["history"]):
            raise ValueError("必须提供本项目已完成且有核验记录的任务。")
        if not a.version:
            raise ValueError("附任务依据时请用 --version 指明实际使用的版本。")
        event.update(task=task["id"], proof=end_hash(task))
    if row["category"] == "个人库":
        skill = state.get("skills", {}).get(row["key"])
        if not skill or skill.get("hash") != signature:
            raise ValueError("个人版本尚未登记或已有变化。")
    else:
        skill = state.setdefault("external_usage", {}).setdefault(
            row["entry"], dict(key=row["key"], category=row["category"]))
    skill.setdefault("usage", []).append(event)
    save(data_file(root, INDEX, True), state)
    print(name, "use", project.name, a.result or "unverified")


def audit_skills(root, a, rows, state):
    from workspace_skill_index import validated_feedback, outcome
    project = project_for(root, a.project).name if a.project else None
    available = {r["entry"]: r for r in rows if "issue" not in r}
    findings = []
    for row in rows:
        if "issue" in row:
            findings.append(("需核对", row["issue"]))
    findings.extend(similar(rows))
    for group, members in state.get("groups", {}).items():
        for saved in members:
            row = available.get(saved["entry"])
            if not row or row["review"] or row["version"] != saved["version"]:
                findings.append(("组合版本待核对", group + " " + saved["entry"]))
    for entry in state.get("external_usage", {}):
        if entry not in available:
            findings.append(("用过的入口已消失", entry))
    if project:
        validated_feedback(root, list(available.values()), state, project)
        for row in available.values():
            delta, reason = outcome(row["feedback"])
            if delta < 0:
                findings.append((reason, row["key"] + " " + row["entry"]))
    for label, detail in findings:
        print(label, detail)
    print("只读核对", len(available), "处入口，", len(findings), "条复核建议。未改动技能或组合。")


def query(root, a, home, state):
    fast = a.op == "select" and not a.full
    cache = SearchCache(root, home, full=a.full or a.op in ("doctor", "audit") or fast)
    rows = list(inventory(root, home, state, cache=cache, fast=fast))
    if a.op == "audit":
        return audit_skills(root, a, rows, state)
    errors = [r["issue"] for r in rows if "issue" in r]
    changes = cache.changes()
    if a.op in ("scan", "list"):
        try:
            cache.store()
        except (OSError, ValueError) as exc:
            print("本轮未保存扫描缓存", exc, file=sys.stderr)
    usable = [r for r in rows if "issue" not in r and (not a.category or a.category in r["topics"])]
    if a.op == "select":
        return select(root, a, rows, state)
    if a.op == "similar":
        pairs = list(similar(usable))
        for kind, detail in pairs:
            print(kind, detail)
        print(f"{len(pairs)} 组候选，仅比较名称与说明，保留全部入口。")
        return
    if a.op == "list" and a.name:
        usable = [r for r in usable if a.name.casefold() in
                  " ".join(str(r[k]) for k in ("key", "entry", "category", "path", "description", "mark")).casefold()]
    from workspace_skill_index import host_context
    # Resolve identities against all entries before applying name or category filters.
    host_context(rows, a.client, a.available)
    stats = dict(entries=len(rows)-len(errors), matched=len(usable), managed=len(state.get("skills", {})),
                 reused=cache.hits, read=cache.reads, changes=changes, issues=errors)
    if a.json:
        if a.op == "list":
            stats["skills"] = [{k: r[k] for k in ("entry", "key", "category", "topics", "version", "mark",
                                                    "client", "host", "installed", "library", "available", "explicit", "disabled", "review")}
                               for r in usable]
        print(json.dumps(stats, ensure_ascii=False))
    else:
        for issue in errors:
            print("待核对", issue)
        if a.op == "list":
            for row in usable:
                print(row["key"], row["entry"], row["category"], row["mark"], row["version"],
                      "、".join(row["topics"]), row["path"])
        if a.op == "scan" or (a.op == "list" and any(changes.values())):
            for key, names in changes.items():
                print(key, len(names), "、".join(names))
        print(f"共 {stats['entries']} 处入口，匹配 {stats['matched']} 处，个人库 {stats['managed']} 项，"
              f"待核对 {len(errors)} 项。读取 {cache.reads} 份，复用 {cache.hits} 份指纹。插件目录仅表示本机可见。")
    return 2 if errors and a.op == "doctor" else 0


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
    if a.op in ("disable", "enable", "versions", "sync", "restore") and not item:
        raise ValueError("请先将技能纳入个人库。")
    if a.op == "versions":
        for version, desc in item["versions"].items():
            print(version, desc["time"], desc["hash"])
        return
    if a.op in ("disable", "enable"):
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
        # If the process stops during replacement, recovery points must still be addressable.
        if key in state["skills"]:
            save(data_file(root, INDEX, True), state)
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
    if a.json and a.op not in ("list", "doctor", "scan"):
        raise ValueError("--json 适用于 list、scan、doctor。")
    if a.available and a.op not in ("list", "select"):
        raise ValueError("--available 仅用于 list 或 select。")
    if a.evidence_task and a.op != "use":
        raise ValueError("--evidence-task 仅用于 use。")
    if a.group and a.op != "select":
        raise ValueError("--group 仅用于 select。")
    if a.remove and a.op != "group":
        raise ValueError("--remove 仅用于 group。")
    if a.result and a.op != "use":
        raise ValueError("--result 仅用于 use。")
    if a.op in ("list", "doctor", "audit", "scan", "similar", "select"):
        return query(root, a, home, state)
    if a.op == "usage":
        return usage(root, a, state)
    # Ranking and named groups never install or overwrite client files. Keep scanning
    # outside the shared writer lock so a cold scan cannot stall a project's hooks.
    if a.op == "group":
        rows = list(inventory(root, home, state))
        if not a.apply:
            return group_command(root, a, state, rows)
        with workspace_lock(root, wait=2):
            if state != load(root, INDEX):
                raise ValueError("技能清单已变化，请重新核对。")
            return group_command(root, a, state, rows)
    if a.op == "use":
        rows = list(inventory(root, home, state, cache=SearchCache(root, home, full=True)))
        with workspace_lock(root, wait=2):
            if state != load(root, INDEX):
                raise ValueError("技能清单已变化，请重新核对。")
            return use(root, a, state, rows)
    with workspace_lock(root, wait=2):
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
