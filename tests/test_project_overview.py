"""List independent projects' actual next actions without opening their work."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws


class ProjectOverviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-overview-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "工作区"
        self.cli("init", str(self.root))

    def cli(self, *args, code=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            actual = ws.main(["--root", str(self.root), *args])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue()

    def project(self, slug, title, done, action):
        self.cli("new", slug, "--title", title, "--workflow", "brief")
        self.cli("checkpoint", "--done", done, "--checked", "材料已对照", "--next", action)
        return self.root / "projects" / slug

    def test_overview_preserves_names_and_locations_and_only_reads_project_records(self):
        books = self.project("books", "冬季书单", "三张票已核对", "运行 work/count_votes.py")
        source = self.base / "现有项目"
        source.mkdir()
        self.cli("link", "books", str(source))
        self.project("tickets", "本周工单", "十二单已去重", "抽查两个编号")
        state = self.root / "workspace.json"
        default = state.read_bytes()
        raw = self.cli("list")
        self.assertIn("* tickets", raw)
        self.assertNotIn("抽查两个编号", raw)

        original_open = Path.open
        def records_only(path, *args, **kwargs):
            if path.is_relative_to(source) or path.is_relative_to(books / "work") or path.is_relative_to(books / "materials"):
                self.fail(f"概览打开了项目内容：{path}")
            return original_open(path, *args, **kwargs)

        with (patch.object(Path, "open", records_only),
              patch.object(ws, "show_work", side_effect=AssertionError("打开草稿目录"))):
            overview = self.cli("list", "--next")
        for text in ("books  冬季书单", str(source), "上次进展　三张票已核对", "下一步　运行 work/count_votes.py",
                     "resume books", "* tickets  本周工单", "上次进展　十二单已去重", "下一步　抽查两个编号",
                     "resume tickets"):
            self.assertIn(text, overview)
        self.assertEqual(state.read_bytes(), default)

    def test_published_and_unknown_release_dates_match_root_status(self):
        with patch("workspace_common.datetime") as clock:
            clock.now.return_value = datetime.fromisoformat("2026-11-25T21:00:10+08:00")
            project = self.project("brief", "读书会", "选票已整理", "给领读人发问题")
            (project / "work/choice").write_text("A", encoding="utf-8")
            (project / "materials/votes").write_text("A A B", encoding="utf-8")
            clock.now.return_value = datetime.fromisoformat("2026-11-25T21:00:11+08:00")
            self.cli("publish", "v1", "--file", "work/choice", "--source", "materials/votes",
                     "--check", "已核三票", "--note", "书单")
        for text in (self.cli("list", "--next"), self.cli("status", "--refresh")):
            self.assertIn("先核验已保存的 v1", text)
            self.assertNotIn("给领读人发问题", text)
        broken = project / "deliverables/old"
        broken.mkdir()
        (broken / "manifest.json").write_bytes(b"{")
        with patch("workspace_delivery.fingerprint", side_effect=AssertionError("读取了成果")):
            for text in (self.cli("list", "--next"), self.cli("status", "--refresh")):
                self.assertIn("给领读人发问题", text)
                self.assertIn("暂不能确定最近正式版本", text)
                self.assertIn("deliverables/old", text)
                self.assertNotIn("先核验已保存的 v1", text)

    def test_missing_task_and_unreadable_handoff_do_not_hide_a_healthy_sibling(self):
        missing = self.project("a-task", "会务", "收报名", "对人数")
        bad = self.project("b-note", "简报", "已初校", "送二校")
        self.project("c-ready", "研究", "已摘录", "比较三个样本")
        (missing / "TASK.md").unlink()
        file = bad / "HANDOFF.md"
        file.write_bytes(b"\xff\xff")
        text = self.cli("list", "--next", code=2)
        for expected in ("TASK.md", "HANDOFF.md 需要 UTF-8", "* c-ready", "下一步　比较三个样本",
                         "resume a-task", "resume b-note", "resume c-ready"):
            self.assertIn(expected, text)
        self.assertEqual(file.read_bytes(), b"\xff\xff")
