"""Resume from an external worktree without creating a task for a read-only check."""
import hashlib
import json
import unittest

from test_ws2_runtime import Sandbox
from workspace_connect import is_write


class ConnectionPilot(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.base / "app-hub/dev/.local/preview"
        self.child = self.repo / "src"
        self.child.mkdir(parents=True)
        self.cli("link", "Pilot", self.repo, "--workflow", "code")
        self.cli("connect", "Pilot", "--apply", "--skip-sessions")

    def event_for(self, sid, event, command=""):
        payload = dict(session_id=sid, cwd=str(self.child), hook_event_name=event,
                       tool_name="Bash", tool_input={"command": command})
        return json.loads(self.cli("hook", "codex", "Pilot", cwd=self.child, stdin=json.dumps(payload)))

    def test_read_only_resume_from_nested_worktree(self):
        note = (self.root / "projects/Pilot/HANDOFF.md").read_text(encoding="utf8")
        self.assertIn("首次登记", note)
        self.assertIn(r".\ws.cmd resume Pilot", note)
        self.assertIn("Pilot", self.cli("resume", "--here", cwd=self.child))
        self.cli("resume", "Pilot", "--here", cwd=self.p, code=2)
        self.event_for("reader", "SessionStart")
        for command in ("git --no-optional-locks status --short --branch", "git rev-parse HEAD",
                        "git log -3 --oneline", "git diff --stat b7..HEAD",
                        "Get-Content README.md | Select-Object -First 5",
                        f"& '{self.root / 'ws.cmd'}' resume Pilot --here"):
            self.event_for("reader", "PreToolUse", command)
        self.event_for("reader", "Stop")
        self.assertIn("共 0 项", self.cli("records", "list", "--project", "Pilot"))

    def test_session_list_does_not_mix_two_conversations(self):
        for sid in ("one", "two"):
            self.event_for(sid, "PreToolUse", "Set-Content notes.txt changed")
        self.event_for("one", "Stop")
        key = hashlib.sha256(b"one").hexdigest()[:24]
        scoped = self.cli("records", "list", "--project", "Pilot", "--agent", "codex", "--session", key)
        self.assertIn("共 1 项", scoped)
        self.assertIn("待补交接", scoped)
        self.assertNotIn("进行中", scoped)
        info = self.event_for("one", "SessionStart")["hookSpecificOutput"]["additionalContext"]
        self.assertIn("records list --project Pilot --agent codex --session " + key, info)
        self.assertIn("--record", info)
        self.assertIn("共 2 项", self.cli("records", "list", "--project", "Pilot"))

    def test_handoff_verification_updates_task_without_a_release_version(self):
        task = self.cli("records", "start", "verify", "--project", "Pilot").split()[0]
        (self.child / "sample.txt").write_text("test", encoding="utf8")
        self.cli("checkpoint", "--project", "Pilot", "--record", task, "--done", "sample",
                 "--checked", "check", "--next", "next", "--repo-evidence", "src/sample.txt", "--fingerprint")
        for _ in range(2):
            result = self.cli("verify", "--handoff", "--project", "Pilot", "--record", task, cwd=self.child)
            self.assertIn("1/1", result)
            self.assertNotIn("私人进展记录待核对", result)
        self.assertEqual(1, self.cli("records", "show", task).count("交接依据核验通过"))

    def test_main_checkout_hook_is_scoped_and_reversible(self):
        self.cli("connect", "Pilot", "--remove")
        # Only simulate Git's two pointers. Never touch a real user's checkout.
        main = self.repo.parents[1]
        admin = main / ".git/worktrees/preview"
        admin.mkdir(parents=True)
        pointer = self.repo / ".git"
        pointer.write_text("gitdir: " + admin.as_posix(), encoding="utf8")
        (admin / "commondir").write_text("../..", encoding="utf8")
        (admin / "gitdir").write_text(pointer.as_posix(), encoding="utf8")
        shared = main / ".codex/hooks.json"
        shared.parent.mkdir()
        original = b'{"hooks":{"Stop":[]},"other":"keep"}\n'
        shared.write_bytes(original)
        self.assertIn("--codex-root", self.cli("connect", "Pilot", code=2))
        self.cli("connect", "Pilot", "--codex-root", self.base, "--apply", code=2)
        self.assertEqual(original, shared.read_bytes())
        flags = ("--codex-root", main, "--skip-sessions", "--apply")
        self.cli("connect", "Pilot", *flags)
        self.assertIn("hook codex Pilot", shared.read_text(encoding="utf8"))
        self.assertFalse((self.repo / ".codex/hooks.json").exists())
        self.assertTrue((self.repo / "AGENTS.md").is_file())
        self.cli("connect", "Pilot", "--check")
        self.cli("health")
        self.assertIn("resume Pilot --here", str(self.event_for("pilot", "SessionStart")))
        nested = self.child / "other"
        (nested / ".git").mkdir(parents=True)
        for cwd in (main, self.base, nested):
            for event in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"):
                payload = dict(cwd=str(cwd), session_id="foreign", hook_event_name=event, tool_name="Write",
                               tool_input={"file_path":"scratch.txt"})
                result = self.cli("hook", "codex", "Pilot", cwd=cwd, stdin=json.dumps(payload))
                self.assertEqual({}, json.loads(result))
        oversized = "x" * 2_000_002
        self.assertEqual({}, json.loads(self.cli("hook", "codex", "Pilot", cwd=main, stdin=oversized)))
        self.assertIn("deny", self.cli("hook", "codex", "Pilot", cwd=self.child, stdin=oversized))
        self.assertIn("共 0 项", self.cli("records", "list", "--project", "Pilot"))
        self.cli("connect", "Pilot", "--remove")
        self.assertEqual(original, shared.read_bytes())


class ShellClassifier(unittest.TestCase):
    def test_commands_with_side_effects_still_open_a_task(self):
        for cmd in ("git diff --output=patch.txt", "git status; Set-Content x y",
                    "Get-Content README.md | Set-Content copy.txt", "git log > test.txt",
                    "git add .", "Get-Content $(New-Item a)", "git status && git commit -m update"):
            with self.subTest(cmd=cmd):
                self.assertTrue(is_write({"tool_name": "Bash", "tool_input": {"command": cmd}}))
