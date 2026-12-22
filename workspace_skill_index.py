"""Local, disposable search index. Never use search fingerprints to authorize a write."""
from collections import Counter, defaultdict
from itertools import combinations
import re

from workspace_runtime import data_file, file_digest, identity, load, save

# The first matching topic is the primary filter. A skill can have several topics.
TOPICS = {
    "设计": "design layout style typography poster figma ui ux frontend aesthetic 视觉 美编 排版 海报 设计 界面 前端",
    "科研": "academic science scientific research paper citation literature assignment 科研 学术 论文 文献 研究 参考文献",
    "写作": "writing write proofread editing document docs grammar quality 写作 润色 审稿 审校 校对 报告 文档",
    "数据": "data spreadsheet statistics analysis chart figure excel plotting 数据 表格 分析 图表 统计 绘图",
    "开发": "code coding python developer debugging debug git github backend programming 开发 编程 调试 后端 代码 仓库",
    "测试": "test tests testing pytest qa regression debugging 测试 审查 回归 复核 验收 检查",
    "演示": "presentation slides powerpoint deck ppt 演示 幻灯片 汇报",
    "多媒体": "imagegen images video audio animation photographic 生图 视频 音频 动画 图片",
    "规划": "grilling planning plan requirements interview 访谈 提问 需求 规划 方案",
    "工具": "installer skill plugin automation workflow storage manage 安装 技能 插件 自动化 整理 工作流",
}


def tokens(text):
    raw = re.findall(r"[a-z0-9]+|[\u3400-\u9fff]+", text.casefold())
    result = set()
    for word in raw:
        if word.isascii():
            if len(word) >= 2:
                result.add(word)
        else:
            result.update(word[i:i+2] for i in range(len(word)-1))
    return result


def topics(text):
    words = tokens(text)
    return [cat for cat, aliases in TOPICS.items()
            if any(alias in words if alias.isascii() else alias in text for alias in aliases.split())]


def classify(title, desc):
    # Names and opening purpose carry more weight than incidental examples in a long policy.
    primary = topics(title)
    detail = topics(desc[:155].split("不适用")[0])
    if primary:
        return list(dict.fromkeys(primary + detail))[:3]
    return detail[:3] or ["其他"]


class SearchCache:
    """Re-enumerate each tree. Reuse file hashes only while cheap metadata agrees."""
    def __init__(self, root, home, *, full=False):
        self.root = root
        self.file = f"cache/skill-scan-{identity(str(home))[:20]}.json"
        try:
            previous = load(root, self.file)
        except (ValueError, OSError):
            previous = {}
        if not isinstance(previous, dict) or previous.get("schema") != 1:
            previous = {}
        self.known = previous.get("entries", {})
        self.cached = {} if full else previous.get("files", {})
        if not isinstance(self.known, dict) or not all(isinstance(v, list) and len(v) == 2 for v in self.known.values()):
            self.known = {}
        if not isinstance(self.cached, dict):
            self.cached = {}
        self.full = full
        self.files, self.entries = {}, {}
        self.hits = self.reads = 0

    def fingerprint(self, path):
        key = identity(str(path))
        if key in self.files:
            return self.files[key][-1]
        info = path.stat()
        meta = [info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino]
        old = self.cached.get(key)
        if (isinstance(old, list) and old[:-1] == meta and isinstance(old[-1], str)
                and re.fullmatch("[0-9a-f]{64}", old[-1]) and path.name not in ("SKILL.md", "openai.yaml")):
            self.hits += 1
            signature = old[-1]
        else:
            self.reads += 1
            signature = file_digest(path)
            after = path.stat()
            if meta != [after.st_size, after.st_mtime_ns, after.st_ctime_ns, after.st_ino]:
                raise ValueError(f"扫描期间发生变化，请重试 {path.name}")
        self.files[key] = [*meta, signature]
        return signature

    def changes(self):
        return {"新增": [v[0] for k, v in self.entries.items() if k not in self.known],
                "变化": [v[0] for k, v in self.entries.items() if k in self.known and v != self.known[k]],
                "不再可见": [v[0] for k, v in self.known.items() if k not in self.entries]}

    def store(self):
        # No instructions, source text, full client paths or project content.
        if self.known != self.entries or self.files != self.cached or self.full:
            save(data_file(self.root, self.file, True),
                 dict(schema=1, files=self.files, entries=self.entries))


