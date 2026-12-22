"""Create checked Office copies outside the source tree. Never edit originals or Git."""
from collections import defaultdict
import hashlib
import io
import os
from pathlib import Path
import posixpath
import re
import tempfile
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from xml.parsers import expat
import zipfile

from workspace_common import workspace_lock
import workspace_office as office
from workspace_privacy import Blocked, MAX_BYTES
from workspace_runtime import data_file


OO = "http://schemas.openxmlformats.org/"
PKG = OO + "package/2006/"
REL = OO + "officeDocument/2006/relationships"
STRICT = "http://purl.oclc.org/ooxml/"
RIDS = {REL + "}", STRICT + "officeDocument/relationships}"}
CORE = {"http://purl.org/dc/elements/1.1/}creator": "作者",
        PKG + "metadata/core-properties}lastModifiedBy": "最后修改者"}
APP = {ns + "}" + tag: office.FIELDS[tag]
       for ns in (OO + "officeDocument/2006/extended-properties", STRICT + "officeDocument/extendedProperties")
       for tag in ("Company", "Manager")}
WORD = {OO + "wordprocessingml/2006/main", STRICT + "wordprocessingml/main"}
SHEET = {OO + "spreadsheetml/2006/main", STRICT + "spreadsheetml/main"}
SLIDE = {OO + "presentationml/2006/main", STRICT + "presentationml/main"}
ANCHORS = {"commentRangeStart", "commentRangeEnd", "commentReference"}
VT = "{urn:schemas-microsoft-com:vml}"
XT = "{urn:schemas-microsoft-com:office:excel}"
CT = PKG + "content-types}"
REL_TAG = PKG + "relationships}Relationship"
SIGNATURE = "文档带有数字签名，改写会破坏签名。"
UNSAFE = "批注、绘图或部件引用无法安全分离。"
COPY_DIR = "office-copies"


def refuse(message):
    raise Blocked(message, "Office 无法安全生成副本")


def remove_nodes(raw, match):
    """Cut only approved leaf elements. Keep namespace prefixes and surrounding bytes intact."""
    parser = expat.ParserCreate(namespace_separator="}")
    parser.StartDoctypeDeclHandler = parser.ExternalEntityRefHandler = office.reject
    chunks = []
    depth = cursor = 0
    start = None

    def enter(tag, attrs):
        nonlocal start, depth
        depth += 1
        if start is not None:
            refuse(UNSAFE)
        if match(tag, attrs, depth):
            if b"\x00" in raw[:16]:
                refuse("需编辑的部件编码暂不支持。")
            start = parser.CurrentByteIndex

    def leave(_):
        nonlocal cursor, start, depth
        depth -= 1
        if start is None:
            return
        end = parser.CurrentByteIndex
        # Expat points after an empty element, otherwise at the closing tag.
        if raw[end-2:end] != b"/>":
            if raw[end:end+2] != b"</":
                refuse(UNSAFE)
            end = raw.index(b">", end) + 1
        chunks.append(raw[cursor:start])
        cursor, start = end, None

    parser.StartElementHandler, parser.EndElementHandler = enter, leave
    parser.Parse(raw, True)
    return b"".join(chunks + [raw[cursor:]]) if chunks else raw


def note_drawing(raw):
    """Excel can store comments and controls together. Never drop a mixed drawing."""
    root = ET.fromstring(raw)
    shapes = root.findall(VT + "shape")
    allowed = {VT + "shape", VT + "shapetype", "{urn:schemas-microsoft-com:office:office}shapelayout"}
    if not shapes or any(e.tag not in allowed for e in root):
        return False
    for shape in shapes:
        clients = shape.findall(XT + "ClientData")
        if len(clients) != 1 or clients[0].get("ObjectType") != "Note":
            return False
    return not any(e.tag in (VT + "imagedata", VT + "group", VT + "shape") for shape in shapes for e in shape)


def relationship_owner(path):
    if path == "_rels/.rels":
        return ""
    directory, leaf = posixpath.split(path)
    if posixpath.basename(directory) != "_rels":
        refuse(UNSAFE)
    return posixpath.join(posixpath.dirname(directory), leaf[:-5])


def classify(name, ext):
    if re.fullmatch(r"docProps/thumbnail\.(?:wmf|emf|jpe?g|png)", name, re.I):
        return "thumbnail", "预览缩略图"
    if ext == ".docx" and name == "word/comments.xml":
        return "comments", "Word 批注"
    if ext == ".xlsx" and re.fullmatch(r"xl/(?:comments/comment|comments)[0-9]+\.xml", name):
        return "comments", "Excel 批注"
    if ext == ".pptx":
        if re.fullmatch(r"ppt/comments/comment[0-9]+\.xml", name):
            return "comments", "PowerPoint 批注"
        if name == "ppt/commentAuthors.xml":
            return "commentAuthors", "批注作者"
        if re.fullmatch(r"ppt/printerSettings/printerSettings[0-9]+\.bin", name):
            return "printerSettings", "本机打印设置"


