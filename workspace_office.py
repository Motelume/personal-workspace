"""Bounded, local OOXML inspection. No Office runtime, extraction or external resolution."""
from dataclasses import dataclass, field
from decimal import Decimal
import io
import posixpath
from pathlib import Path
import re
from urllib.parse import unquote
from xml.parsers import expat
import zipfile
import zlib


# Canonical main part, root element and content type for each supported package.
FORMATS = {
    ".docx": ("Word", "word/document.xml", "document", "wordprocessingml.document"),
    ".xlsx": ("Excel", "xl/workbook.xml", "workbook", "spreadsheetml.sheet"),
    ".pptx": ("PowerPoint", "ppt/presentation.xml", "presentation", "presentationml.presentation"),
}
LEGACY = {".doc": "Word", ".xls": "Excel", ".ppt": "PowerPoint"}
MACROS = {".docm": "Word", ".xlsm": "Excel", ".pptm": "PowerPoint"}
IDENTITY = "Office 身份字段待复核"
INVALID = "Office 文件损坏或结构不符"
LIMIT = "Office 解包或解析超限"
OPAQUE = "Office 含未核验的部件"
MISSING = "Office 引用的内部部件缺失"
LOCKED = "Office 加密或复合二进制"
MACRO = "Office 含宏或启用宏"
OLD = "旧版 Office 二进制格式"
ADVICE = {
    IDENTITY: "核对作者、最后修改者、单位及批注或修订署名。在发布副本清理身份字段后复查。",
    INVALID: "核对扩展名、文件完整性与内部关系。用原应用另存标准文档后复查。",
    LIMIT: "拆分文档或另备精简的发布副本后复查。",
    OPAQUE: "单独核对提示的部件。在发布副本移除未核验内容或导出可核验文本后复查。",
    MISSING: "请在原应用核对批注、链接和嵌入对象，用发布副本重新保存后复查。",
    LOCKED: "请在本机核对原件，另备可读取的脱敏副本后复查。",
    MACRO: "单独复核宏和嵌入内容，另存不含宏的标准发布副本后复查。",
    OLD: "请在本机转换为标准的 docx、xlsx 或 pptx 副本后复查。",
}
MAX_PART = 8 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
MAX_ENTRIES = 1024
MAX_EVENTS = 300_000
MAX_FINDINGS = 10
FIELDS = {"creator": "作者", "lastModifiedBy": "最后修改者", "Company": "单位", "Manager": "经理",
          "author": "批注作者", "lastPrintedBy": "打印者"}
AREAS = frozenset(FIELDS.values()) | {
    "文档结构", "文档属性", "内部路径", "批注", "人员信息", "链接或关系", "其他 XML",
    "Word 正文", "Word 修订", "Word 页眉页脚", "Word 脚注或尾注", "Word 隐藏文字",
    "Excel 工作簿", "Excel 工作表", "Excel 公式", "Excel 共享字符串",
    "PowerPoint 幻灯片", "PowerPoint 隐藏幻灯片", "PowerPoint 演讲者备注",
    "预览缩略图", "WMF 预览缩略图", "媒体文件", "嵌入对象", "打印机设置", "其他二进制部件", "宏",
}
LABELS = set(LEGACY.values())
LOCATION = re.compile(r"(?:段落 [1-9]\d{0,5}|共享项 [1-9]\d{0,5}|(?:部件|页) [1-9]\d{0,5}"
                      r"(?: · [A-Z]{1,3}[1-9]\d{0,6})?)?", re.ASCII)
ESCAPE = re.compile(r"_x([0-9a-fA-F]{4})_")


def suffix(path):
    ext = Path(path).suffix.lower()
    return ext if ext in FORMATS or ext in LEGACY or ext in MACROS else ""


