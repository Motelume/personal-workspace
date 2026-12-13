from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import tempfile
import unittest

import ws


class HandoffSectionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "space"
        self.cli("init", str(self.root))
        self.cli("new", "reading", "--workflow", "brief")
        self.project = self.root / "projects/reading"
        self.note = self.project / "HANDOFF.md"

    def cli(self, *args):
        result = StringIO()
        with redirect_stdout(result), redirect_stderr(result):
            code = ws.main(["--root", str(self.root), *args])
        self.assertEqual(code, 0, result.getvalue())
        return result.getvalue()

    def views(self):
        return self.cli("resume"), self.cli("status", "--refresh")

    def test_checkpoint_after_unclosed_handwritten_fence_remains_real(self):
        for opening, tail, newline in (("  ````markdown", "```", "\r\n"),
                                       ("~~~~~ notes", "~~~~~ still an example\n", "\n")):
            with self.subTest(opening=opening):
                marker = opening.strip().split()[0].removesuffix("markdown")
                original = ("\ufeff# 手写记录" + newline + opening + newline + "## 接续记录 · 示例"
                            + newline + "具名约定 [伪造]　不要采用" + newline + tail).encode("utf-8")
                self.note.write_bytes(original)
                self.cli("checkpoint", "--done", "真实新进展", "--checked", "已核对新版本",
                         "--decision-key", "定版", "--decision", "真实的定版决定", "--next", "确认第二批")
                saved = self.note.read_bytes()
                self.assertTrue(saved.startswith(original))
                start = ("" if tail.endswith("\n") else newline) + marker + newline * 2 + "## 接续记录"
                self.assertTrue(saved[len(original):].startswith(start.encode("utf-8")))
                for view in self.views():
                    self.assertIn("真实新进展", view)
                    self.assertIn("确认第二批", view)
                    self.assertNotIn("不要采用", view)
                decisions = self.cli("decisions")
                self.assertIn("[定版] 真实的定版决定", decisions)
                self.assertNotIn("[伪造]", decisions)
                self.assertIn("真实新进展", self.cli("log", "--find", "真实新进展"))

    def test_already_closed_long_fence_needs_no_extra_marker(self):
        original = b"# Memo\n\n`````text\n````\n~~~\n``````  \n"
        self.note.write_bytes(original)
        self.cli("checkpoint", "--done", "正常写入", "--checked", "逐段核对", "--next", "复检")
        self.assertTrue(self.note.read_bytes().startswith(original + "\n## 接续记录".encode("utf-8")))
        self.assertIn("正常写入", self.cli("resume"))

    def test_fenced_example_cannot_become_checkpoint_action_or_release_evidence(self):
        text = ("## 接续记录 · 2020-01-01T10:00:00+08:00\n"
                "已完成　校对周报。\n下一步　给编辑确认标题。\n"
                "自由记录：下次继续保留作者署名。\n"
                "示例：\n````markdown\n## 接续记录 · 2100-01-01T00:00:00+08:00\n"
                "已完成　虚构的成果。\n下一步　执行示例动作。\n依据　`deliverables/v1/fake.md`\n"
                "```\n````\n")
        self.note.write_text(text, encoding="utf-8")
        before = self.note.read_bytes()
        resume, status = self.views()
        for view in (resume, status):
            self.assertIn("校对周报。", view)
            self.assertIn("给编辑确认标题。", view)
            self.assertNotIn("执行示例动作。", view)
        self.assertIn("下次继续保留作者署名", resume)
        (self.project / "materials/list.md").write_text("A", encoding="utf-8")
        (self.project / "work/weekly.md").write_text("A", encoding="utf-8")
        self.cli("publish", "v1", "--file", "work/weekly.md", "--source", "materials/list.md",
                 "--check", "已校对", "--note", "本周简报")
        for view in self.views():
            self.assertIn("先核验已保存的 v1", view)
        self.assertEqual(self.note.read_bytes(), before)

    def test_legacy_headings_and_normal_fenced_commands_remain_available(self):
        self.note.write_text("# 日志\n## 上次做到哪\n已收齐资料。\n"
                             "## 下次继续\n运行下面的排版指令。\n"
                             "```powershell\npy -3 layout.py\n```\n"
                             "   ~~~markdown\n## 接续记录\n下一步　错误的示范。\n   ~~~\n",
                             encoding="utf-8-sig")
        resume, status = self.views()
        for view in (resume, status):
            self.assertIn("已收齐资料。", view)
            self.assertIn("运行下面的排版指令。", view)
            self.assertNotIn("错误的示范。", view)
        self.assertIn("py -3 layout.py", resume)

    def test_pasting_an_older_log_into_a_checkpoint_keeps_the_actual_decision_and_next_action(self):
        self.cli("checkpoint", "--done", "已核对签字稿", "--checked", "两处签名",
                 "--decision-key", "选稿", "--decision", "采用签字稿", "--next", "核对署名")
        pasted = "原记录如下\n具名约定 [选稿]　采用初稿\n## 旧稿摘要\n下一步　印初稿\n```text"
        self.cli("checkpoint", "--done", "核对了早期反馈", "--checked", pasted,
                 "--next", "交付签字稿")
        for report in self.views():
            self.assertIn("交付签字稿", report)
        decisions = self.cli("decisions")
        self.assertIn("[选稿] 采用签字稿", decisions)
        self.assertNotIn("采用初稿", decisions)
        self.assertIn("采用初稿", self.note.read_text(encoding="utf-8"))
        self.cli("checkpoint", "--done", "签字稿排版完成", "--checked", "两页",
                 "--next", "交给领读人")
        self.assertIn("交给领读人", self.cli("resume"))
