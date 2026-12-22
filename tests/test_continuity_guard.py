"""Interrupted turns, takeover and path claims in a disposable workspace."""
import json
import re

from test_ws2_runtime import Sandbox
from workspace_runtime import load


class Continuity(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")

    def event(self, turn, event="PreToolUse", sid="a", path="work/report", **extra):
        row = dict(cwd=str(self.p), session_id=sid, turn_id=turn, hook_event_name=event,
                   tool_name="Write", tool_input={"file_path": path})
        row.update(extra)
        return json.loads(self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(row)))

    def current(self):
        return next(iter(load(self.root, "records/tasks.json").values()))

    def test_interrupted_first_edit_and_late_stop(self):
        self.event("one")
        (self.p / "work/report").write_text("v1")
        self.assertIn("deny", str(self.event("two")))
        self.assertEqual(self.current()["attempts"], 1)
        self.assertEqual("block", self.event("two", "Stop").get("decision"))
        self.event("one", "Stop", stop_hook_active=True)
        self.assertEqual("active", self.current()["state"])
        self.cli("records", "progress", self.current()["id"], "--text", "已复读", "--next", "核验")
        self.assertNotIn("deny", str(self.event("three")))

    def test_shell_cannot_replace_interrupted_edit_in_new_turn(self):
        self.event("one")
        (self.p / "work/report").write_text("v1")
        self.assertNotIn("deny", str(self.event("two", tool_name="PowerShell",
                                                 tool_input={"command": "Get-Content work/report"})))
        shell = self.event("two", tool_name="PowerShell", tool_input={"command": "Set-Content work/report v2"})
        self.assertIn("deny", str(shell))
        self.assertIn("deny", str(self.event("two")))
        self.assertEqual(1, self.current()["attempts"])

    def test_interrupted_repair_no_overwrite(self):
        self.event("one")
        (self.p / "work/report").write_text("v1")
        self.assertEqual("block", self.event("one", "Stop").get("decision"))
        self.assertIn("deny", str(self.event("two")))
        self.assertIn("deny", str(self.event("two", sid="b")))

    def test_noop_not_left_as_permanent_claim(self):
        self.event("one")
        self.event("one", "Stop")
        self.assertEqual("archived", self.current()["state"])
        self.cli("records", "start", "不可跳过前置任务", "--after", self.current()["id"], code=2)
        self.assertNotIn("deny", str(self.event("two", sid="b")))

    def test_noop_cannot_release_waiting_dependents(self):
        self.event("one")
        key = self.current()["id"]
        dep = self.cli("records", "start", "依赖前序复核", "--after", key).split()[0]
        self.event("one", "Stop")
        self.assertEqual("review", load(self.root, "records/tasks.json")[key]["state"])
        self.cli("records", "resume", dep, code=2)

    def test_takeover_expires_when_other_dialog_updates_decision(self):
        self.event("one")
        key = self.current()["id"]
        def code():
            return re.search("--seen ([a-f0-9]+)", self.cli("records", "show", key))[1]
        old = code()
        self.cli("checkpoint", "--project", "report", "--done", "初验", "--checked", "人工核对",
                 "--next", "复算", "--decision-key", "口径", "--decision", "合并两个观测值")
        self.assertNotEqual(old, code())
        args = ("records", "recover", key, "--project", "report", "--agent", "codex",
                "--session", "replacement", "--confirm-stopped", "--text", "确认原会话停止", "--seen")
        self.cli(*args, old, code=2)
        self.cli(*args, code())

    def test_conflict_on_parent_component(self):
        self.event("one")
        self.assertIn("deny", str(self.event("two", sid="b", path="work/report/v1")))
        self.assertNotIn("deny", str(self.event("two", sid="b", path="work/report2/v1")))
        self.assertIn("deny", str(self.event("three", sid="c", path="work/report2")))
