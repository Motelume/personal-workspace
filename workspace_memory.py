"""Evidence-backed memory. Unreviewed and project-local text stays in the private inbox."""
from datetime import date, datetime
import json
import re

from workspace_common import BEIJING, WORKFLOWS, atomic_text, metadata, read_json, safe_child, timestamp
from workspace_connect import directory
from workspace_decisions import (CHECKPOINT_STAMP, latest_handoff,
                                 normalized_key, parse_decisions, saved_checkpoint)
from workspace_evidence import check_receipt, journal_index
from workspace_runtime import (audit, dump, edit, file_digest, identity, load, new_id, project_for, engine,
                               required, save, verify_id)
from workspace_sync import clean
from workspace_work import INBOX, TASKS

KINDS = {"preference": "个人偏好", "project": "项目记忆", "method": "通用方法", "failure": "失败经验"}
OPS = "inbox suggest show keep approve reject list find retire recall audit patterns".split()


def configure(p):
    p.add_argument("--source", help="项目记录内的依据文件")
    p.add_argument("--repo-source", help="已关联开发目录内的依据文件")
    p.add_argument("--topic", help="主题，跨项目共享时另行填写")
    p.add_argument("--kind", choices=KINDS)
    p.add_argument("--when", help="适用关键词，逗号分隔，任一命中才推荐")
    p.add_argument("--workflow", choices=WORKFLOWS)
    p.add_argument("--until", help="有效至北京时间 YYYY-MM-DD")
    p.add_argument("--checked", help="实际验证或偏好确认依据")
    p.add_argument("--replaces", help="确认新条目时同时停用本项目旧条目")
    p.add_argument("--confirm", action="store_true", help="用户确认仅在本项目启用、共享或停用")
    p.add_argument("--json", action="store_true")


def normalized(text, label="内容"):
    return clean(required(text, label))


def until(value):
    if value is not None and not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("有效期需为 YYYY-MM-DD。")
    if value and date.fromisoformat(value) < datetime.now(BEIJING).date():
        raise ValueError("有效期已过。")
    return value


def source_file(project, base, source):
    path = safe_child(base, required(source, "--source"))
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError(f"请提供 {project.name} 的独立普通文件。")
    return path


def end_hash(task):
    """An archive operation does not alter the completed work being cited."""
    history = [e for e in task["history"] if e["event"] != "archive"]
    if task["state"] not in ("done", "archived") or not history or history[-1]["event"] != "finish":
        raise ValueError("原任务未完成。")
    return identity(json.dumps([task["project"], task["title"], history, task.get("team"),
                                task.get("team_history"), task.get("checked_files")], sort_keys=True, ensure_ascii=False))


def candidate(root, project, text, source, topic, *, kind="method", when="", checked="", workflow=None,
              expires=None, repo=False, decision=False, task=None, lock_held=False):
    title = normalized_key(topic) if decision else normalized(topic or "通用", "主题")
    item = dict(project=project.name, text=normalized(text, "候选内容"), source=source, topic=title,
                kind=kind, state="pending", when=normalized(when) if when else "",
                checked=normalized(checked) if checked else "尚未核验",
                workflow=workflow, until=until(expires), time=timestamp(precise=True))
    if task:
        item.update(task=task["id"], hash=end_hash(task))
    else:
        base = directory(root, project) if repo else project
        if repo and base == project:
            raise ValueError("尚未关联开发目录。")
        path = source_file(project, base, source)
        item.update(hash=file_digest(path), source=path.relative_to(base).as_posix())
        if repo:
            item["location"] = identity(str(base))
        if decision:
            note = path.read_text(encoding="utf-8-sig")
            latest = latest_handoff(note)
            marker = CHECKPOINT_STAMP.fullmatch(latest.lines[1][0]) if len(latest.lines) > 1 else None
            active = parse_decisions(note).active.get(title)
            if (not marker or not active or active.date != latest.date or clean(active.text) != item["text"]
                    or saved_checkpoint(note, marker[1]) != latest):
                raise ValueError("无法确认最新具名约定，未生成候选。")
            item.update(checkpoint=marker[1], decision_date=active.date, hash=marker[2])
    fields = ("project", "kind", "topic", "text", "source", "hash", "workflow", "when", "until", "location", "checked")
    with edit(root, INBOX, wait=2, lock_held=lock_held) as items:
        for key, old in items.items():
            if old.get("state") in ("pending", "local", "approved") and all(
                    old.get(k) == item.get(k) for k in fields):
                return key
        key = new_id("idea")
        items[key] = item
    return key


