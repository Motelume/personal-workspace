"""Checked copies, isolated workspace and synthetic OOXML fixtures only."""
import io
import os
import unittest
from unittest.mock import patch
import zipfile

from test_office_privacy import package, MAIL, URI
from test_ws2_runtime import Sandbox
from workspace_privacy import Blocked, Policy
import workspace_sanitize as clean

PKG = URI + "package/2006/"
OFFICE = URI + "officeDocument/2006/"
REL = OFFICE + "relationships"
W = URI + "wordprocessingml/2006/main"
X = URI + "spreadsheetml/2006/main"
P = URI + "presentationml/2006/main"
CORE = (f'<coreProperties xmlns="{PKG}metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/">'
        f'<dc:creator>{MAIL}</dc:creator><lastModifiedBy>FixtureName</lastModifiedBy>'
        '<dc:title>Public title</dc:title></coreProperties>')


def rels(*links):
    rows = []
    for rid, kind, target in links:
        base = PKG + "relationships/metadata" if kind == "thumbnail" else REL
        rows.append(f'<Relationship Id="{rid}" Type="{base}/{kind}" Target="{target}"/>')
    return f'<Relationships xmlns="{PKG}relationships">' + "".join(rows) + "</Relationships>"


def document(text="Public text", extra=None):
    parts = {"docProps/core.xml": CORE, "docProps/thumbnail.wmf": b"unverified",
             "_rels/.rels": rels(("r1", "officeDocument", "word/document.xml"),
                                 ("r2", "thumbnail", "docProps/thumbnail.wmf")),
             "docProps/app.xml": f'<Properties xmlns="{OFFICE}extended-properties"><Company>FixtureOrg</Company>'
                                 '<Manager>FixtureName</Manager></Properties>'}
    return package(body="<p><r><t>" + text + "</t></r></p>", parts=parts | (extra or {}))


def unzip(data):
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