class Plan:
    def __init__(self, parts, ext):
        self.parts, self.ext = parts, ext
        self.changes = set()
        self.remove = {}
        self.refs = defaultdict(dict)
        self.word_ids = set()
        for name, raw in parts.items():
            lower = name.lower()
            if lower.startswith("_xmlsignatures/") or lower.endswith("origin.sigs"):
                refuse(SIGNATURE)
            action = classify(name, ext)
            if action:
                kind, label = action
                self.remove[name] = kind
                self.changes.add(label)
                if kind in ("comments", "commentAuthors"):
                    tree = ET.fromstring(raw)
                    ns, tag = {".docx": (WORD, "comments"), ".xlsx": (SHEET, "comments"),
                               ".pptx": (SLIDE, "cmAuthorLst" if kind == "commentAuthors" else "cmLst")}[ext]
                    if tree.tag not in {"{" + n + "}" + tag for n in ns}:
                        refuse(UNSAFE)
                    if name == "word/comments.xml":
                        for node in tree:
                            if node.tag in {"{" + n + "}comment" for n in WORD}:
                                self.word_ids.add(node.get(node.tag.rpartition("}")[0] + "}id"))
            elif (not lower.endswith(".rels") and re.search(
                    r"^(?:word/(?:comments|people)|xl/(?:threadedcomments|persons|comments)|ppt/(?:comments|authors))", lower)):
                refuse("包含现代批注、人员索引或未支持的批注结构。")
        self.relationships()
        self.content_types()

    def relationships(self):
        links = {}
        pending = []
        note_owners = set()
        for name, raw in self.parts.items():
            if not name.endswith(".rels"):
                continue
            owner = relationship_owner(name)
            if owner in self.remove:
                self.remove[name] = "owned"
                continue
            if owner and owner not in self.parts:
                refuse(UNSAFE)
            ids = set()
            for rel in ET.fromstring(raw):
                if rel.tag != "{" + REL_TAG:
                    refuse(UNSAFE)
                kind = rel.get("Type", "")
                if "digital-signature" in kind.lower():
                    refuse(SIGNATURE)
                rid = rel.get("Id")
                if not rid or rid in ids:
                    refuse(UNSAFE)
                ids.add(rid)
                if rel.get("TargetMode") == "External":
                    continue
                target = unquote(rel.get("Target", "").partition("#")[0])
                path = posixpath.normpath(posixpath.join(posixpath.dirname(owner), target)).lstrip("/")
                if self.remove.get(path) == "comments":
                    note_owners.add(owner)
                if self.ext == ".xlsx" and path.lower().endswith(".vml"):
                    pending.append((path, owner))
                links[name, rid] = (path, owner, kind)
        for path, owner in pending:
            if (owner in note_owners and re.fullmatch(r"xl/worksheets/sheet[0-9]+\.xml", owner)
                    and path.startswith("xl/drawings/")):
                if not note_drawing(self.parts[path]):
                    refuse("Excel 批注与控件或其他图形共用绘图部件。")
                self.remove[path] = "vmlDrawing"
        for name in self.parts:
            if name.endswith(".rels") and relationship_owner(name) in self.remove and name not in self.remove:
                refuse(UNSAFE)
        sheets = r"xl/worksheets/sheet[0-9]+\.xml"
        presentation = r"ppt/presentation\.xml"
        owner_pattern = {"thumbnail": "", "printerSettings": presentation,
                         "commentAuthors": presentation, "vmlDrawing": sheets,
                         "comments": {".docx": r"word/document\.xml", ".xlsx": sheets,
                                      ".pptx": r"ppt/slides/slide[0-9]+\.xml"}[self.ext]}
        linked = set()
        for (_, rid), (path, owner, kind) in links.items():
            if path not in self.remove:
                continue
            expected = self.remove[path]
            allowed = {REL + "/" + expected, STRICT + "officeDocument/relationships/" + expected}
            if expected == "thumbnail":
                allowed = {PKG + "relationships/metadata/thumbnail"}
            if (kind not in allowed or path in linked or expected not in owner_pattern
                    or not re.fullmatch(owner_pattern[expected], owner)):
                refuse(UNSAFE)
            linked.add(path)
            self.refs[owner][rid] = expected
        if any(path not in linked and k != "owned" for path, k in self.remove.items()):
            refuse("待清理的部件缺少可验证的归属关系。")

    def content_types(self):
        retained = {n.rpartition(".")[2].lower() for n in self.parts if n not in self.remove}
        obsolete = {n.rpartition(".")[2].lower() for n in self.remove} - retained

        def drop(tag, attrs, depth):
            if "digital-signature" in attrs.get("ContentType", "").lower():
                refuse(SIGNATURE)
            if depth != 2:
                return False
            if tag == CT + "Override":
                return unquote(attrs.get("PartName", "")).lstrip("/") in self.remove
            return tag == CT + "Default" and attrs.get("Extension", "").lower() in obsolete

        name = "[Content_Types].xml"
        self.parts[name] = remove_nodes(self.parts[name], drop)

    def edit(self, name, raw):
        if name.endswith(".rels"):
            refs = self.refs.get(relationship_owner(name), {})
            if not refs:
                return raw
            return remove_nodes(raw, lambda tag, attrs, depth: (
                depth == 2 and tag == REL_TAG and attrs.get("Id") in refs))
        fields = {"docProps/core.xml": CORE, "docProps/app.xml": APP}.get(name, {})
        if fields:
            populated = {e.tag[1:] for e in ET.fromstring(raw) if (e.text or "").strip()}
            fields = {k: v for k, v in fields.items() if k in populated}
        refs = self.refs.get(name, {})
        word = self.ext == ".docx" and name.startswith("word/") and name.endswith(".xml")
        if not (fields or refs or word):
            return raw
        drawings = {rid for rid, kind in refs.items() if kind == "vmlDrawing"}

        def drop(tag, attrs, depth):
            ns, _, local = tag.rpartition("}")
            if depth == 2 and tag in fields:
                self.changes.add(fields[tag])
                return True
            if word and ns in WORD and local in ANCHORS:
                aid = attrs.get(ns + "}id")
                if not aid or aid not in self.word_ids:
                    refuse("Word 批注锚点没有对应的批注。")
                return True
            for key, rid in attrs.items():
                if key.rpartition("}")[0] + "}" in RIDS and rid in refs:
                    if ns in SHEET and local == "legacyDrawing" and rid in drawings:
                        drawings.remove(rid)
                        return True
                    refuse(UNSAFE)
            return False

        edited = remove_nodes(raw, drop)
        if drawings:
            refuse(UNSAFE)
        return edited

    def build(self):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            for name, raw in self.parts.items():
                if name not in self.remove:
                    # Fixed ZIP timestamps, no original extra fields, and no duplicate old members.
                    archive.writestr(zipfile.ZipInfo(name), self.edit(name, raw), zipfile.ZIP_DEFLATED)
        return output.getvalue()


