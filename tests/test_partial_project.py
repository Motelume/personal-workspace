"""Partial read-only views retain project identity and independent records."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws
from workspace_delivery import open_input


class PartialProjectTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-partial-project-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "workspace"
        self.cli("init", str(self.root))
        self.cli("new", "ledger", "--title", "十一月账本", "--goal", "核对十一月账单", "--workflow", "brief")
        self.project = self.root / "projects/ledger"
        (self.project / "materials/input").write_bytes(b"A A B")
        (self.project / "work/count").write_bytes(b"3")
        self.cli("checkpoint", "--done", "逐行点数", "--checked", "三行",
                 "--decision-key", "计数", "--decision", "历史逐行口径", "--next", "发布")
        self.cli("publish", "v1", "--file", "work/count", "--source", "materials/input",
                 "--check", "三个记录", "--note", "原始汇总")
        self.cli("checkpoint", "--done", "已核对两条账单", "--checked", "有两个编号",
                 "--decision-key", "计数", "--decision", "当前按编号去重", "--next", "明天补对退款账目",
                 "--evidence", "deliverables/v1/count")
        self.cli("new", "books", "--title", "默认读书会")
        self.cli("checkpoint", "--done", "三票", "--checked", "逐票核对", "--next", "讨论本周的书")

    def cli(self, *args, code=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            actual = ws.main(["--root", str(self.root), *args])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue()

    def snapshot(self):
        return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def views(self, resume_code):
        original = self.snapshot()
        resumed = self.cli("resume", "ledger", code=resume_code)
        overview = self.cli("list", "--next", code=2)
        self.assertEqual(self.snapshot(), original)
        self.assertNotIn("讨论本周的书", resumed)
        self.assertIn("* books", overview)
        self.assertIn("讨论本周的书", overview)
        self.assertIn("resume ledger", overview)
        return resumed, overview

    def test_truncated_config_keeps_readable_goal_handoff_decisions_and_receipt(self):
        config = self.project / "project.json"
        config.write_bytes(b"{")
        resumed, overview = self.views(resume_code=2)
        self.assertIn("verify --history --project ledger", resumed)
        for view in (resumed, overview):
            for expected in (str(config), "核对十一月账单", "已核对两条账单", "明天补对退款账目",
                             "当前按编号去重", "deliverables/v1/manifest.json", "只读预览"):
                self.assertIn(expected, view)
            self.assertNotIn(" verify v1", view)
            self.assertNotIn("历史逐行口径", view)
        self.assertNotIn("项目能力配置", resumed)
        before = self.snapshot()
        self.cli("use", "ledger", code=2)
        self.cli("checkpoint", "--project", "ledger", "--done", "修改", "--checked", "核对", "--next", "后续", code=2)
        self.assertEqual(before, self.snapshot())

    def test_missing_task_keeps_handoff_and_executable_verification(self):
        task = self.project / "TASK.md"
        task.unlink()
        resumed, overview = self.views(resume_code=2)
        for view in (resumed, overview):
            for text in (str(task), "已核对两条账单", "明天补对退款账目", "当前按编号去重",
                         "deliverables/v1/manifest.json"):
                self.assertIn(text, view)
        self.assertIn("verify v1 --project ledger", resumed)
        self.assertIn("成果指纹通过", self.cli("verify", "v1", "--project", "ledger"))

    def test_unreadable_handoff_shows_goal_and_receipt_without_guessing_current_rules(self):
        handoff = self.project / "HANDOFF.md"
        handoff.write_bytes("错用 UTF-16 的交接".encode("utf-16"))
        resumed, overview = self.views(resume_code=0)
        for view in (resumed, overview):
            for expected in (str(handoff), "UTF-8", "核对十一月账单", "deliverables/v1/manifest.json"):
                self.assertIn(expected, view)
            for absent in ("历史逐行口径", "当前按编号去重", "明天补对退款账目"):
                self.assertNotIn(absent, view)
        self.assertIn("verify v1 --project ledger", resumed)

    def test_hardlinked_task_is_not_read_and_handoff_remains_visible(self):
        task = self.project / "TASK.md"
        external = self.root.parent / "unrelated.txt"
        external.write_bytes(b"EXTERNAL_DOCUMENT")
        task.unlink()
        os.link(external, task)
        for view in self.views(resume_code=2):
            self.assertIn(str(task), view)
            self.assertIn("链接", view)
            self.assertIn("明天补对退款账目", view)
            self.assertIn("当前按编号去重", view)
            self.assertIn("deliverables/v1/manifest.json", view)
            self.assertNotIn("EXTERNAL_DOCUMENT", view)
        self.assertEqual(external.read_bytes(), b"EXTERNAL_DOCUMENT")

    def test_permission_denied_on_handoff_keeps_goal_and_receipt(self):
        def deny_one(stack, pinned, root, relative):
            if root == self.project and relative == "HANDOFF.md":
                raise PermissionError("测试权限拒绝")
            return open_input(stack, pinned, root, relative)

        with patch("workspace_delivery.open_input", side_effect=deny_one):
            for view in self.views(resume_code=2):
                self.assertIn("测试权限拒绝", view)
                self.assertIn(str(self.project / "HANDOFF.md"), view)
                self.assertIn("核对十一月账单", view)
                self.assertIn("deliverables/v1/manifest.json", view)
                self.assertNotIn("历史逐行口径", view)

    def test_shared_handoff_cannot_supply_decisions_history_or_a_checkpoint_receipt(self):
        handoff = self.project / "HANDOFF.md"
        unrelated = self.root.parent / "other-notes.md"
        unrelated.write_bytes(handoff.read_bytes().replace("当前按编号去重".encode(), "蓝色封面".encode()))
        handoff.unlink()
        os.link(unrelated, handoff)
        before = self.snapshot()
        original_note = unrelated.read_bytes()
        for args in (("resume", "ledger"), ("decisions", "ledger"), ("log", "ledger"),
                     ("checkpoint", "--project", "ledger", "--done", "核数", "--checked", "核对",
                      "--next", "按编号去重")):
            with self.subTest(command=args[0]):
                output = self.cli(*args, code=2)
                self.assertIn("链接", output)
                self.assertNotIn("蓝色封面", output)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(unrelated.read_bytes(), original_note)

    def test_shared_config_cannot_supply_the_title_or_choose_a_write_target(self):
        config = self.project / "project.json"
        unrelated = self.root.parent / "other-config.json"
        data = json.loads(config.read_bytes())
        data["title"] = "外部登记标题"
        unrelated.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        config.unlink()
        os.link(unrelated, config)
        before = self.snapshot()
        for args in (("resume", "外部登记标题"), ("verify", "--history", "--project", "外部登记标题"),
                     ("use", "ledger")):
            output = self.cli(*args, code=2)
            self.assertNotIn("明天补对退款账目", output)
            self.assertNotIn("讨论本周的书", output)
        archived = self.cli("verify", "--history", "--project", "ledger", code=2)
        self.assertIn(str(self.project / "deliverables/v1/count"), archived)
        self.assertIn("链接", archived)
        self.assertEqual(self.snapshot(), before)

    def test_untrusted_title_misspelling_and_wrong_directory_cannot_select_a_fallback(self):
        config = self.project / "project.json"
        cfg = json.loads(config.read_bytes())
        cfg["workflow"] = "unknown"
        config.write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        before = self.snapshot()
        for label in ("十一月账本", "ledgre"):
            view = self.cli("resume", label, code=2)
            self.assertNotIn("明天补对退款账目", view)
            self.assertNotIn("讨论本周的书", view)
        saved = Path.cwd()
        try:
            os.chdir(self.root / "projects/books/work")
            view = self.cli("resume", "ledger", "--here", code=2)
            self.assertIn("不一致", view)
            self.assertNotIn("明天补对退款账目", view)
            self.assertNotIn("讨论本周的书", view)
        finally:
            os.chdir(saved)
        self.assertEqual(before, self.snapshot())