class Build(unittest.TestCase):
    def test_identity_thumbnail_and_unchanged_body(self):
        src = document()
        raw, actions = clean.prepare(src, ".docx", Policy())
        parts = unzip(raw)
        self.assertEqual(unzip(src)["word/document.xml"], parts["word/document.xml"])
        for label in ("作者", "最后修改者", "单位", "经理", "缩略图"):
            self.assertIn(label, actions)
        self.assertIn(b"Public title", parts["docProps/core.xml"])
        for hidden in (MAIL, "FixtureName", "FixtureOrg", "thumbnail"):
            self.assertNotIn(hidden.encode(), b"".join(parts.values()))
        self.assertNotIn("docProps/thumbnail.wmf", parts)
        self.assertEqual(raw, clean.prepare(src, ".docx", Policy())[0])
        self.assertFalse(clean.prepare(raw, ".docx", Policy())[1])

    def test_word_comment_ranges_and_namespace_prefixes(self):
        markers = ['<w:commentRangeStart w:id="3"/>', '<w:commentRangeEnd w:id="3"/>',
                   '<w:commentReference w:id="3"></w:commentReference>']
        main = (f'<w:document xmlns:w="{W}" xmlns:mc="urn:compat" xmlns:w14="urn:feature" mc:Ignorable="w14">'
                '<w:p>' + markers[0] + '<w:r><w:t>unchanged</w:t></w:r>' + markers[1] +
                '<w:r>' + markers[2] + '</w:r></w:p></w:document>')
        parts = {"word/document.xml": main,
                 "word/comments.xml": f'<w:comments xmlns:w="{W}"><w:comment w:id="3" w:author="FixtureName">'
                                      f'<w:p><w:r><w:t>{MAIL}</w:t></w:r></w:p></w:comment></w:comments>',
                 "word/_rels/document.xml.rels": rels(("r1", "comments", "comments.xml"))}
        raw, info = clean.prepare(package(parts=parts), ".docx", Policy())
        result = unzip(raw)
        for marker in markers:
            main = main.replace(marker, "")
        self.assertEqual(main.encode(), result["word/document.xml"])
        self.assertNotIn("word/comments.xml", result)
        self.assertNotIn(b"comments", result["word/_rels/document.xml.rels"])
        self.assertIn("Word 批注", info)

    def test_excel_note_only_drawing_and_mixed_controls(self):
        drawing = '<legacyDrawing r:id="r2"/>'
        sheet = (f'<worksheet xmlns="{X}" xmlns:r="{REL}"><sheetData><row hidden="1"><c r="B4">'
                 '<f>SUM(1,2)</f><v>3</v></c></row></sheetData>' + drawing + '</worksheet>')
        shape = '<v:shape><x:ClientData ObjectType="Note"/></v:shape>'
        vml = ('<xml xmlns:v="urn:schemas-microsoft-com:vml" xmlns:x="urn:schemas-microsoft-com:office:excel">'
               + shape + '</xml>')
        parts = {"xl/worksheets/sheet1.xml": sheet, "xl/drawings/vmlDrawing1.vml": vml,
                 "xl/comments1.xml": f'<comments xmlns="{X}"><authors><author>FixtureName</author></authors></comments>',
                 "xl/worksheets/_rels/sheet1.xml.rels": rels(("r1", "comments", "../comments1.xml"),
                                                             ("r2", "vmlDrawing", "../drawings/vmlDrawing1.vml"))}
        raw, _ = clean.prepare(package("xlsx", parts=parts), ".xlsx", Policy())
        result = unzip(raw)
        self.assertEqual(sheet.replace(drawing, "").encode(), result["xl/worksheets/sheet1.xml"])
        self.assertNotIn("xl/comments1.xml", result)
        self.assertNotIn("xl/drawings/vmlDrawing1.vml", result)
        parts["xl/drawings/vmlDrawing1.vml"] = vml.replace(shape, shape + shape.replace("Note", "Button"))
        with self.assertRaisesRegex(Blocked, "控件"):
            clean.prepare(package("xlsx", parts=parts), ".xlsx", Policy())

    def test_ppt_notes_and_hidden_slides_preserved(self):
        parts = {"ppt/presentation.xml": f'<presentation xmlns="{P}"/>',
                 "ppt/slides/slide1.xml": f'<sld xmlns="{P}" show="0"><p><t>body</t></p></sld>',
                 "ppt/notesSlides/notesSlide1.xml": f'<notes xmlns="{P}"><p><t>keep me</t></p></notes>',
                 "ppt/commentAuthors.xml": f'<cmAuthorLst xmlns="{P}"><cmAuthor name="FixtureName"/></cmAuthorLst>',
                 "ppt/comments/comment1.xml": f'<cmLst xmlns="{P}"><cm><text>{MAIL}</text></cm></cmLst>',
                 "ppt/printerSettings/printerSettings1.bin": b"private",
                 "ppt/_rels/presentation.xml.rels": rels(("r2", "commentAuthors", "commentAuthors.xml"),
                                                         ("r3", "printerSettings", "printerSettings/printerSettings1.bin")),
                 "ppt/slides/_rels/slide1.xml.rels": rels(("r1", "comments", "../comments/comment1.xml"))}
        raw, _ = clean.prepare(package("pptx", parts=parts), ".pptx", Policy())
        result = unzip(raw)
        for n in ("ppt/slides/slide1.xml", "ppt/notesSlides/notesSlide1.xml", "ppt/presentation.xml"):
            self.assertEqual(parts[n].encode(), result[n])
        for n in ("ppt/comments/comment1.xml", "ppt/commentAuthors.xml", "ppt/printerSettings/printerSettings1.bin"):
            self.assertNotIn(n, result)
        parts["ppt/notesSlides/notesSlide1.xml"] = "<notes>" + MAIL + "</notes>"
        with self.assertRaisesRegex(Blocked, "演讲者备注"):
            clean.prepare(package("pptx", parts=parts), ".pptx", Policy())

    def test_damaged_signed_over_limit_and_residual_risks(self):
        for data, label in [
                (b"PK\x03\x04", "结构不符"), (document(MAIL), "联系邮箱"),
                (document("HiddenMarker"), "禁用词"),
                (document(extra={"word/media/a.png": b"opaque"}), "媒体文件"),
                (document(extra={"word/vbaProject.bin": b"macro"}), "宏"),
                (document(extra={"_xmlsignatures/sig1.xml": "<Signature/>"}), "签名"),
                (document(extra={"word/commentsExtended.xml": "<commentsEx/>"}), "现代批注"),
                (document(extra={"customXml/item.xml": "<creator>FixtureName</creator>"}), "需人工复核"),
                (package(body='<commentReference id="1"/>'), "锚点"),
                (package(body='<del author="FixtureName"><delText>old</delText></del>'), "Word 修订")]:
            with self.subTest(label=label), self.assertRaisesRegex(Blocked, label) as err:
                clean.prepare(data, ".docx", Policy(["HiddenMarker"]))
            self.assertNotIn('privacy sanitize', str(err.exception))
            for hidden in (MAIL, "FixtureName", "HiddenMarker"):
                self.assertNotIn(hidden, str(err.exception))
        with patch("workspace_office.MAX_TOTAL", 10), self.assertRaisesRegex(Blocked, "超限"):
            clean.prepare(document(), ".docx", Policy())
        for ext in (".xls", ".docm", ".zip"):
            with self.assertRaisesRegex(Blocked, "仅支持"):
                clean.prepare(document(), ext, Policy())

    def test_empty_fields_and_foreign_xml_not_touched(self):
        src = package(parts={"docProps/core.xml": CORE.replace(MAIL, "").replace("FixtureName", ""),
                             "customXml/extra.xml": "<x>unrelated</x>"})
        out, actions = clean.prepare(src, ".docx", Policy())
        self.assertFalse(actions)
        self.assertEqual(unzip(src), unzip(out))

    def test_content_type_references_cleaned_and_other_defaults_retained(self):
        src = document()
        types = unzip(src)["[Content_Types].xml"].decode().replace(
            "</Types>", '<Override PartName="/docProps/thumbnail.wmf" ContentType="image/x-wmf"/>'
            '<Default Extension="wmf" ContentType="image/x-wmf"/>'
            '<Default Extension="xml" ContentType="application/xml"/></Types>')
        raw, _ = clean.prepare(document(extra={"[Content_Types].xml": types}), ".docx", Policy())
        current = unzip(raw)["[Content_Types].xml"]
        self.assertNotIn(b"wmf", current)
        self.assertIn(b"application/xml", current)