def area_for(name):
    if name.endswith(".rels"):
        return "链接或关系"
    if name.startswith("docprops/"):
        return "文档属性"
    if "comment" in name:
        return "批注"
    if name.startswith(("word/people", "xl/persons/", "ppt/authors")):
        return "人员信息"
    if name.startswith(("word/header", "word/footer")):
        return "Word 页眉页脚"
    if name.startswith(("word/footnotes", "word/endnotes")):
        return "Word 脚注或尾注"
    if name.startswith("xl/worksheets/"):
        return "Excel 工作表"
    if name.startswith("ppt/slides/"):
        return "PowerPoint 幻灯片"
    if name.startswith("ppt/notesslides/"):
        return "PowerPoint 演讲者备注"
    return {"word/document.xml": "Word 正文", "xl/workbook.xml": "Excel 工作簿",
            "xl/sharedstrings.xml": "Excel 共享字符串"}.get(name, "其他 XML")


def binary_area(name):
    if name.startswith("docprops/thumbnail."):
        return "WMF 预览缩略图" if name.endswith(".wmf") else "预览缩略图"
    if "/media/" in name:
        return "媒体文件"
    if "/embeddings/" in name or "/activex/" in name:
        return "嵌入对象"
    if "/printersettings/" in name:
        return "打印机设置"
    return "其他二进制部件"


def reject(*_):
    raise ValueError()


def local(tag):
    return tag.rpartition("}")[2]


@dataclass(slots=True)
class Element:
    tag: str
    area: str
    loc: str
    attrs: dict
    text: list = field(default_factory=list)


def views(runs):
    """Keep field instructions, accepted edits and the pre-edit text separate."""
    if len(runs) < 2:
        return
    for field in (False, True):
        parts = [(s, change) for s, change, instruction in runs if instruction == field]
        if len(parts) < 2:
            continue
        yield "".join(s for s, change in parts if change != "del")
        if any(change for _, change in parts):
            yield "".join(s for s, change in parts if change != "ins")