def learn(root, task, args):
    """Create review candidates after the task transaction has committed. Never execute memories."""
    project = project_for(root, task["project"])
    entries = task["history"]
    def recent(events):
        return next((e["text"] for e in reversed(entries) if e["event"] in events), "")
    check = recent(("check", "checkpoint")) or "尚未核验"
    # Old progress notes can contain a plan superseded by a later check.
    text = args.lesson or recent(("team-accept", "check", "checkpoint")) or args.text or check
    if text and text != "尚未核验" and (args.lesson or not task.get("had_temporary_scope")):
        candidate(root, project, text, task["id"], task["title"], task=task,
                  kind="method" if args.lesson else "project", checked=check,
                  workflow=None if args.lesson else metadata(project)["workflow"])
    failures = [job["text"] for group in task.get("team_history", []) for job in group["jobs"]
                if job["state"] in ("fail", "blocked")]
    if args.failure or (failures and not task.get("had_temporary_scope")):
        candidate(root, project, args.failure or "；".join(failures)[:3600], task["id"], task["title"],
                  task=task, kind="failure", checked=check)
    if not task.get("had_temporary_scope") and patterns(root, project, for_task=task["id"]):
        print(f"多项独立核验发现重复经验，复核可用 knowledge patterns --project {project.name}。仍仅保留在本项目。")


def check_source(root, item, *, cache=None):
    """Share reads within one invocation only. Never trust a persisted memory index."""
    until(item.get("until"))
    cache = {} if cache is None else cache
    label = item["project"]
    if ("project", label) not in cache:
        project = project_for(root, label)
        if project.name != label:
            raise ValueError("原项目已更名或不存在。")
        cache["project", label] = project
    project = cache["project", label]
    if "task" in item:
        if TASKS not in cache:
            cache[TASKS] = load(root, TASKS)
        task = cache[TASKS].get(verify_id(item["task"]))
        if not task or task["project"] != project.name or end_hash(task) != item["hash"]:
            raise ValueError("原任务已变化。")
        if item.get("kind") == "project":
            last = next((h for h in reversed(task["history"]) if h["event"] in ("check", "checkpoint")), {})
            if last.get("event") == "checkpoint" or last.get("verified_receipt"):
                check_receipt(root, project, last, cache)
            if not last.get("basis"):
                raise ValueError("旧项目事实缺少核验时的依据，请重新核实。")
            if ("basis", label) not in cache:
                from workspace_sources import review_basis
                cache["basis", label] = review_basis(project)
            if cache["basis", label] != last["basis"]:
                raise ValueError("任务核验后的材料、方法或约定已变化。")
            from workspace_work import claimed_files, recovery_files
            if claimed_files(task) or task.get("checked_files"):
                current = recovery_files(root, task)
                if "unknown" in current.values() or current != task.get("checked_files"):
                    raise ValueError("任务核验过的文件已变化或无法核实。")
        return
    base = directory(root, project) if "location" in item else project
    if "location" in item and identity(str(base)) != item["location"]:
        raise ValueError("原工作目录已改变。")
    src = source_file(project, base, item["source"])
    if "checkpoint" in item:
        stamps, _, decisions = journal_index(project, cache)
        entry = decisions.active.get(item["topic"])
        if (decisions.issues or not entry or stamps.get(item["checkpoint"]) != (item["hash"], entry.date)
                or entry.date != item["decision_date"] or
                clean(entry.text) != item["text"]):
            raise ValueError("具名约定已替换、撤销或无法核实。")
    else:
        if ("digest", src) not in cache:
            cache["digest", src] = file_digest(src)
        if cache["digest", src] != item["hash"]:
            raise ValueError("原依据已变化，请重新提取。")


def share_path(root, key):
    return safe_child(root, f"knowledge/{verify_id(key)}.json")


def sharing_policy(root, project, cache):
    from workspace_privacy import policy
    key = ("sharing-policy", project)
    if cache is None:
        return policy(root, sharing_from=project)
    if key not in cache:
        cache[key] = policy(root, sharing_from=project)
    return cache[key]


