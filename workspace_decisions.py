"""Read project checkpoints and current agreements from HANDOFF.md."""
from collections import deque
from dataclasses import dataclass
from hashlib import sha256
from itertools import groupby
import json
import re


CHECKPOINT = re.compile(r"## 接续记录(?:[ \t]*·[ \t]*(.*))?[ \t]*")
CHECKPOINT_STAMP = re.compile(r"<!-- workspace-checkpoint:v1 ([a-f0-9]{64}) ([a-f0-9]{64}) -->")
LEGACY_SECTIONS = {"## 上次做到哪": "done", "## 下次继续": "next"}
SUMMARY_FIELD = re.compile(r"^(?:\*\*)?(已完成|当前状态|下一步)(?:\*\*)?[\s：:]+(.+)$")
LEGACY = "决定与理由　"
SET = "具名约定"
RETIRE = "取消约定"
KEY = re.compile(r"[a-zA-Z0-9\u3400-\u9fff][a-zA-Z0-9_\-\u3400-\u9fff]{0,31}")
NAMED = re.compile(r"(具名约定|取消约定) \[([^\]]+)\](?:　(.*))?")
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
REPO_EVIDENCE = "原目录依据　"
FINGERPRINTS = "依据指纹　"
GIT_FIELD = "Git 现场　"
OTHER_FIELDS = ("已完成　", "已核验　", "依据　", REPO_EVIDENCE, FINGERPRINTS, GIT_FIELD, "下一步　")
LINE_ESCAPES = {ord(char): f"\\u{ord(char):04x}" for char in ("\x85", "\u2028", "\u2029")}


def inline_json(value):
    """Readable JSON confined to one physical and Markdown-parser line."""
    return json.dumps(value, ensure_ascii=False).translate(LINE_ESCAPES)


def evidence_field(names):
    """Use the existing Markdown list for ordinary names and unambiguous JSON otherwise."""
    if any("`" in name or any(ord(char) in LINE_ESCAPES for char in name) for name in names):
        return "依据　" + inline_json(names)
    return "依据　" + "、".join(f"`{name}`" for name in names)


def evidence_names(value):
    if value.startswith("["):
        try:
            names = json.loads(value)
        except (ValueError, RecursionError):
            raise ValueError("依据的 JSON 文件名列表不完整。") from None
        if not isinstance(names, list) or not names or not all(isinstance(name, str) and name for name in names):
            raise ValueError("依据应列出一个或多个非空文件名。")
        if any(re.search(r"[\x00-\x1f\ud800-\udfff]", name) for name in names):
            raise ValueError("依据的文件名含有无效字符。")
        return names
    if value.startswith("`") or value.endswith("`"):
        if len(value) > 2 and value.startswith("`") and value.endswith("`"):
            names = value[1:-1].split("`、`")
            if all(names):
                return names
        raise ValueError("旧式反引号路径列表不完整。")
    return []  # A free-form handwritten reference is still available in the note.


def checkpoint_text(text):
    """Keep quoted logs, old decisions and Markdown examples inside the supplied field."""
    lines = text.strip().splitlines()
    if any(line.lstrip().startswith("#") or FENCE.match(line) or is_field_example(line)
           for line in lines[1:]):
        lines[1:] = ["> " + line if line else ">" for line in lines[1:]]
    return "\n".join(lines)


@dataclass(frozen=True)
class Decision:
    date: str
    action: str
    key: str | None
    text: str


@dataclass
class Decisions:
    active: dict[str, Decision]
    history: list[Decision]
    issues: list[str]

    def snapshot(self) -> dict[str, str] | None:
        if self.issues:
            return None
        return {key: event.text for key, event in self.active.items()}


def normalized_key(key):
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise ValueError("约定短键需为 1–32 个中英文、数字、下划线或短横线，首字使用中英文或数字。")
    return key.lower()


def one_line(text, required):
    if not isinstance(text, str) or any(ord(c) < 32 or c in "\x7f\x85\u2028\u2029" for c in text):
        raise ValueError("约定内容和取消理由各用一行，详细依据可以写入核验记录。")
    text = text.strip()
    if required and not text:
        raise ValueError("请写下这项约定当前完整的内容，替换时使用相同短键。")
    return text


def decision_line(note: str, key: str, text: str = "", *, retire: bool = False) -> str:
    """Return one human-editable checkpoint field. Reusing a key replaces its value."""
    key = normalized_key(key)
    text = one_line(text, required=not retire)
    if retire and key not in parse_decisions(note).active:
        raise ValueError(f"当前没有名为 [{key}] 的有效约定。可用 decisions 查看短键后再取消。")
    label = RETIRE if retire else SET
    return f"{label} [{key}]" + ("　" + text if text else "")


def fence_after(raw, fence):
    mark = FENCE.match(raw)
    if not mark:
        return fence
    if fence is None:
        return mark[1]
    if mark[1][0] == fence[0] and len(mark[1]) >= len(fence) and not raw[mark.end():].strip():
        return None
    return fence


