"""Unattended changes that have no task row must still reach existing readers."""
import os
import subprocess
import test_dialog_sync
from test_ws2_runtime import Sandbox


class ProjectUpdates(Sandbox):
    hook = test_dialog_sync.DialogSync.hook
    start = test_dialog_sync.DialogSync.start

    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--apply", "--skip-sessions")

    def test_checkpoint_without_task_reaches_both_sessions_once(self):
        for who in ("a", "b"):
            self.hook(who, "SessionStart")
        self.cli("checkpoint", "--done", "PRIVATE_REPORT", "--checked", "实测", "--next", "PRIVATE_PLAN",
                 "--decision-key", "scope", "--decision", "PRIVATE_DECISION")
        for who in ("a", "b"):
            sent = self.hook(who).get("additionalContext", "")
            self.assertIn("resume report --here --smart", sent)
            self.assertNotIn("PRIVATE_", sent)
            self.assertEqual({}, self.hook(who))
        self.hook("c", "SessionStart")
        self.assertEqual({}, self.hook("c"))
        self.assertNotIn("PRIVATE_", (self.data / "cache/dialogs-report.json").read_text(encoding="utf8"))

    def test_file_edit_old_plan_and_published_version(self):
        key = self.start("author", "复算")
        self.cli("records", "progress", key, "--text", "已算", "--next", "OLD_TODO")
        self.hook("reader", "SessionStart")
        (self.p / "TASK.md").write_text("新目标", encoding="utf8")
        sent = self.hook("reader", "PreToolUse", tool_name="Bash", tool_input={"command":"git status"})
        self.assertIn("项目资料已更新", str(sent))
        self.assertNotIn("OLD_TODO", str(sent))
        self.assertNotIn("OLD_TODO", self.cli("sync", "report"))
        self.assertEqual({}, self.hook("reader"))
        self.cli("records", "progress", key, "--text", "按新范围核算", "--next", "NEW_TODO")
        self.assertIn("NEW_TODO", str(self.hook("reader")))
        (self.p / "work/report.md").write_text("结论", encoding="utf8")
        (self.p / "materials/in").write_text("依据", encoding="utf8")
        self.cli("register", "--input", "materials/in")
        self.hook("reader")
        self.cli("publish", "v1", "--file", "work/report.md", "--registered", "--check", "已核对", "--note", "初稿")
        self.assertIn("正式成果", str(self.hook("reader")))
        self.assertEqual({}, self.hook("reader"))

    def test_branch_change_prompt_not_noisy_worktree_edits(self):
        def git(*args):
            env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
            env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            result = subprocess.run(["git", *args], cwd=self.p, capture_output=True, timeout=10, env=env)
            self.assertEqual(result.returncode, 0, result.stderr)
        git("init", "-b", "trial")
        self.hook("reader", "SessionStart")
        (self.p / "work/untitled").write_text("草稿", encoding="utf8")
        self.assertEqual({}, self.hook("reader"))
        git("symbolic-ref", "HEAD", "refs/heads/second")
        self.assertIn("Git 分支或提交", str(self.hook("reader")))
        self.assertEqual({}, self.hook("reader"))

    def test_live_evidence_and_contents_of_published_files_change_without_new_versions(self):
        output = self.p / "work/private-final.txt"
        source = self.p / "materials/private-count.txt"
        output.write_bytes(b"v1")
        source.write_bytes(b"10")
        self.cli("checkpoint", "--done", "复核", "--checked", "首版", "--next", "读者确认",
                 "--evidence", "work/private-final.txt", "--fingerprint")
        self.cli("register", "--input", "materials/private-count.txt")
        self.cli("publish", "v1", "--file", "work/private-final.txt", "--registered", "--check", "已对照",
                 "--note", "第一版")
        self.hook("reader", "SessionStart")
        release = self.p / "deliverables/v1/private-final.txt"
        for path, label in ((output, "交接依据"), (source, "成果依据"), (release, "成果依据")):
            with self.subTest(path=path.name, label=label):
                self.assertTrue(path.is_file())
                stamp = path.stat().st_mtime_ns
                path.write_bytes(b"99")
                os.utime(path, ns=(stamp, stamp + 2_000_000_000))
                msg = str(self.hook("reader"))
                self.assertIn(label, msg)
                self.assertIn("勿沿用", msg)
                self.assertNotIn("private-", msg)
                self.assertEqual({}, self.hook("reader"))
        self.assertNotIn("private-", (self.data / "cache/dialogs-report.json").read_text(encoding="utf8"))

    def test_linked_reference_deleted_in_open_dialog(self):
        self.cli("connect", "report", "--remove")
        folder = self.base / "外部 项目"
        folder.mkdir()
        evidence = folder / "数值.txt"
        evidence.write_bytes(b"19")
        self.cli("link", "report", folder)
        self.cli("connect", "report", "--apply", "--skip-sessions")
        self.p = folder
        self.cli("checkpoint", "--done", "核实", "--checked", "计算", "--next", "检验",
                 "--repo-evidence", evidence.name, "--fingerprint")
        self.hook("reader", "SessionStart")
        evidence.unlink()
        self.assertIn("交接依据", str(self.hook("reader")))
        self.assertEqual({}, self.hook("reader"))

    def test_overflow_explained_once_without_hiding_other_notifications(self):
        opts = []
        for n in range(65):
            name = f"work/{n}.txt"
            (self.p / name).write_bytes(b"19")
            opts.extend(("--evidence", name))
        self.cli("checkpoint", "--done", "核实", "--checked", "计算", "--next", "检验", *opts, "--fingerprint")
        self.assertIn("未覆盖全部依据", str(self.hook("a", "SessionStart")))
        self.assertEqual({}, self.hook("a"))
        (self.p / "work/0.txt").unlink()
        self.assertIn("交接依据", str(self.hook("a")))
        self.assertEqual({}, self.hook("a"))
        self.start("b", "校对文案")
        self.assertIn("校对文案", str(self.hook("a")))
