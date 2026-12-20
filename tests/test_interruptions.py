"""Exercise actual hooks, not handcrafted task snapshots."""
import json
import re
from test_ws2_runtime import Sandbox
from workspace_runtime import identity


class Interruptions(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--apply", "--skip-sessions")
        self.path = self.p / "work/file.txt"
        self.path.write_bytes(b"v1")
        self.key = self.cli("records", "start", "校对", "--agent", "codex",
                            "--session", identity("writer")[:24], "--path", "work/file.txt").split()[0]
        self.cli("records", "progress", self.key, "--text", "初稿通过", "--next", "按第一稿发布")

    def event(self, sid="writer", event="PreToolUse", turn="one", shell=False):
        payload = dict(session_id=sid, cwd=str(self.p), hook_event_name=event, turn_id=turn,
                       tool_name="Bash" if shell else "Write",
                       tool_input={"command": "echo new > work/file.txt"} if shell else {"file_path": "work/file.txt"})
        return json.dumps(json.loads(self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))), ensure_ascii=False)

    def test_no_stop_consistent_for_new_existing_reader_and_repair(self):
        self.event("reader", "SessionStart")
        self.event()
        self.path.write_bytes(b"v2")
        for view in [self.cli("sync", "report"), self.event("reader", "UserPromptSubmit"),
                     self.event("new", "SessionStart"), self.cli("records", "show", self.key),
                     self.cli("today"), self.cli("resume", "--smart")]:
            self.assertNotIn("按第一稿发布", view)
            self.assertIn("文件变化", view)
        self.assertEqual({}, json.loads(self.event("reader", "UserPromptSubmit")))
        for _ in range(2):
            self.assertIn("deny", self.event(turn="next"))
        self.assertEqual({}, json.loads(self.event(event="Stop", turn="one")))
        self.assertIn("block", self.event(event="Stop", turn="next"))
        self.cli("records", "progress", self.key, "--text", "已修订", "--next", "复核第二稿")
        self.assertIn("复核第二稿", self.event("reader", "UserPromptSubmit"))
        self.assertEqual({}, json.loads(self.event("reader", "UserPromptSubmit")))

    def test_files_change_after_stop_and_explicit_pause_controls_sync(self):
        self.event()
        self.path.write_bytes(b"v2")
        self.cli("records", "progress", self.key, "--text", "已修订", "--next", "核对第二稿")
        self.event(event="Stop")
        self.assertIn("核对第二稿", self.cli("sync", "report"))
        self.cli("state", "report", "--set", "paused", "--reason", "等回执")
        self.assertNotIn("核对第二稿", self.cli("sync", "report"))
        self.assertIn("等回执", self.event("reader", "SessionStart"))
        self.assertNotIn("核对第二稿", self.cli("today"))
        self.assertNotIn("核对第二稿", self.cli("records", "list"))
        self.cli("state", "report", "--set", "active")
        self.path.write_bytes(b"v3")
        self.assertNotIn("核对第二稿", self.cli("sync", "report"))
        self.assertIn("文件变化", self.event("reader", "UserPromptSubmit"))
        self.assertTrue(json.loads(self.cli("resume", "--json"))["tasks"][0]["gap"])

    def test_new_plan_is_included_before_recording_baseline(self):
        self.cli("records", "progress", self.key, "--text", "换范围", "--next", "提交草稿",
                 "--path", "work/revised.txt")
        self.path.write_bytes(b"outside new plan")
        self.assertIn("提交草稿", self.cli("sync", "report"))
        (self.p/"work/revised.txt").write_bytes(b"v2")
        self.assertNotIn("提交草稿", self.cli("sync", "report"))

    def test_shell_token_and_pause_preserve_gap(self):
        self.event(shell=True)
        self.path.write_bytes(b"v2")
        report = self.cli("records", "show", self.key)
        self.assertIn("内容已变", report)
        def recover(token, code):
            self.cli("records", "recover", self.key, "--agent", "codex", "--project", "report",
                     "--session", identity("replacement")[:24], "--confirm-stopped",
                     "--text", "确认已停止，核对文件", "--seen", re.search(r"--seen (\w+)", token)[1], code=code)
        self.path.write_bytes(b"v3")
        recover(report, 2)
        recover(self.cli("records", "show", self.key), 0)
        self.cli("records", "wait", self.key, "--text", "等回复", "--waiting-for", "user")
        self.assertIn("等待用户决定", self.cli("today"))
        self.cli("records", "resume", self.key)
        self.assertNotIn("按第一稿发布", self.cli("sync", "report"))
        self.cli("records", "check", self.key, "--text", "v3")
        self.path.write_bytes(b"v4")
        self.assertIn("核验后文件已变化", self.cli("records", "finish", self.key, code=2))
        self.cli("records", "check", self.key, "--text", "v4")
        self.cli("records", "finish", self.key)

    def test_legacy_hold_and_explicit_status_disagreement(self):
        self.cli("new", "old")
        self.cli("checkpoint", "--done", "封存", "--checked", "已核对", "--next", "工作已暂停。恢复后再试")
        self.assertIn("核对登记状态", self.cli("resume", "old", "--smart"))
        cfg = self.root / "projects/old/project.json"
        obj = json.loads(cfg.read_bytes())
        del obj["project_state"]
        cfg.write_text(json.dumps(obj), encoding="utf8")
        before = cfg.read_bytes()
        view = json.loads(self.cli("resume", "old", "--json"))
        self.assertIsNone(view["status"])
        self.assertEqual("hold", view["mode"])
        self.assertNotIn("old", self.cli("list", "--state", "active"))
        self.assertIn("先确认是否恢复", self.cli("today").split("状态未登记（1）")[1])
        self.assertEqual(before, cfg.read_bytes())
        self.cli("state", "old", "--set", "active")
        self.cli("checkpoint", "--done", "已恢复", "--checked", "核对完毕", "--next", "继续审查")
        self.assertEqual("plan", json.loads(self.cli("resume", "old", "--json"))["mode"])

    def test_explicit_dependencies_and_waiting_condition(self):
        for kind, label in (("materials", "等待材料"), ("dialog", "等待其他对话")):
            self.cli("records", "wait", self.key, "--waiting-for", kind, "--text", "等待")
            self.assertIn(label, self.cli("today"))
            self.assertIn(label, self.cli("resume", "--smart"))
            self.cli("records", "resume", self.key)
        self.cli("records", "pause", self.key)
        self.assertNotIn("按第一稿发布", self.cli("sync", "report"))