def prepare(raw, ext, rules):
    if ext not in office.FORMATS:
        refuse("仅支持 .docx、.xlsx、.pptx。")
    if len(raw) > MAX_BYTES:
        raise Blocked("指定文件超过单对象检查上限。", "对象超过 8 MiB")
    parts = {}
    inspection = office.inspect_package(raw, ext, rules.reason, parts)
    # The displayed findings are capped. Inspect the full set before any transformation.
    for rule, _ in inspection.found:
        if rule in (office.LIMIT, office.INVALID, office.LOCKED, office.MACRO, office.MISSING):
            raise Blocked("源文档未通过结构核验。", rule)
    try:
        plan = Plan(parts, ext)
        candidate = plan.build()
    except Blocked:
        raise
    except (ValueError, LookupError, expat.ExpatError, ET.ParseError, OSError, RuntimeError):
        refuse(UNSAFE)
    changes = "、".join(sorted(plan.changes))
    # The exact same content gate as a push. Never persist a partial fix.
    try:
        rules.content(candidate, "候选副本复查未通过，未保存。", format_hint="release" + ext)
    except Blocked as exc:
        exc.copy_review = True
        raise
    return candidate, changes


def save_copy(root, candidate, ext, check_source):
    digest = hashlib.sha256(candidate).hexdigest()
    relative = COPY_DIR + "/" + digest + ext
    with workspace_lock(root, wait=2):
        check_source()
        dest = data_file(root, relative, True)
        dest.parent.mkdir(exist_ok=True)
        if dest.exists():
            if (not dest.is_file() or dest.stat().st_nlink != 1 or dest.stat().st_size != len(candidate)
                    or dest.read_bytes() != candidate):
                refuse("目标已存在且内容或文件类型异常，未覆盖。")
            return relative, "复用"
        out = tempfile.NamedTemporaryFile(dir=dest.parent, prefix=".writing-", delete=False)
        tmp = Path(out.name)
        try:
            with out:
                out.write(candidate)
                out.flush()
                os.fsync(out.fileno())
            if tmp.read_bytes() != candidate or tmp.stat().st_nlink != 1:
                refuse("写入校验失败。")
            check_source()
            if data_file(root, relative) != dest:
                refuse("保存目录发生变化。")
            if os.name == "nt":
                tmp.rename(dest)  # Windows refuses to replace an existing file.
            else:
                os.link(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    return relative, "生成"
