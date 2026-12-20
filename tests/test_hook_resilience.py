"""Only disposable installed hooks. Failure data must never turn into context or permission."""
import json
from test_ws2_runtime import Sandbox


class HookResilience(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")

    def hook(self, kind, *, sid="reader", **kwargs):
        payload = dict(session_id=sid, cwd=str(self.p), hook_event_name=kind, **kwargs)
        result = self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))
        return json.loads(result).get("hookSpecificOutput", {})

    def shell(self, command, **kwargs):
        return self.hook("PreToolUse", tool_name="Bash", tool_input={"command": command}, **kwargs)

    def test_corrupt_task_log_preserves_read_access_and_refuses_unchecked_edits(self):
        ledger = self.data / "records/tasks.json"
        ledger.parent.mkdir(exist_ok=True)
        for content in (b'{"PRIVATE":', b'["PRIVATE"]', b'{"bad":{}}'):
            ledger.write_bytes(content)
            start = self.hook("SessionStart")
            self.assertIn("核对", start["additionalContext"])
            self.assertNotIn("PRIVATE", str(start))
            self.assertNotIn("permissionDecision", self.shell("git status"))
            self.assertNotIn("permissionDecision", self.hook("UserPromptSubmit"))
            self.assertEqual({}, self.hook("Stop"))
            self.assertEqual("deny", self.hook("PreToolUse", tool_name="Write",
                                             tool_input={"file_path": "work/a"})["permissionDecision"])
            self.assertEqual(content, ledger.read_bytes())

    def test_bad_optional_cursor_does_not_break_project_or_allow_overlaps(self):
        cursor = self.data / "cache/dialogs-report.json"
        cursor.parent.mkdir(exist_ok=True)
        cursor.write_bytes(b'{"bad":')
        self.assertIn("核对", self.hook("SessionStart")["additionalContext"])
        self.assertNotIn("deny", str(self.shell("git status")))
        self.assertEqual(b'{"bad":', cursor.read_bytes())
        self.assertNotIn("deny", str(self.hook("PreToolUse", tool_name="Write",
                                              tool_input={"file_path": "work/first"})))
        self.assertIn("deny", str(self.hook("PreToolUse", sid="other", tool_name="Write",
                                           tool_input={"file_path": "work/first"})))

    def test_corrupt_binding_or_workspace_returns_valid_hook_json(self):
        for path in (self.data / "backups/connections/report.json", self.root / "workspace.json"):
            original = path.read_bytes()
            path.write_bytes(b'{"PRIVATE":')
            self.assertNotIn("PRIVATE", str(self.hook("SessionStart")))
            self.assertNotIn("deny", str(self.shell("git status")))
            self.assertIn("deny", str(self.shell("Set-Content work/test changed")))
            self.assertIn("deny", str(self.shell("ws.cmd publish v1")))
            self.assertEqual({}, self.hook("Stop"))
            self.assertEqual(b'{"PRIVATE":', path.read_bytes())
            path.write_bytes(original)

    def test_helper_gets_only_review_instructions(self):
        context = self.hook("SessionStart", agent_id="helper")["additionalContext"]
        self.assertIn("只读", context)
        self.assertNotIn("records start", context)
        self.assertNotIn("records recover", context)
        for command in ("ws.cmd publish v1", r".\ws.cmd records start bad", "ws.cmd knowledge keep id --confirm",
                        'py -3 -X utf8 -B "D:/demo/ws.py" --root "D:/demo" checkpoint --done abc',
                        'ws.cmd agent report id --confirm', "ws.cmd sync report; ws.cmd publish v1"):
            self.assertIn("deny", str(self.shell(command, agent_id="helper")), command)
        for command in ("git diff", "ws.cmd sync report", "ws.cmd agent board --task k",
                        "ws.cmd agent report j --task k --session helper --result fail --text test"):
            self.assertNotIn("deny", str(self.shell(command, agent_id="helper")), command)
        self.assertFalse((self.data / "records/tasks.json").exists())

    def test_missing_receipt_does_not_block_reads_or_mislabel_events(self):
        path = self.data / "backups/connections/report.json"
        path.unlink()
        for content in (None, b"{}", b'{"status": "installed"}'):
            if content is not None:
                path.write_bytes(content)
            for event in ("SessionStart", "UserPromptSubmit"):
                result = self.hook(event)
                self.assertEqual(event, result["hookEventName"])
                self.assertIn("health", result["additionalContext"])
            self.assertNotIn("deny", str(self.shell("git status")))
            self.assertIn("deny", str(self.shell("Set-Content work/test changed")))
            self.assertEqual({}, self.hook("Stop"))
            self.assertEqual(content, path.read_bytes() if path.exists() else None)
        self.assertFalse((self.data / "records/tasks.json").exists())

    def test_quoted_secrets_do_not_cross_dialogs(self):
        sid = "writer"
        key = self.cli("records", "start", '标题 {"token":"LOCAL_ONLY_TITLE"}', "--agent", "codex",
                       "--session", sid).split()[0]
        self.cli("records", "progress", key, "--text",
                 '已核对 password="fake LOCAL_ONLY_TEXT" 和 Authorization: Bearer LOCAL_ONLY_BEARER',
                 "--next", "继续检查 'api_key': 'LOCAL_ONLY_STEP'")
        for text in (self.cli("sync", "report"), self.cli("resume", "--smart"), str(self.hook("SessionStart")),
                     str(self.hook("UserPromptSubmit", sid="new"))):
            self.assertIn("已核对", text)
            self.assertNotIn("LOCAL_ONLY", text)
            self.assertIn("已隐藏", text)

    def test_malformed_shell_does_not_silently_count_as_read_only(self):
        for tool in ("shell_command", "Bash", "PowerShell"):
            for obj in ({"cmd": "Set-Content work/a x"}, {}, {"command": " "}):
                out = self.hook("PreToolUse", agent_id="helper", tool_name=tool, tool_input=obj)
                self.assertEqual("deny", out.get("permissionDecision"))
        self.assertFalse((self.data / "records/tasks.json").exists())