def similar(rows):
    rows = [r for r in rows if "issue" not in r]
    entries = {}
    groups = defaultdict(list)
    for r in rows:
        groups[r["key"]].append(r)
        entries.setdefault((r["key"], r["body"]), r)
    for key, group in groups.items():
        if len(group) > 1:
            label = "多来源同名" if len({r["body"] for r in group}) == 1 else "同名说明不同"
            yield label, key + "　" + "、".join(r["entry"] for r in group)
    for a, b in combinations(entries.values(), 2):
        if a["key"] == b["key"]:
            continue
        x, y = a["terms"], b["terms"]
        score = len(x & y) / max(1, len(x | y))
        if a["body"] == b["body"]:
            label = "说明与正文重复"
        elif len(x & y) >= 4 and score >= .55:
            label = f"用途相近 {score:.0%}"
        else:
            continue
        yield label, f"{a['key']} ({a['entry']})  {b['key']} ({b['entry']})"


def references(rows, requested):
    """Resolve a bare name only when it has one meaning; never alias a plugin to a master."""
    selected = {}
    for key in requested:
        matches = [r for r in rows if "issue" not in r and key in (r["entry"], r["key"])]
        masters = [r for r in matches if r["category"] == "个人库"]
        if len(masters) == 1 and all(r["managed"] and r["hash"] == masters[0]["hash"] for r in matches):
            matches = masters
        if len(matches) != 1:
            raise ValueError(f"{key} 缺失或存在多个入口，请用 skill list 核对并指定入口编号。")
        row = matches[0]
        if row["review"]:
            raise ValueError(f"{key} 版本待核对，请用 skill doctor 检查。")
        if row["disabled"]:
            raise ValueError(f"{key} 已停用。")
        selected[row["entry"]] = row
    return list(selected.values())


def activity(state, row):
    item = state.get("skills", {}).get(row["key"], {}) if row["category"] == "个人库" else {}
    return item.get("usage", []) + state.get("external_usage", {}).get(row["entry"], {}).get("usage", [])


def usage_summary(events, project=None):
    subset = [e for e in events if not project or project == e["project"]]
    results = Counter(e.get("result", "unverified") for e in subset)
    projects = Counter(e["project"] for e in subset)
    return (f"{len(subset)} 次　通过 {results['verified']}　未通过 {results['failed']}　"
            f"未核验 {results['unverified']}　最近 {subset[-1]['time'] if subset else '无'}　"
            + "、".join(f"{k}×{v}" for k, v in projects.most_common()))


def host_context(rows, client, available, *, filter_client=False):
    """An installation, even an exact plugin version, is not proof of host invocation."""
    rows = [r for r in rows if "issue" not in r]
    scope = {client, "agents"} if client == "codex" else {client}
    if available:
        matched = set()
        ambiguous = set()
        for name in dict.fromkeys(available):
            candidates = [r["entry"] for r in rows if r["client"] in scope
                          and name in (r["host"], r["entry"])]
            if len(candidates) == 1:
                matched.add(candidates[0])
            elif candidates:
                ambiguous.update(candidates)
        for row in rows:
            key = row["entry"]
            if key in matched:
                row["available"] = True
                row["mark"] = row["mark"].replace("缓存可见，启用状态未知", "插件目录") + " · 本次宿主列出"
            elif key in ambiguous:
                row["mark"] += " · 宿主同名，需核对入口编号"
            else:
                row["available"] = False
                row["mark"] += " · 本次宿主未列出"
    if filter_client:
        # Retain masters for matching version and provenance, never as host results.
        return [r for r in rows if r["client"] is None or
                (r["client"] in scope and (not available or r["available"] is True))]
    return rows


