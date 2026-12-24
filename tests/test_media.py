"""Local synthetic media. The public suite also runs without optional readers installed."""
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import workspace_media as media
from workspace_privacy import Blocked, Policy


ADDRESS = "writer@" + "fixture.test"
MARKER = "SyntheticMarker"
SAME = [sys.executable, "-I", "-B", "-X", "utf8"]


def available(package):
    return subprocess.run([*SAME, "-c", "import " + package], timeout=10,
                          capture_output=True).returncode == 0


PDF = available("pypdf")
PIL = available("PIL")


def pdf(text="public", private=False, picture=False):
    """A complete one-page PDF with xref offsets. No project documents are needed."""
    contents = f"BT /F 12 Tf 50 120 Td ({text}) Tj ET"
    image = "/XObject << /Im 9 0 R >>" if picture else ""
    if picture:
        contents += " /Im Do"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 700] /Resources << /Font << /F 5 0 R >> {image} >>"
        " /Contents 4 0 R /Annots [6 0 R 7 0 R] >>",
        f"<< /Length {len(contents)} >>\nstream\n{contents}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        "<< /Type /Annot /Subtype /Text /Rect [60 40 200 65] /Contents (" +
        (MARKER if private else "note") + ") >>",
        "<< /Type /Annot /Subtype /Link /Rect [0 0 5 5] /A << /S /URI /URI (" +
        ("mailto:" + ADDRESS if private else "https://example.org/") + ") >> >>",
        "<< /Title (Demo)" + (" /Author (Fixture Author)" if private else "") + " >>",
    ]
    if picture:
        objects.append("<< /Type /XObject /Subtype /Image /Width 1 /Height 1 /BitsPerComponent 8 "
                       "/ColorSpace /DeviceGray /Length 1 >>\nstream\nx\nendstream")
    raw = b"%PDF-1.4\n"
    offsets = []
    for n, item in enumerate(objects, 1):
        offsets.append(len(raw))
        raw += f"{n} 0 obj\n{item}\nendobj\n".encode()
    position = len(raw)
    raw += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    raw += b"".join(f"{i:010} 00000 n \n".encode() for i in offsets)
    raw += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R /Info 8 0 R >>\nstartxref\n{position}\n%%EOF\n".encode()
    return raw