def shared(root, key, item, *, cache=None):
    if item["state"] != "approved":
        raise ValueError("尚未批准共享。")
    path = share_path(root, key)
    if not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("缺少独立共享副本。")
    row = read_json(path)
    if row.get("state") != "approved" or item.get("published") != identity(row):
        raise ValueError("共享副本已变化。")
    rules = sharing_policy(root, item["project"], cache)
    if rules.reason(" ".join(row.get(k, "") for k in ("text", "topic", "when"))):
        raise ValueError("共享内容命中当前隐私规则，请重新核对。")
    return row


def issue(root, key, item, *, cache=None):
    try:
        check_source(root, item, cache=cache)
        if item["state"] == "approved":
            shared(root, key, item, cache=cache)
    except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
        return str(exc) or "无法验证来源。"
    return ""


def approved(root, items=None):
    rows = items if items is not None else load(root, INBOX)
    cache = {}
    for key, item in rows.items():
        if item["state"] == "approved" and not issue(root, key, item, cache=cache):
            yield key, shared(root, key, item, cache=cache)


def revoked_hints(root, project, prior, checked):
    """Check only memories this reader actually saw. Do not run under the write lock."""
    tracked = {key: mark for key, mark in prior.items() if key.startswith("_memory.")
               and checked.get(key) != mark}
    if not tracked:
        return {}
    try:
        items = load(root, INBOX)
        workflow = metadata(project)["workflow"]
        cache = {}
        for field, mark in list(tracked.items()):
            key = verify_id(field[len("_memory."):])
            item = items.get(key)
            if (item and item.get("state") in ("approved", "local")
                    and (item["state"] == "approved" or item["project"] == project.name)
                    and (not item.get("workflow") or item["workflow"] == workflow)
                    and identity(item)[:24] == mark and not issue(root, key, item, cache=cache)):
                del tracked[field]
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        pass  # Unverifiable prior hints should not silently survive a read failure.
    return tracked


def term_hit(term, text):
    if not term:
        return False
    if term.isascii():
        return bool(re.search(r"(?<![a-z0-9_])" + re.escape(term) + r"(?![a-z0-9_])", text))
    return term in text


def patterns(root, project, *, for_task=None):
    """Only revalidate sources for repeated signatures, keeping task closure inexpensive."""
    groups, cache = {}, {}
    for key, item in load(root, INBOX).items():
        if (item["project"] != project.name or item["state"] not in ("pending", "local")
                or not item.get("task") or item.get("kind") not in ("method", "project", "failure")):
            continue
        text = item["text"]
        if (len(text) < 6 or "[已隐藏]" in text or not item.get("checked") or item["checked"] == "尚未核验"):
            continue
        signature = (item["kind"], item.get("workflow"), " ".join(text.casefold().split()))
        groups.setdefault(signature, []).append((key, item))
    rows = []
    for group in groups.values():
        ids = {item["task"] for _, item in group}
        if len(ids) < 2 or (for_task and for_task not in ids):
            continue
        rules = sharing_policy(root, project.name, cache)
        sources = {}
        for key, item in group:
            if rules.reason(item["text"]):
                continue
            try:
                check_source(root, item, cache=cache)
                task = cache[TASKS][item["task"]]
            except (OSError, ValueError, TypeError, KeyError):
                continue
            if task.get("had_temporary_scope") or not any(e["event"] in ("check", "checkpoint") for e in task["history"]):
                continue
            sources[item["task"]] = (key, item)
        if len(sources) >= 2 and (not for_task or for_task in sources):
            _, first = next(iter(sources.values()))
            rows.append(dict(kind=first["kind"], text=first["text"], count=len(sources),
                             candidates=[key for key, _ in sources.values()]))
    return rows


