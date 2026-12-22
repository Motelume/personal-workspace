"""Synthetic in-memory OOXML packages only. No private Office file is a fixture."""
import io
import unittest
from unittest.mock import patch
from urllib.parse import quote
import zipfile

import workspace_office as office
from workspace_privacy import Blocked, Policy


TYPES = {"docx": ("word/document.xml", "document", "wordprocessingml.document", "wordprocessingml"),
         "xlsx": ("xl/workbook.xml", "workbook", "spreadsheetml.sheet", "spreadsheetml"),
         "pptx": ("ppt/presentation.xml", "presentation", "presentationml.presentation", "presentationml")}
MAIL = "review@" + "fixture.test"
PHONE = "138" + "0013" + "8000"
MARKER = "ReviewCase"
URI = "http://schemas.openxmlformats.org/"


def package(ext="docx", body="", parts=None):
    main, root, kind, ns = TYPES[ext]
    members = {
        "[Content_Types].xml": (
            f'<Types xmlns="{URI}package/2006/content-types"><Override PartName="/{main}" '
            f'ContentType="application/vnd.openxmlformats-officedocument.{kind}.main+xml"/></Types>'),
        "_rels/.rels": (
            f'<Relationships xmlns="{URI}package/2006/relationships"><Relationship Id="rId1" '
            f'Type="{URI}officeDocument/2006/relationships/officeDocument" Target="{main}"/></Relationships>'),
        main: f'<{root} xmlns="{URI}{ns}/2006/main">{body}</{root}>',
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for key, value in (members | (parts or {})).items():
            archive.writestr(key, value)
    return out.getvalue()


class OfficeTests(unittest.TestCase):
    def setUp(self):
        self.policy = Policy([MARKER])

    def blocked(self, raw, ext, *expected):
        with self.assertRaises(Blocked) as cm:
            self.policy.content(raw, "测试", format_hint="case." + ext)
        text = str(cm.exception)
        for word in expected:
            self.assertIn(word, text)
        for hidden in (MAIL, PHONE, MARKER, "FixtureName", "neverPrint", "fixture.test"):
            self.assertNotIn(hidden, text)
        for _, area, loc in cm.exception.findings:
            self.assertIn(area, office.AREAS)
            self.assertRegex(loc, r"^" + office.LOCATION.pattern + "$")
        return text

    def test_clean_packages_and_cells_do_not_join(self):
        self.policy.content(package("docx", "<p><t>Review</t></p><p><t>Case</t></p>"), "ok", "draft.DOCX")
        sheet = '<row><c r="A1"><v>1380013</v></c><c r="A2"><v>8000</v></c></row>'
        self.policy.content(package("xlsx", parts={"xl/worksheets/sheet1.xml": sheet,
                                                  "xl/drawings/vmlDrawing1.vml": '<shape id="_x0000_t202"/>'}),
                            "ok", "表.xlsx")
        self.policy.content(package("pptx", parts={"ppt/slides/slide2.xml": "<sld><p><t>公开</t></p></sld>"}),
                            "ok", "演示.pptx")

    def test_authors_and_thumbnail_are_distinct(self):
        raw = package(parts={
            "docProps/core.xml": "<core><creator>FixtureName</creator><lastModifiedBy>neverPrint</lastModifiedBy></core>",
            "docProps/app.xml": "<app><Company>neverPrint</Company></app>",
            "docProps/thumbnail.wmf": b"unknown",
        })
        text = self.blocked(raw, "docx", "作者", "最后修改者", "单位", "需人工复核", "预览缩略图", "无法自动核验")
        self.assertNotIn("命中隐私规则", text)

    def test_word_runs_entities_comments_revisions_fields_and_headers(self):
        raw = package(body='<p><r><t>review&#64;</t></r><r><t>fixture.test</t></r></p>'
                           '<p><del author="FixtureName"><delText>' + PHONE + '</delText></del></p>'
                           '<p><r><rPr><vanish/></rPr><t>ReviewCase</t></r></p>'
                           '<p><instrText>review@</instrText><instrText>fixture.test</instrText></p>',
                      parts={"word/header1.xml": "<hdr><p><t>Review_Case</t></p></hdr>",
                             "word/endnotes.xml": "<note>" + MAIL + "</note>",
                             "word/comments.xml": '<comment author="FixtureName"><p><t>' + MAIL + "</t></p></comment>"})
        self.blocked(raw, "docx", "Word 正文", "段落 1", "联系邮箱", "Word 修订", "疑似手机号", "批注",
                     "Word 页眉页脚", "Word 脚注或尾注", "Word 隐藏文字", "禁用词")

    def test_accept_and_reject_are_separate_views(self):
        for revision in ("<del><delText>not</delText></del>", "<ins><t>gap</t></ins>",
                         "<instrText>field</instrText>"):
            self.blocked(package(body="<p><t>13</t>" + revision + "<t>800138000</t></p>"),
                         "docx", "疑似手机号")
        body = "<p><t>13</t><del><delText>80013</delText></del><ins><t>8000</t></ins></p>"
        self.policy.content(package(body=body), "ok", "edits.docx")

    def test_excel_formulas_shared_inline_and_number_encoding(self):
        raw = package("xlsx", '<sheets><sheet state="veryHidden" name="neverPrint"/></sheets>', {
            "xl/sharedStrings.xml": '<sst><si><r><t>review_x0040_</t></r><r><t>fixture.test</t></r></si></sst>',
            "xl/worksheets/sheet2.xml": '<row hidden="1"><c r="B4"><f>HYPERLINK("mailto:' + MAIL +
                                        '")</f></c><c r="C5" t="n"><v>1.3800138E+10</v></c>'
                                        '<c r="D6"><is><r><t>Review</t></r><r><t>Case</t></r></is></c></row>',
            "xl/comments1.xml": "<comments><authors><author>FixtureName</author></authors></comments>",
        })
        self.blocked(raw, "xlsx", "Excel 公式", "部件 2 · B4", "共享项 1", "联系邮箱",
                     "疑似手机号", "C5", "D6", "禁用词", "批注作者")

    def test_powerpoint_notes_hidden_and_comment_author(self):
        raw = package("pptx", parts={
            "ppt/slides/slide3.xml": '<sld show="0"><p><t>Review</t><t>Case</t></p></sld>',
            "ppt/notesSlides/notesSlide3.xml": "<notes><p><t>" + MAIL + "</t></p></notes>",
            "ppt/commentAuthors.xml": '<cmAuthorLst><cmAuthor name="FixtureName"/></cmAuthorLst>',
        })
        self.blocked(raw, "pptx", "隐藏幻灯片", "演讲者备注", "页 3", "批注", "联系邮箱", "禁用词")

    def test_relationships_custom_property_and_comments(self):
        raw = package(parts={
            "word/_rels/document.xml.rels": '<Relationships><Relationship TargetMode="External" '
                                             f'Target="mailto:{quote(MAIL)}"/></Relationships>',
            "docProps/custom.xml": '<Properties><property name="password"><lpwstr>neverPrint</lpwstr>'
                                   '</property></Properties>',
            "customXml/item1.xml": "<data><!--ReviewCase--></data>",
        })
        self.blocked(raw, "docx", "疑似凭据", "链接或关系", "联系邮箱", "文档属性", "禁用词")

    def test_images_embeddings_macro_old_encrypted_and_lfs(self):
        for part, label in (("word/media/pic.png", "媒体文件"), ("xl/embeddings/a.bin", "嵌入对象"),
                            ("ppt/printerSettings/x.bin", "打印机设置"), ("word/vbaProject.bin", "宏")):
            self.blocked(package(parts={part: b"unknown"}), "docx", label)
        self.blocked(package(body="<binData>opaque</binData>"), "docx", "嵌入对象")
        for ext in ("doc", "xls", "ppt"):
            self.blocked(b"legacy", ext, "旧版")
            self.blocked(b"macro", ext + "m", "宏")
            self.blocked(bytes.fromhex("d0cf11e0a1b11ae1"), ext + "x", "加密")
        self.blocked(b"version https://git-lfs.github.com/spec/v1\n", "docx", "LFS")

    def test_incomplete_and_invalid_packages_fail_closed(self):
        for raw in [package("xlsx"), b"invalid", package()[:-4], package(parts={"../bad.xml": "<a/>"}),
                    package(parts={"word/document.xml": "<document/>"}),
                    package(parts={"word/DOCUMENT.xml": "<a/>"}), package(parts={"other.xml": "<bad>"}),
                    package(parts={"_rels/.rels": "<Relationships/>"}),
                    package(parts={"[Content_Types].xml": "<Types/>"}),
                    package(parts={"word/test.xml": ('<!DOCTYPE a [<!ENTITY x "neverPrint">]>'
                                                     '<a>&x;</a>').encode("utf-16")})]:
            self.blocked(raw, "docx", "结构不符")
        raw = package("xlsx", parts={"xl/worksheets/_rels/sheet1.xml.rels":
                                     '<Relationships><Relationship Target="../missing.vml"/></Relationships>'})
        self.blocked(raw, "xlsx", "引用的内部部件缺失")

    def test_limits_on_size_depth_members_and_events(self):
        for attr in ("MAX_PART", "MAX_ENTRIES", "MAX_TOTAL", "MAX_EVENTS"):
            with patch.object(office, attr, 2):
                self.blocked(package(), "docx", "超限")
        self.blocked(package(body="<a>" * 130 + "</a>" * 130), "docx", "超限")