class Media(unittest.TestCase):
    def inspect(self, data, ext):
        policy = Policy([MARKER])
        label, rows = media.inspect_media(data, ext, policy.reason)
        self.assertIn(label, media.LABELS)
        self.assertLessEqual(len(rows), media.MAX_FINDINGS)
        for rule, area, loc in rows:
            self.assertIn(area, media.AREAS)
            self.assertTrue(media.LOCATION.fullmatch(loc))
        for private in (MARKER, ADDRESS, "Fixture Author"):
            self.assertNotIn(private, str(rows))
        return rows

    def test_damage_and_limits_and_no_raw_errors(self):
        self.assertEqual(media.suffix("文档.PDF"), ".pdf")
        self.assertEqual(media.suffix(""), "")
        for ext in (".pdf", ".jpg", ".png"):
            self.assertIn(self.inspect(b"bad", ext)[0][0], (media.UNKNOWN, media.MISSING))
        with patch.object(media, "MAX_BYTES", 2):
            self.assertEqual(self.inspect(b"too big", ".pdf")[0][0], media.LIMIT)
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("reader", 5)):
            self.assertEqual(self.inspect(b"bad", ".pdf")[0][0], media.LIMIT)
        with patch.object(subprocess, "run") as child:
            for body in (b"invalid", json.dumps([["", MARKER, "", ""]]), json.dumps([[MARKER, "", "", ""]])):
                child.return_value.stdout = body
                self.assertEqual(self.inspect(b"bad", ".png")[0][0], media.UNKNOWN)
        with patch.object(media, "read_pdf", side_effect=ImportError(MARKER)), patch.object(sys, "stdin") as stdin:
            stdin.buffer.read.return_value = b"unavailable"
            self.assertEqual(media.worker(".pdf"), [(media.MISSING, "文件结构", "", "")])

    @unittest.skipUnless(PDF, "needs pypdf in isolated Python")
    def test_pdf_text_attributes_comments_links_and_images(self):
        self.assertFalse(self.inspect(pdf(), ".pdf"))
        data = pdf(ADDRESS, private=True, picture=True)
        rows = self.inspect(data, ".pdf")
        self.assertIn(("联系邮箱", "PDF 正文", "第 1 页"), rows)
        self.assertIn((media.IDENTITY, "PDF 属性", ""), rows)
        self.assertIn(("联系邮箱", "PDF 链接", "第 1 页"), rows)
        self.assertIn(("私人项目名或禁用词", "PDF 批注", "第 1 页"), rows)
        self.assertIn((media.PIXELS, "PDF 图片", "第 1 页"), rows)
        with self.assertRaises(Blocked) as caught:
            Policy([MARKER]).content(data, "sample", "sample.pdf")
        text = str(caught.exception)
        self.assertIn("PDF 正文", text)
        self.assertNotIn(MARKER, text)
        self.assertNotIn(ADDRESS, text)
        self.assertTrue(self.inspect(pdf(""), ".pdf"))

    @unittest.skipUnless(PDF, "needs pypdf in isolated Python")
    def test_embedded_and_encrypted(self):
        for operation, expected in (("w.add_attachment('a.txt', b'private')", media.ACTIVE),
                                    ("w.encrypt('demo')", media.LOCKED)):
            code = ("import io,sys; from pypdf import PdfWriter,PdfReader;"
                    "w=PdfWriter(clone_from=PdfReader(io.BytesIO(sys.stdin.buffer.read())));"
                    + operation + ";out=io.BytesIO();w.write(out);sys.stdout.buffer.write(out.getvalue())")
            data = subprocess.check_output([*SAME, "-c", code], input=pdf(), timeout=10)
            self.assertIn(expected, [r[0] for r in self.inspect(data, ".pdf")])

    @unittest.skipUnless(PIL, "needs Pillow in isolated Python")
    def test_image_exif_gps_and_png_text(self):
        code = """
import io,sys
from PIL import Image,PngImagePlugin
img=Image.new("RGB",(10,10),"white")
extra=Image.Exif()
extra[34853]={1:"N",2:(30,0,0),3:"E",4:(120,0,0)}
extra[315]="Fixture Author"
extra[270]=sys.argv[2]
png=PngImagePlugin.PngInfo()
png.add_text("Title",sys.argv[2])
z=io.BytesIO()
img.save(z,format=sys.argv[1],exif=extra,pnginfo=png)
sys.stdout.buffer.write(z.getvalue())
"""
        for ext, fmt in ((".png", "PNG"), (".jpeg", "JPEG")):
            data = subprocess.check_output([*SAME, "-c", code, fmt, ADDRESS], timeout=10)
            rows = self.inspect(data, ext)
            self.assertIn((media.GPS, "GPS 定位", ""), rows)
            self.assertIn((media.IDENTITY, "EXIF 信息", ""), rows)
            self.assertIn(("联系邮箱", "EXIF 信息", ""), rows)
            self.assertIn((media.PIXELS, "图片像素", ""), rows)
            if fmt == "PNG":
                self.assertIn(("联系邮箱", "PNG 文本", ""), rows)

    def test_hook_runtime_does_not_import_from_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "pypdf.py").write_text("raise RuntimeError('checkout')", encoding="utf8")
            code = ("import sys;sys.path.insert(0,sys.argv[1]);import workspace_media as m;"
                    "print(m.inspect_media(sys.stdin.buffer.read(),'.pdf',lambda s:None)[1])")
            result = subprocess.check_output([*SAME, "-S", "-c", code, str(Path(media.__file__).parent)],
                                             input=pdf(), timeout=20, cwd=path)
            self.assertEqual(result.decode().strip(), "[]" if PDF else str([(media.MISSING, "文件结构", "")]))