def recall(root, project, query="", *, limit=6, ledger=None, only_kind=None, conditional=False, receipts=None):
    """Only approved text crosses a project boundary. Conditions are filters, never instructions."""
    cfg = metadata(project)
    query = query.casefold()
    matches = []
    cache = {TASKS: ledger} if ledger is not None else {}
    for key, item in load(root, INBOX).items():
        if only_kind and item.get("kind", "method") != only_kind:
            continue
        own = item["project"] == project.name
        if item["state"] != "approved" and not (own and item["state"] == "local"):
            continue
        if item.get("workflow") and item["workflow"] != cfg["workflow"]:
            continue
        local = item["state"] == "local"
        try:
            row = item if local else shared(root, key, item, cache=cache)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
        when = row.get("when") or ""
        terms = [t.strip().casefold() for t in re.split("[,，]", when) if t.strip()]
        hits = [t for t in terms if term_hit(t, query)]
        if (conditional and not terms) or (when and not hits):
            continue
        kind = item.get("kind", "method")
        label = KINDS[kind]
        if query:
            text = (row["topic"] + " " + row["text"]).casefold()
            words = re.findall(r"[\w-]+", query)
            if (not terms and kind != "preference" and not any(term_hit(t, text) for t in words)
                    and not term_hit(row["topic"].casefold(), query)):
                continue
        summary = dict(id=key, kind=kind, label=label, scope="本项目" if local else "已确认共享",
                       topic=clean(row["topic"]), text=clean(row["text"]), when=when)
        # A specific approved trigger beats an incidental short match, independent of insertion order.
        relevance = (len(hits), max(map(len, hits), default=0))
        if hits:
            summary["matched"] = hits
        matches.append(((bool(terms), relevance, local, kind in ("failure", "preference"),
                         row.get("time", "")), summary, item))
    result = []
    for _, summary, item in sorted(matches, key=lambda p: p[0], reverse=True):
        if len(result) >= limit:
            break
        try:
            check_source(root, item, cache=cache)
        except (ValueError, OSError, KeyError, TypeError, AttributeError):
            continue
        if receipts is not None:
            receipts["_memory." + verify_id(summary["id"])] = identity(item)[:24]
        result.append(summary)
    return result


def review(root, a, items, key):
    item = items.get(key)
    if not item or (a.project and a.project != item["project"]):
        raise ValueError("找不到本项目的知识候选。")
    if a.op == "reject" and item["state"] == "pending":
        item["state"] = "rejected"
        return
    if not a.confirm:
        raise ValueError("使用前须由用户确认用途、范围和隐私，再加 --confirm。")
    if a.op == "retire" and item["state"] in ("approved", "local"):
        if item["state"] == "approved":
            retire_copy(root, key, item)
        item["state"] = "retired"
        return
    if a.op not in ("keep", "approve") or item["state"] not in ("pending", "local"):
        raise ValueError("不能复用已处理的记录。")
    check_source(root, item)
    if a.checked is not None:
        item["checked"] = normalized(a.checked)
    if a.workflow:
        item["workflow"] = a.workflow
    if a.until is not None:
        item["until"] = until(a.until)
    replaced = None
    if a.replaces:
        replaced = items.get(verify_id(a.replaces))
        if (replaced is None or replaced is item or replaced["project"] != item["project"]
                or replaced["state"] not in ("local", "approved")
                or replaced["state"] != ("local" if a.op == "keep" else "approved")):
            raise ValueError("只能替换本项目同范围的生效记录。")
    if a.op == "keep":
        if item["state"] != "pending" or a.text or a.topic:
            raise ValueError("keep 仅在本项目启用原候选，改写时请重新提交。")
        if a.when is not None:
            item["when"] = normalized(a.when)
        item["state"] = "local"
    else:
        text = normalized(a.text, "审核后可跨项目使用的 --text")
        if any(k != a.replaces and e["text"] == text for k, e in approved(root, items)):
            raise ValueError("已经有相同的共享方法。")
        if item.get("when") and not a.when:
            raise ValueError("请用 --when 明确填写可共享的适用条件。")
        public = dict(text=text, topic=normalized(a.topic or "通用"), state="approved", time=timestamp())
        if a.when:
            public["when"] = normalized(a.when)
        if re.search(r"(?i)(?:[a-z]:[\\/]|\\\\[^\\\s]+\\|(?<!:)//[^/\s]+/|/(?:home|users)/|[\w.+-]+@[\w.-]+\.\w+|\b(?:task|grant)-[a-f0-9]{12}|\[已隐藏\])",
                     " ".join(public.values())):
            raise ValueError("共享内容含私人路径、标识或凭据提示，请先脱敏。")
        if sharing_policy(root, item["project"], None).reason(" ".join(public.values())):
            raise ValueError("共享正文、主题或条件含私人标识，请先脱敏。")
        path = share_path(root, key)
        if path.exists():
            if not path.is_file() or path.stat().st_nlink != 1:
                raise ValueError("请核对已有共享文件。")
            prior = read_json(path)
            if not isinstance(prior, dict) or not prior.get("time") or prior != dict(public, time=prior["time"]):
                raise ValueError("已有不同的共享文件，已保留，请核对。")
            public = prior
        else:
            save(path, public)
        item.update(state="approved", published=identity(public))
    item["confirmed"] = timestamp(precise=True)
    if replaced:
        if replaced["state"] == "approved":
            retire_copy(root, a.replaces, replaced)
        replaced.update(state="retired", replaced_by=key)
        item["replaces"] = a.replaces