class CopyCLI(Sandbox):
    def setUp(self):
        super().setUp()
        self.source = self.p / "work/工作 1.docx"
        self.source.write_bytes(document())
        self.args = ("privacy", "sanitize", "--project", "report", "--file", "work/工作 1.docx")
        self.dest = self.data / clean.COPY_DIR

    def test_preview_apply_reuse_and_preserve_unexpected_output(self):
        src = self.source.read_bytes()
        preview = self.cli(*self.args)
        self.assertIn("仅在内存", preview)
        self.assertFalse(self.dest.exists())
        success = self.cli(*self.args, "--apply")
        copy, = self.dest.iterdir()
        self.assertIn(copy.name, success)
        self.assertIn("复用", self.cli(*self.args, "--apply"))
        self.assertNotIn(self.source.name, success)
        self.assertNotIn(MAIL, preview + success)
        Policy().content(copy.read_bytes(), "ok", copy.name)
        copy.write_bytes(b"edited")
        self.assertIn("未覆盖", self.cli(*self.args, "--apply", code=2))
        self.assertEqual(b"edited", copy.read_bytes())
        self.assertEqual(src, self.source.read_bytes())
        self.assertEqual([self.source], list(self.source.parent.glob("*.docx")))

    def test_failed_checks_never_write_and_never_echo(self):
        self.source.write_bytes(document(MAIL))
        msg = self.cli(*self.args, "--apply", code=2)
        self.assertIn("未保存", msg)
        self.assertNotIn(MAIL, msg)
        self.cli("privacy", "sanitize", "--all", "--file", "doc.docx", "--apply", code=2)
        self.cli("privacy", "sanitize", "--project", "report", "--apply", code=2)
        self.cli(*self.args[:-1], "../relative.docx", "--apply", code=2)
        self.source.write_bytes(document())
        link = self.source.with_name("alias.docx")
        os.link(self.source, link)
        self.cli(*self.args, "--apply", code=2)
        self.assertFalse(self.dest.exists())

    def test_interrupted_write_and_changed_source(self):
        from workspace_push import sanitize
        with patch("workspace_sanitize.os.fsync", side_effect=OSError("full")), self.assertRaises(OSError):
            sanitize(self.root, self.p, self.args[-1], True)
        self.assertEqual([], list(self.dest.glob("*")))
        save = clean.save_copy

        def changed(*args):
            self.source.write_bytes(b"someone else edited")
            return save(*args)
        with patch("workspace_sanitize.save_copy", changed), self.assertRaisesRegex(Blocked, "发生变化"):
            sanitize(self.root, self.p, self.args[-1], True)
        self.assertEqual(b"someone else edited", self.source.read_bytes())
        self.assertEqual([], list(self.dest.glob("*")))