def preferred_entries(catalog, keys, rows):
    """Resolve capability aliases only against the selected client's unambiguous entry."""
    result = set()
    for key in keys:
        item = catalog["skills"].get(key, {})
        if "path" in item:
            matches = [r for r in rows if r["category"] == "个人库"
                       and item["path"] == f"skills/{r['key']}/SKILL.md"]
        else:
            name = item.get("host_skill")
            matches = [r for r in rows if r["client"] and name in (r["host"], r["entry"])]
        if len(matches) == 1:
            result.add(matches[0]["entry"])
    return result


def with_mirrors(entries, rows):
    versions = {(r["key"], r["hash"]) for r in rows
                if r["entry"] in entries and r["managed"] and r["hash"] and not r["review"]}
    return entries | {r["entry"] for r in rows
                      if r["managed"] and not r["review"] and (r["key"], r["hash"]) in versions}


def feedback_valid(root, event, cache):
    if not event.get("task"):
        return True  # Explicit user/agent report, not independent evidence.
    from workspace_work import TASKS
    from workspace_memory import end_hash
    try:
        if TASKS not in cache:
            cache[TASKS] = load(root, TASKS)
        task = cache[TASKS][event["task"]]
        return task["project"] == event["project"] and end_hash(task) == event["proof"]
    except (OSError, ValueError, TypeError, KeyError):
        return False


def validated_feedback(root, rows, state, project):
    """Merge a personal master and identical mirrors before scoring. Never merge homonyms."""
    history, cache = defaultdict(list), {}
    def group(row):
        return (row["key"], row["hash"]) if row["managed"] and row["hash"] else row["entry"]
    for row in rows:
        for event in activity(state, row):
            if (event.get("project") == project and event.get("hash") == row["hash"]
                    and feedback_valid(root, event, cache)):
                history[group(row)].append(event)
    for row in rows:
        row["feedback"] = sorted(history[group(row)], key=lambda e: e["time"])


def outcome(events):
    # Unverified uses cannot erase earlier evidence. The caller scopes by project and version.
    recent = [e["result"] for e in events if e.get("result") in ("verified", "failed")][-4:]
    if not recent:
        return 0, ""
    if recent[-2:] == ["failed", "failed"]:
        return -8, "本项目同版连续未通过，建议复核"
    latest = recent[-1] == "verified"
    score = (3 if latest else -3) + sum(1 if x == "verified" else -1 for x in recent[:-1])
    return score, "本项目同版上次通过" if latest else "本项目同版上次未通过"


def recommend(rows, text, pref, selected=None):
    terms, wanted = tokens(text), set(topics(text))
    candidates = {}
    for row in rows:
        if "issue" in row or row["disabled"] or row["review"]:
            continue
        key, entry = row["key"], row["entry"]
        exact = text.casefold() in (key.casefold(), entry.casefold(), row.get("host", key).casefold())
        if selected is not None and entry not in selected:
            continue
        if row["explicit"] and not exact:
            continue
        if row["plugin"] and not row.get("available") and not exact and entry not in pref and selected is None:
            continue
        reasons = []
        hits = terms & tokens(key)
        common = terms & row["terms"]
        focus = set(topics(key))
        if not focus:
            focus = set(topics(row["description"][:95]))
        score = min(len(hits), 4) * 5 + min(len(common), 6)
        if hits or common:
            reasons.append("关键词 " + "、".join(sorted(hits or common)[:3]))
        categories = wanted.intersection(focus)
        if categories:
            if row["category"].endswith("子技能") and not (common or hits or exact or selected or key in pref):
                continue
            score += len(categories) * 4
            reasons.append("、".join(sorted(categories)))
        if key in pref or entry in pref:
            if not score and not exact and selected is None:
                continue
            score += 4
            reasons.append("项目配置")
        if exact:
            score += 100
            reasons.append("点名")
        if not score:
            continue
        adjustment, reason = outcome(row.get("feedback", []))
        if reason:
            if adjustment <= -8 and not exact:
                continue
            score += adjustment
            reasons.append(reason)
        # Only collapse identical managed mirrors. A homonym is never silently preferred.
        group = (key, row["hash"]) if row["managed"] and row["hash"] else entry
        if score > 0 and (group not in candidates or score > candidates[group][0]):
            candidates[group] = (score, row, reasons)
    return sorted(candidates.values(), key=lambda x: (-x[0], x[1]["key"]))[:5]
