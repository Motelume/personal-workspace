import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ws
import workspace_delivery
import workspace_sources
from workspace_bootstrap import init_workspace


class PublicationContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-pub-context-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "工具与项目"
        init_workspace(ws.ENGINE, self.root)
        self.cli("new", "edits", "--goal", "统计已确定的报名名单")
        self.cli("new", "other", "--goal", "独立项目的进展")
        self.project = self.root / "projects/edits"
        self.archive = self.project / "deliverables"
        self.first = "materials/初稿.txt"
        self.final = "materials/终校.txt"
        (self.project / self.first).write_text("甲\n乙\n丙\n", encoding="utf-8")
        (self.project / self.final).write_text("甲\n乙\n", encoding="utf-8")
        (self.project / "work/人数.txt").write_text("初稿有 3 人", encoding="utf-8")
        self.cli("register", "--project", "edits", "--input", self.first)
        self.cli(*self.rule("使用初稿"))
        self.args = ["publish", "v1", "--project", "edits", "--file", "work/人数.txt", "--registered",
                     "--check", "逐行核对登记的名单", "--note", "本期结果"]

    def rule(self, text):
        return ["checkpoint", "--project", "edits", "--decision-key", "采用名单", "--decision", text,
                "--done", "检查采用名单", "--checked", "已核对原件", "--next", "发布本期人数"]

    def cli(self, *args, cwd=None, code=0):
        output = StringIO()
        with contextlib.chdir(cwd or self.root), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = ws.main(["--root", str(self.root), *args])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def other_writer(self, *args, code=0):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(self.root / "ws.py"), *args],
                                cwd=self.root, encoding="utf-8", capture_output=True, timeout=30,
                                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8"))
        self.assertEqual(result.returncode, code, result.stdout + result.stderr)
        return result.stdout + result.stderr

    @contextlib.contextmanager
    def during_copy(self, action):
        original = workspace_delivery.fingerprint
        invoked = False
        def fingerprint(stream, copy_to=None):
            nonlocal invoked
            if not invoked and copy_to is not None:
                invoked = True
                action()
            return original(stream, copy_to)
        with patch("workspace_delivery.fingerprint", side_effect=fingerprint):
            yield
        self.assertTrue(invoked, "expected two real commands to overlap during staging")

    def manifest(self):
        return json.loads((self.archive / "v1/manifest.json").read_bytes())

    def assert_no_partial_version(self):
        self.assertFalse((self.archive / "v1").exists())
        self.assertFalse(list(self.archive.glob(".pending-*")))

    def test_decisions_and_registered_inputs_are_selected_under_the_same_short_lock(self):
        original = workspace_sources.registered_sources
        calls = 0
        def interleave(project, *, raw=None):
            nonlocal calls
            selected = original(project, raw=raw)
            calls += 1
            if calls == 1:
                refusal = self.other_writer("register", "--project", "edits", "--input", self.final,
                                            "--replaces", self.first, code=2)
                self.assertIn("正在更新工作区", refusal)
                self.assertIn("正在更新工作区", self.other_writer(*self.rule("只用终校"), code=2))
            return selected
        with patch("workspace_sources.registered_sources", side_effect=interleave):
            self.cli(*self.args)
        manifest = self.manifest()
        self.assertEqual([entry["path"] for entry in manifest["sources"]], [self.first])
        self.assertEqual(manifest["decision_snapshot"], {"采用名单": "使用初稿"})
        self.assertEqual(calls, 2)

    def test_authoritative_revision_during_copy_keeps_both_edits_and_aborts_stale_publication(self):
        self.cli(*[arg if arg != "v1" else "v0" for arg in self.args])
        sealed = {p.name: p.read_bytes() for p in (self.archive / "v0").iterdir()}
        def change():
            self.other_writer("register", "--project", "edits", "--input", self.final, "--replaces", self.first)
            self.other_writer(*self.rule("只用终校"))
        with self.during_copy(change):
            self.assertIn("有效登记依据发生变化", self.cli(*self.args, code=2))
        self.assert_no_partial_version()
        (self.project / "work/人数.txt").write_text("终校有 2 人", encoding="utf-8")
        self.cli(*self.args)
        manifest = self.manifest()
        self.assertEqual([entry["path"] for entry in manifest["sources"]], [self.final])
        self.assertEqual(manifest["decision_snapshot"], {"采用名单": "只用终校"})
        self.assertEqual(sealed, {p.name: p.read_bytes() for p in (self.archive / "v0").iterdir()})

    def test_decision_change_during_an_explicit_source_publication_requires_review(self):
        explicit = ["--source", self.first]
        args = self.args.copy()
        args[args.index("--registered"):args.index("--registered")+1] = explicit
        with self.during_copy(lambda: self.other_writer(*self.rule("重新清点有效报名"))):
            self.assertIn("有效约定发生变化", self.cli(*args, code=2))
        self.assert_no_partial_version()

    def test_unrelated_updates_succeed_while_copying_and_do_not_invalidate_the_release(self):
        def change():
            self.other_writer("checkpoint", "--project", "other", "--done", "完成了另一个项目的工作",
                              "--checked", "资料已核对", "--next", "继续独立任务")
            self.other_writer("profile", "edits", "--clear", "settings")
        with self.during_copy(change):
            self.cli(*self.args)
        self.assertIn("另一个项目的工作", self.cli("resume", "other"))
        self.assertEqual(self.manifest()["decision_snapshot"], {"采用名单": "使用初稿"})

    def test_external_project_move_during_copy_cannot_commit_to_the_obsolete_destination(self):
        source = self.base / "原项目"
        moved = self.base / "新位置"
        source.mkdir()
        moved.mkdir()
        self.cli("link", "edits", str(source))
        implicit = self.args.copy()
        del implicit[2:4]
        with self.during_copy(lambda: self.other_writer("link", "edits", str(moved), "--replace")):
            self.cli(*implicit, cwd=source, code=2)
        self.assert_no_partial_version()

    def test_a_competing_same_name_publication_can_only_leave_the_first_complete_copy(self):
        (self.project / "work/先交的报告.txt").write_text("已先交付", encoding="utf-8")
        def compete():
            alternative = self.args.copy()
            alternative[alternative.index("work/人数.txt")] = "work/先交的报告.txt"
            self.other_writer(*alternative)
        with self.during_copy(compete):
            self.assertIn("verify v1 --project edits", self.cli(*self.args, code=2))
        self.assertEqual([row["work_path"] for row in self.manifest()["outputs"]], ["work/先交的报告.txt"])
        self.assertFalse((self.archive / "v1/人数.txt").exists())
        self.assertIn("成果指纹通过", self.cli("verify", "v1", "--project", "edits"))


if __name__ == "__main__":
    unittest.main()