def unclosed_handoff_fence(note):
    """Return the exact closing marker needed before appending a real checkpoint."""
    if "```" not in note and "~~~" not in note:
        return None
    fence = None
    for raw in note.removeprefix("\ufeff").splitlines():
        fence = fence_after(raw, fence)
    return fence


def handoff_lines(note: str):
    """Yield each line with its number and the opening line of its fence, if any."""
    fence = None
    opening_line = None
    for number, raw in enumerate(note.removeprefix("\ufeff").splitlines(), 1):
        block = opening_line
        fence = fence_after(raw, fence)
        if fence is not None and opening_line is None:
            block = opening_line = number
        elif fence is None:
            opening_line = None
        yield number, raw, block


@dataclass
class HandoffSection:
    # None identifies free-form notes without a checkpoint; "" identifies an undated header.
    date: str | None
    lines: list[tuple[str, int | None]]
    start_line: int = 1

    def prose(self):
        return (raw for raw, block in self.lines if block is None)

    def evidence(self, *, issues=None):
        entries = []
        for line in self.prose():
            if not line.startswith("依据　"):
                continue
            value = line.removeprefix("依据　").strip()
            try:
                entries.extend(evidence_names(value))
            except ValueError as exc:
                if issues is not None:
                    issues.append(f"  无法读取交接依据字段　{exc} 请核对 HANDOFF.md 并按实际文件重记。")
        return list(dict.fromkeys(entries))

    def display(self):
        lines = []
        visible = self.lines
        if self.date and len(visible) > 1 and CHECKPOINT_STAMP.fullmatch(visible[1][0]):
            visible = [visible[0], *visible[2:]]
        visible = [(raw, block) for raw, block in visible if block is not None or not raw.startswith((FINGERPRINTS, GIT_FIELD))]
        for block, group in groupby(visible, key=lambda item: item[1]):
            chunk = [raw for raw, _ in group]
            if block is not None and any(is_field_example(raw) for raw in chunk):
                lines.append("（交接字段示例见 HANDOFF.md。）")
            else:
                lines.extend(chunk)
        return "\n".join(lines).strip()


def is_field_example(raw):
    line = raw.strip()
    return (CHECKPOINT.fullmatch(line) or line in LEGACY_SECTIONS or SUMMARY_FIELD.match(line)
            or line.startswith((*OTHER_FIELDS, LEGACY, SET + " ", RETIRE + " ")))


def handoff_sections(note: str):
    """Yield actual checkpoints in file order, or the free-form note if there are none."""
    result = HandoffSection(None, [])
    recording = True
    for number, raw, block in handoff_lines(note):
        if block is None and raw.startswith("## "):
            heading = CHECKPOINT.fullmatch(raw)
            if heading:
                if result.date is not None:
                    yield result
                result = HandoffSection((heading[1] or "").strip(), [], number)
                recording = True
            elif result.date is not None and raw.strip() not in LEGACY_SECTIONS:
                recording = False
        if recording:
            result.lines.append((raw, block))
    yield result


def latest_handoff(note: str) -> HandoffSection:
    return deque(handoff_sections(note), maxlen=1)[0]


def _record_digest(request_id, text):
    normal = "\n".join(text.splitlines()).rstrip("\n")
    return sha256((request_id + "\n" + normal).encode("utf-8")).hexdigest()


def stamped_checkpoint(parts, request_id):
    record = "\n\n".join(parts)
    stamp = f"<!-- workspace-checkpoint:v1 {request_id} {_record_digest(request_id, record)} -->"
    return parts[0] + "\n" + stamp + record[len(parts[0]):]


def matching_stamp(section):
    """Return the verified marker for a single section without rescanning the journal."""
    if not section.date or len(section.lines) < 2:
        return None
    marker, fence = section.lines[1]
    stamp = CHECKPOINT_STAMP.fullmatch(marker)
    if not stamp or fence is not None:
        return None
    text = "\n".join([section.lines[0][0], *(raw for raw, _ in section.lines[2:])])
    return stamp if _record_digest(stamp[1], text) == stamp[2] else None


def stamp_issues(note):
    for section in handoff_sections(note):
        positions = [i for i, (text, fence) in enumerate(section.lines)
                     if fence is None and text.lstrip().startswith("<!-- workspace-checkpoint:")]
        if positions and (positions != [1] or not matching_stamp(section)):
            yield f"HANDOFF.md 第 {section.start_line} 行交接指纹不符，先比对原件再使用约定。"


def saved_checkpoint(note, request_id):
    """A replay matches only a complete, still-intact checkpoint generated by this CLI."""
    if request_id not in note:
        return None
    previous = None
    for section in handoff_sections(note):
        if len(section.lines) > 1 and request_id in section.lines[1][0]:
            stamp = matching_stamp(section)
            if stamp and stamp[1] == request_id:
                previous = section
    return previous


