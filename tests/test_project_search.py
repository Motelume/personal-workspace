"""A partial project name narrows a read-only list without changing the write destination."""
import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws


class ProjectSearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-search-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve() / "工作区"
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(ws.main(["init", str(self.root)]), 0)
        for name, title in (("News-Spring", "春季校样 [A+B]"), ("News-Summer", "夏季校样"),
                            ("old", "往期校样"), ("notes", "读书会笔记")):
            self.cli("new", name, "--title", title)
        self.cli("state", "old", "--set", "paused", "--reason", "等待授权")
        self.cli("checkpoint", "--project", "notes", "--done", "讨论了校样",
                 "--checked", "会议笔记写有校样", "--next", "整理书目")
        (self.root / "projects/notes/work/校样.md").write_text("校样", encoding="utf-8")

    def cli(self, *args, code=0):
        output = io.StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = ws.main(["--root", str(self.root), *args])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def test_finds_all_matching_titles_and_only_reads_their_requested_summaries(self):
        original = self.root / "workspace.json"
        previous = original.read_bytes()
        all_matches = self.cli("list", "--find", "校样")
        for name in ("News-Spring", "News-Summer", "old"):
            self.assertIn(name, all_matches)
        self.assertNotIn("notes", all_matches)
        with patch.object(ws, "project_summary_fields", wraps=ws.project_summary_fields) as summaries:
            narrowed = self.cli("list", "--state", "active", "--find", "校样", "--next")
        self.assertEqual([call.args[0].name for call in summaries.call_args_list], ["News-Spring", "News-Summer"])
        self.assertIn("resume News-Spring", narrowed)
        self.assertIn("resume News-Summer", narrowed)
        self.assertNotIn("old", narrowed)
        self.assertNotIn("notes", narrowed)
        self.assertEqual(original.read_bytes(), previous)

    def test_case_insensitive_ids_and_titles_treat_punctuation_literally(self):
        all_headings = self.cli("list", "--find", "nEwS-")
        self.assertIn("News-Spring", all_headings)
        self.assertIn("News-Summer", all_headings)
        for term in ("[a+b]", "+"):
            only_one = self.cli("list", "--find", term)
            self.assertIn("News-Spring", only_one)
            self.assertNotIn("News-Summer", only_one)
        self.assertIn("没有在目录名或可读标题中匹配", self.cli("list", "--find", ".*"))
        self.assertIn("项目名或标题片段", self.cli("list", "--find", "  ", code=2))

    def test_project_with_unreadable_title_is_still_findable_by_its_id(self):
        config = self.root / "projects/News-Summer/project.json"
        config.write_bytes(b"{")
        failed = self.cli("list", "--find", "SUMMer", "--next", code=2)
        self.assertIn("News-Summer  项目配置需要修复", failed)
        self.assertIn("resume News-Summer", failed)
        self.assertIn("project.json", failed)
        self.assertIn("News-Spring", self.cli("list", "--find", "春季"))
        uncertain = self.cli("list", "--find", "sUmmer", "--state", "active", code=2)
        self.assertIn("News-Summer", uncertain)
        self.assertNotIn("News-Spring", uncertain)
        self.assertEqual(config.read_bytes(), b"{")

    def test_partial_matches_never_select_a_project_or_write_a_checkpoint(self):
        state = self.root / "workspace.json"
        before = state.read_bytes()
        records = {path: path.read_bytes() for path in self.root.glob("projects/*/HANDOFF.md")}
        for verb in ("resume", "use"):
            self.assertIn("list --find", self.cli(verb, "春季", code=2))
        output = self.cli("checkpoint", "--project", "春季", "--done", "不能误写", "--checked", "待核对",
                          "--next", "选择完整名称", code=2)
        self.assertIn("list --find", output)
        self.assertEqual(state.read_bytes(), before)
        self.assertEqual(records, {path: path.read_bytes() for path in records})
        self.assertIn("春季校样", self.cli("resume", "春季校样 [A+B]"))


if __name__ == "__main__":
    unittest.main()