class Inspection:
    def __init__(self, ext, reason):
        self.label, self.main, self.root, self.kind = FORMATS[ext]
        self.reason = reason
        self.found = {}
        self.events = MAX_EVENTS
        self.required = set()
        self.targets = set()
        self.safe = set()

    def add(self, rule, area="文档结构", location=""):
        # Keep one example per rule/area. Never store XML text, filenames or sheet names.
        self.found.setdefault((rule, area), location)

    def check(self, value, area, location=""):
        if not value or value.isspace() or value in self.safe:
            return
        rule = self.reason(value)
        if not rule and "_x" in value:
            # VML IDs such as _x0000_t202 are labels, not embedded NULs.
            decoded = ESCAPE.sub(lambda m: chr(int(m[1], 16)) if int(m[1], 16) else m[0], value)
            if decoded != value:
                rule = self.reason(decoded)
        if rule:
            self.add(rule, area, location)
        elif len(value) <= 100 and len(self.safe) < 4096:
            self.safe.add(value)

    def results(self):
        # Surface text hits before identity fields, but reserve space for incomplete checks.
        groups = [[], [], []]
        for (rule, area), location in self.found.items():
            rank = 1 if rule == IDENTITY else 2 if rule in ADVICE else 0
            groups[rank].append((rule, area, location))
        result = []
        for i, group in enumerate(groups):
            reserve = sum(bool(g) for g in groups[i+1:])
            result.extend(group[:MAX_FINDINGS - len(result) - reserve])
        return result

    def structure(self, name, qname, attrs, depth):
        namespace, _, tag = qname.rpartition("}")
        if depth == 1:
            ns = self.kind.partition(".")[0]
            if (name == self.main and tag == self.root and namespace in (
                    f"http://schemas.openxmlformats.org/{ns}/2006/main", f"http://purl.oclc.org/ooxml/{ns}/main")):
                self.required.add(name)
            if (name, tag, namespace) in (
                    ("[Content_Types].xml", "Types", "http://schemas.openxmlformats.org/package/2006/content-types"),
                    ("_rels/.rels", "Relationships", "http://schemas.openxmlformats.org/package/2006/relationships")):
                self.required.add(name)
        if name == "[Content_Types].xml" and depth == 2:
            mime = attrs.get("ContentType", "")
            if "macroenabled" in mime.lower() or "vbaproject" in mime.lower():
                self.add(MACRO, "宏")
            if tag == "Override" and attrs.get("PartName") == "/" + self.main:
                if mime != "application/vnd.openxmlformats-officedocument." + self.kind + ".main+xml":
                    reject()
                self.required.add("mime")
        if name.endswith(".rels") and tag == "Relationship":
            target = attrs.get("Target", "")
            if not target:
                reject()
            if attrs.get("TargetMode", "Internal") == "External":
                return  # Attribute already scanned. Never follow a link.
            if name == "_rels/.rels" and attrs.get("Type", "") in (
                    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument",
                    "http://purl.oclc.org/ooxml/officeDocument/relationships/officeDocument"):
                if depth != 2 or "origin" in self.required or target.lstrip("/") != self.main:
                    reject()
                self.required.add("origin")
            # Internal targets are relative to the owning part, not its .rels file.
            base = posixpath.dirname(posixpath.dirname(name))
            path = unquote(target.split("#", 1)[0])
            if path:
                self.targets.add(posixpath.normpath(posixpath.join(base, path)).lstrip("/"))

    def parse(self, name, raw):
        part = name.lower()
        default = area_for(part)
        number = re.search(r"/(?:sheet|slide|notesslide)([1-9][0-9]{0,5})\.xml$", part)
        position = (("部件 " if part.startswith("xl/") else "页 ") + number[1]) if number else ""
        stack, groups = [], []
        counts = {"p": 0, "si": 0}
        is_word = part.startswith("word/")

        def start(qname, attributes):
            nonlocal default
            self.events -= 1 + len(attributes)
            if self.events < 0 or len(stack) >= 128:
                raise OverflowError()
            tag = local(qname)
            attrs = {local(k): v for k, v in attributes.items()}
            if not stack and default == "PowerPoint 幻灯片" and attrs.get("show") in ("0", "false", "off"):
                default = "PowerPoint 隐藏幻灯片"
            area, loc = (stack[-1].area, stack[-1].loc) if stack else (default, position)
            if is_word and tag in ("del", "ins", "delText", "moveFrom", "moveTo", "delInstrText"):
                area = "Word 修订"
            if is_word and tag in ("vanish", "webHidden"):
                for frame in reversed(stack):
                    if frame.tag == "r":
                        frame.area = "Word 隐藏文字"
                        break
            if part.startswith("xl/") and tag in ("f", "formula", "formula1", "formula2", "definedName"):
                area = "Excel 公式"
            if tag in counts:
                counts[tag] += 1
                if tag == "p" and is_word:
                    loc = "段落 " + str(counts[tag])
                elif tag == "si":
                    loc = "共享项 " + str(counts[tag])
            if tag == "c" and default == "Excel 工作表" and position:
                if re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]{0,6}", attrs.get("r", "")):
                    loc = position + " · " + attrs["r"]
            if tag in FIELDS:
                area = FIELDS[tag]
            for key, value in attributes.items():
                field = local(key)
                self.check(value, area, loc)
                if value.strip() and (field in ("author", "initials", "userId", "lastModifiedBy")
                                      or tag in ("person", "cmAuthor", "author") and field in ("name", "displayName", "email")):
                    self.add(IDENTITY, area if area != "其他 XML" else "人员信息", loc)
            if tag in ("binData", "binaryData", "oleObject", "OLEObject"):
                self.add(OPAQUE, "嵌入对象")
            self.structure(name, qname, attrs, len(stack) + 1)
            stack.append(Element(tag, area, loc, attrs))
            if tag in ("p", "si", "is", "comment"):
                groups.append((len(stack), []))

        def data(text):
            if stack:
                stack[-1].text.append(text)

        def end(_):
            current = stack.pop()
            area, loc, tag = current.area, current.loc, current.tag
            value = "".join(current.text)
            if tag in FIELDS and value.strip():
                self.add(IDENTITY, area, loc)
            self.check(value, area, loc)
            if stack and value:
                parent = stack[-1]
                if parent.tag == "property" and "name" in parent.attrs:
                    self.check(parent.attrs["name"] + "=" + value, area, loc)
                if (tag == "v" and parent.tag == "c" and parent.attrs.get("t", "n") == "n"
                        and len(value) <= 40 and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[Ee][+-]?[0-9]{1,3}", value)):
                    number = Decimal(value)
                    if number.adjusted() in (10, 12) and number == number.to_integral_value():
                        self.check(str(int(number)), area, loc)
            if groups:
                depth, runs = groups[-1]
                if depth > len(stack):
                    groups.pop()
                    for text in views(runs):
                        self.check(text, area, loc)
                elif tag in ("t", "instrText", "delText", "delInstrText", "tab", "br", "cr"):
                    change = ""
                    if is_word:
                        if tag in ("delText", "delInstrText") or any(f.tag in ("del", "moveFrom") for f in stack):
                            change = "del"
                        elif any(f.tag in ("ins", "moveTo") for f in stack):
                            change = "ins"
                    runs.append((" " if tag in ("tab", "br", "cr") else value, change,
                                 tag in ("instrText", "delInstrText")))

        parser = expat.ParserCreate(namespace_separator="}")
        parser.StartDoctypeDeclHandler = parser.ExternalEntityRefHandler = reject
        parser.StartElementHandler, parser.EndElementHandler = start, end
        parser.CharacterDataHandler = data
        parser.CommentHandler = lambda s: self.check(s, default, position)
        parser.ProcessingInstructionHandler = lambda k, v: self.check(k + " " + v, default, position)
        parser.Parse(raw, True)

    def read(self, data, parts=None):
        if not data.startswith(b"PK\x03\x04") or data[-22:-18] != b"PK\x05\x06":
            reject()
        # Check the declared count before allocating the central directory.
        if int.from_bytes(data[-12:-10], "little") > MAX_ENTRIES:
            raise OverflowError()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            items = archive.infolist()
            if len(items) > MAX_ENTRIES or sum(i.file_size for i in items) > MAX_TOTAL:
                raise OverflowError()
            seen = set()
            for item in items:
                name = item.filename
                key = unquote(name).casefold()
                if (item.orig_filename != name or key in seen or "\\" in key or not key.isprintable()
                        or any(p in ("", ".", "..") for p in key.removesuffix("/").split("/"))
                        or item.comment or archive.comment):
                    reject()
                seen.add(key)
                if item.file_size > MAX_PART:
                    raise OverflowError()
                if item.flag_bits & 1:
                    self.add(LOCKED)
                    return
                if item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    reject()
                self.check(name, "内部路径")
                if item.is_dir():
                    if item.file_size:
                        reject()
                    continue
                xml = key.endswith((".xml", ".rels", ".vml"))
                if xml or parts is not None:
                    # When building a copy, verify CRC even for parts scheduled for removal.
                    with archive.open(item) as source:
                        raw = source.read(item.file_size + 1)
                    if len(raw) != item.file_size:
                        reject()
                    if parts is not None:
                        parts[name] = raw
                if "vbaproject" in key:
                    self.add(MACRO, "宏")
                elif xml:
                    self.parse(name, raw)
                else:
                    self.add(OPAQUE, binary_area(key))
            if self.required != {"_rels/.rels", "[Content_Types].xml", self.main, "mime", "origin"}:
                reject()
            if not self.targets.issubset(archive.namelist()):
                self.add(MISSING, "链接或关系")


def inspect_package(data, ext, reason, parts=None):
    check = Inspection(ext, reason)
    if data.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        check.add(LOCKED)
    else:
        try:
            check.read(data, parts)
        except OverflowError:
            check.add(LIMIT)
        except (expat.ExpatError, zipfile.BadZipFile, zlib.error, ValueError,
                RuntimeError, OSError, LookupError, EOFError):
            check.add(INVALID)
    return check


def inspect_office(data, ext, reason):
    if ext in LEGACY:
        return LEGACY[ext], [(OLD, "文档结构", "")]
    if ext in MACROS:
        return MACROS[ext], [(MACRO, "宏", "")]
    check = inspect_package(data, ext, reason)
    return check.label, check.results()