def log_text(note: str, *, find=None, limit=5):
    if limit < 1:
        raise ValueError("--limit 需要大于零的记录数。")
    if find is not None and not find.strip():
        raise ValueError("--find 后请写下要查找的字词。")
    query = re.compile(re.escape(find.strip()), re.IGNORECASE) if find is not None else None
    entries = deque(maxlen=min(limit, len(note) + 1))
    matches = 0
    for section in handoff_sections(note):
        display = section.display()
        if not display or (query and not query.search(display)):
            continue
        lines = display.splitlines()
        if section.date is not None:
            lines = lines[1:]
        excerpt = "\n".join(lines).strip()
        if len(excerpt) > 1400:
            complete = excerpt
            excerpt = complete[:1000] + "\n… 完整记录见 HANDOFF.md …\n" + complete[-250:]
            if query and not query.search(excerpt):
                hit = query.search(complete)
                if hit:
                    excerpt += "\n命中内容　" + complete[max(0, hit.start() - 40):hit.end() + 90]
        heading = "手写交接" if section.date is None else section.date or "未标日期的交接"
        entries.append(f"{heading}　HANDOFF.md 第 {section.start_line} 行\n{excerpt}")
        matches += 1
    if not matches:
        return "交接历史中没有找到匹配记录。" if query else "尚无交接记录。"
    heading = f"交接历史　共 {matches} 条{'匹配' if query else '记录'}，按写入顺序列出最近 {len(entries)} 条。"
    return "\n\n".join((heading, *reversed(entries)))


def parse_decisions(note: str) -> Decisions:
    """Project in file order, independent of clock ties or edits to timestamp order."""
    result = Decisions({}, [], list(stamp_issues(note)) if "<!-- workspace-checkpoint:" in note else [])
    date = None
    legacy = None

    def finish_legacy():
        nonlocal legacy
        if legacy is not None:
            description = "\n".join(legacy).strip()
            if description:
                result.history.append(Decision(date, "legacy", None, description))
            legacy = None

    for number, raw, in_example in handoff_lines(note):
        if in_example:
            if legacy is not None:
                legacy.append(raw)
            continue
        if raw.startswith("## "):
            finish_legacy()
            heading = CHECKPOINT.fullmatch(raw)
            if heading:
                date = (heading[1] or "").strip()
            elif raw.strip() not in LEGACY_SECTIONS:
                date = None
            continue
        if not date:
            continue
        if raw.startswith(LEGACY):
            finish_legacy()
            legacy = [raw[len(LEGACY):]]
        elif raw.startswith((SET + " ", RETIRE + " ")):
            finish_legacy()
            match = NAMED.fullmatch(raw)
            try:
                if not match:
                    raise ValueError("字段格式应为「具名约定 [短键]　内容」或「取消约定 [短键]　理由」。")
                key = normalized_key(match[2])
                retire = match[1] == RETIRE
                value = one_line(match[3] or "", required=not retire)
                if retire:
                    if key not in result.active:
                        raise ValueError(f"取消的 [{key}] 当时未生效。")
                    del result.active[key]
                    action = "retire"
                else:
                    action = "replace" if key in result.active else "set"
                event = Decision(date, action, key, value)
                if not retire:
                    result.active[key] = event
                result.history.append(event)
            except ValueError as exc:
                result.issues.append(f"HANDOFF.md 第 {number} 行（{date}）　{exc}")
        elif raw.startswith(OTHER_FIELDS):
            finish_legacy()
        elif legacy is not None:
            legacy.append(raw)
    finish_legacy()
    return result


def compact(text, limit=120):
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit - 1] + "…"


def render_decisions(note: str, *, full: bool = False) -> str:
    """A short projection for resume or a complete dated audit for decisions."""
    return render_decision_state(parse_decisions(note), full=full)


def render_decision_state(state: Decisions, *, full: bool = False) -> str:
    if not state.history and not state.issues:
        return "尚无已登记的约定或历史判断。手写说明仍可在 HANDOFF.md 查阅。" if full else ""
    lines = ["当前有效约定" if not state.issues else "约定记录有缺口，以下内容待核对"]
    for key, event in state.active.items():
        lines.append(f"  [{key}] {event.text if full else compact(event.text)}")
    if not state.active:
        lines.append("  尚无生效的具名约定。")
    if full:
        lines.extend(("", "按交接顺序的全部记录"))
        labels = {"set": "登记", "replace": "替换", "retire": "取消", "legacy": "未具名历史判断（有效性未标注）"}
        for event in state.history:
            key = f" [{event.key}]" if event.key is not None else ""
            lines.append(f"  {event.date}　{labels[event.action]}{key}　{event.text}".rstrip())
    else:
        past = [e for e in state.history if e.action == "legacy"]
        if past:
            last = past[-1]
            lines.append(f"最近一次未具名历史判断（有效性未标注）　{last.date}　{compact(last.text)}")
        lines.append("完整约定与变更记录可用 decisions 查看。")
    if state.issues:
        lines.append("待核对的约定字段")
        lines.extend("  " + message for message in (state.issues if full else state.issues[:1]))
        if not full and len(state.issues) > 1:
            lines.append(f"  共 {len(state.issues)} 处，详见 decisions。")
    return "\n".join(lines)
