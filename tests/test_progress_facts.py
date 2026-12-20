"""A plan, a write attempt, a file delta and an official version are separate facts."""
import json
from test_ws2_runtime import Sandbox
from workspace_runtime import identity


class ProgressFacts(Sandbox):
    def test_sync_tracks_only_observed_results_and_publication_history(self):
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")
        target = "work/纪要.txt"
        key = self.cli("records", "start", "整理纪要", "--agent", "codex", "--session", identity("A")[:24],
                       "--path", target).split()[0]
        self.assertIn("计划文件", self.cli("sync"))
        payload = dict(cwd=str(self.p), session_id="A", hook_event_name="PreToolUse", tool_name="Write",
                       tool_input=dict(file_path=target, content="PRIVATE_TEXT"))
        self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))
        attempt = self.cli("sync")
        self.assertIn("尝试编辑", attempt)
        self.assertNotIn("已新增", attempt)
        self.assertNotIn("交付历史", attempt)
        (self.p/target).write_text("PRIVATE_TEXT")
        self.cli("records", "progress", key, "--text", "校对完成", "--next", "核实姓名")
        observed = self.cli("sync")
        self.assertIn("已新增", observed)
        self.assertIn("已新增", self.cli("resume", "--smart"))
        self.assertNotIn("PRIVATE_TEXT", observed)
        self.assertNotIn("交付历史", observed)
        (self.p / "materials/input").write_text("raw")
        self.cli("register", "--input", "materials/input")
        self.cli("publish", "report-v1", "--file", target, "--check", "重算", "--note", "可复查",
                 "--registered", "--record", key)
        self.cli("records", "check", key, "--text", "工作稿已核实")
        self.cli("records", "finish", key, "--text", "交回")
        log = self.cli("sync")
        self.assertIn("交付历史", log)
        self.assertIn("report-v1", log)
        self.assertNotIn("核实姓名", log)
        (self.p / "materials/input").write_text("new")
        self.assertIsNone(json.loads(self.cli("resume", "--json"))["release"]["version"])