def retire_copy(root, key, item):
    path = share_path(root, key)
    if path.exists():
        if not path.is_file() or path.stat().st_nlink != 1:
            raise ValueError("共享条目不是独立文件，请先核对。")
        original = path.read_bytes()
        if item.get("published") == identity(read_json(path, raw=original)):
            atomic_text(path, dump(dict(state="retired", time=timestamp())), expected_bytes=original)
        else:
            print("共享文件已变化，原文件保留，请手动核对。")


def run(root, a):
    if a.op == "suggest":
        if bool(a.source) == bool(a.repo_source):
            raise ValueError("请指定一份 --source 或 --repo-source。")
        key = candidate(root, project_for(root, a.project), a.text or a.item, a.source or a.repo_source,
                        a.topic, kind=a.kind or "method", when=a.when, checked=a.checked,
                        expires=a.until, workflow=a.workflow, repo=bool(a.repo_source))
        print(key)
        return
    if a.op == "patterns":
        rows = patterns(root, project_for(root, a.project))
        if a.json:
            print(json.dumps(rows, ensure_ascii=False))
        else:
            for row in rows:
                print(KINDS[row["kind"]], row["count"], "项独立记录", row["text"], "、".join(row["candidates"]))
            print("重复经验待复核", len(rows), "组。先查 knowledge show，不自动批准或跨项目共享。")
        return
    if a.op == "recall":
        rows = recall(root, project_for(root, a.project), a.item or "", limit=50, only_kind=a.kind)
        if a.json:
            print(json.dumps(rows, ensure_ascii=False))
        else:
            for row in rows:
                print(row["id"], row["scope"], row["label"], row["topic"], row["text"], row["when"])
            if not rows:
                print("没有可用的已确认记忆。")
        return
    if a.op in ("list", "find"):
        term = required(a.item, "关键词").casefold() if a.op == "find" else ""
        for key, item in approved(root):
            if term in (item["topic"] + item["text"]).casefold():
                print(key, item["topic"], item["text"], item.get("when", ""))
        return
    # The workspace root remains the owner's central review surface. Never expand
    # a shared ID into private details implicitly from another project's directory.
    here = engine().project_at_cwd(root) if not a.project else None
    a.project = a.project or here
    if a.op in ("inbox", "audit", "show"):
        items = load(root, INBOX)
        if a.op == "show":
            item = items.get(verify_id(a.item))
            if (here and item and item["project"] != here and item.get("state") == "approved"
                    and not issue(root, a.item, item)):
                row = shared(root, a.item, item)
                print(a.item, "共享版本", row["topic"], row["text"], "共享适用", row.get("when") or "未限定")
                return
            if not item or (a.project and item["project"] != a.project):
                raise ValueError("找不到本项目的候选。")
            items = {a.item: item}
        cache = {}
        for key, item in items.items():
            if a.project and a.project != item["project"]:
                continue
            if a.op == "inbox" and item["state"] != "pending":
                continue
            if a.kind and item.get("kind", "method") != a.kind:
                continue
            problem = issue(root, key, item, cache=cache) if item["state"] not in ("retired", "rejected") else ""
            print(key, item["project"], item["state"], KINDS[item.get("kind", "method")],
                  item["topic"], "待核对 " + problem if problem else "")
            if a.op != "audit":
                print("  原记录", item["text"], "来源", item["source"], item["hash"][:12])
                print("  核验", item.get("checked", "未登记"), "适用", item.get("when") or "未限定",
                      "流程", item.get("workflow") or "不限", "有效至", item.get("until") or "未指定")
                if item["state"] == "approved" and not problem:
                    public = shared(root, key, item)
                    print("  共享版本", public["topic"], public["text"], "共享适用", public.get("when") or "未限定")
        return
    key = verify_id(a.item)
    with edit(root, INBOX, wait=2) as items:
        review(root, a, items, key)
        state = items[key]["state"]
    audit(root, "knowledge." + a.op, item=key)
    print(key, state)
