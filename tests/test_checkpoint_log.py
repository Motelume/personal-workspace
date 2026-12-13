import contextlib
from io import StringIO
from pathlib import Path
import tempfile
import unittest

import ws


class CheckpointLogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "workspace"
        self.cli("init", str(self.root))
        self.cli("new", "reading", "--title", "每周读书")
        self.note = self.root / "projects/reading/HANDOFF.md"

    def cli(self, *args, code=0):
        output = StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            actual = ws.main(["--root", str(self.root), *args])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue()

    def test_historical_search_is_scoped_and_newest_first(self):
        for step in ("收到初校", "重读初校", "改用签字稿"):
            self.cli("checkpoint", "--done", step, "--checked", "核对了版次",
                     "--next", "与编辑确认书单")
        before = self.note.read_bytes()
        self.cli("new", "other")
        self.cli("checkpoint", "--done", "另一个项目初校", "--checked", "核对", "--next", "存档")
        report = self.cli("log", "每周读书", "--find", "初校", "--limit", "1")
        self.assertIn("共 2 条匹配", report)
        self.assertIn("重读初校", report)
        self.assertNotIn("收到初校", report)
        self.assertNotIn("另一个项目初校", report)
        heading = next(line for line in report.splitlines() if "HANDOFF.md 第" in line)
        number = int(heading.split("第 ")[1].split(" 行")[0])
        self.assertTrue(before.decode("utf-8").splitlines()[number - 1].startswith("## 接续记录"))
        full = self.cli("log", "reading")
        self.assertLess(full.index("改用签字稿"), full.index("重读初校"))
        self.assertLess(full.index("重读初校"), full.index("收到初校"))
        self.assertEqual(self.note.read_bytes(), before)

    def test_handwritten_long_match_and_fenced_examples(self):
        text = ("# 手记\n" + "甲" * 1200 + "独有 Anchor.Token" + "乙" * 1200
                + "\n```markdown\n## 接续记录 · 2040\n下一步　虚构命中\n```\n")
        self.note.write_text(text, encoding="utf-8")
        found = self.cli("log", "--find", "anchor.token")
        self.assertIn("手写交接", found)
        self.assertIn("命中内容", found)
        self.assertIn("Anchor.Token", found)
        self.assertIn("没有找到", self.cli("log", "--find", "虚构命中"))
        self.assertIn("没有找到", self.cli("log", "--find", "Anchor.Token*"))
        self.assertIn("--limit", self.cli("log", "--limit", "0", code=2))
        self.assertIn("--find", self.cli("log", "--find", " ", code=2))
