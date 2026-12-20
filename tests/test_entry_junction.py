"""A Codex project folder may be a registered Windows junction to its linked checkout."""
import json
import os
import subprocess
import unittest

from test_ws2_runtime import Sandbox
from workspace_runtime import load


@unittest.skipUnless(os.name == "nt", "Windows directory junctions")
class EntryJunction(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.base/"dev"/"real"
        (self.repo/"src").mkdir(parents=True)
        self.entry = self.base/"新项目入口"
        self.cli("link", "Pilot", self.repo, "--workflow", "code")
        self.cli("connect", "Pilot", "--client", "codex", "--apply", "--skip-sessions")
        self.junction(self.entry, self.repo)
        config = self.root/"workspace.json"
        state = json.loads(config.read_bytes())
        state["junctions"] = {"Pilot": str(self.entry)}
        config.write_text(json.dumps(state), encoding="utf8")

    def junction(self, path, target):
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                        "New-Item -ItemType Junction -Path $env:WS_TEST_PATH -Target $env:WS_TEST_DEST | Out-Null"],
                       env={**os.environ, "WS_TEST_PATH": str(path), "WS_TEST_DEST": str(target)}, check=True)
        self.assertTrue(path.samefile(target))
        self.addCleanup(lambda: path.rmdir() if path.exists() else None)

    def test_health_and_connect_check_probe_missing_or_retargeted_entry(self):
        self.assertIn("Pilot", self.cli("health"))
        self.entry.rmdir()
        for args in [("health",), ("connect", "Pilot", "--check")]:
            self.assertIn("入口", self.cli(*args, code=2))
        elsewhere = self.base/"wrong"
        elsewhere.mkdir()
        self.junction(self.entry, elsewhere)
        for args in [("health",), ("connect", "Pilot", "--check")]:
            self.assertIn("入口", self.cli(*args, code=2))
        self.assertTrue(self.entry.samefile(elsewhere))

    def test_routes_to_actual_checkout_only(self):
        self.assertIn("Pilot", self.cli("resume", "--here", cwd=self.entry))
        self.assertIn("Pilot", self.cli("--root", self.root, "sync", "Pilot", "--here", cwd=self.entry/"src"))
        self.cli("sync", "report", "--here", cwd=self.entry, code=2)
        self.cli("link", "other", self.entry, code=2)
        unknown = self.base/"unregistered"
        self.junction(unknown, self.repo)
        self.cli("--root", self.root, "resume", "Pilot", "--here", cwd=unknown, code=2)
        self.cli("resume", "--here", cwd=unknown, code=2)
        (self.repo/"src"/".git").mkdir()
        self.cli("sync", "Pilot", "--here", cwd=self.entry/"src", code=2)
        self.cli("resume", "Pilot", "--here", cwd=self.entry/"src", code=2)

    def test_redirect_and_nested_link_cannot_change_the_target(self):
        elsewhere = self.base/"other"
        elsewhere.mkdir()
        self.junction(self.repo/"src"/"external", elsewhere)
        self.cli("resume", "--here", cwd=self.entry/"src"/"external", code=2)
        self.entry.rmdir()
        self.junction(self.entry, elsewhere)
        self.cli("--root", self.root, "sync", "Pilot", "--here", cwd=self.entry, code=2)
        self.cli("resume", "--here", cwd=self.entry, code=2)
        self.assertIn("Pilot", self.cli("resume", "--here", cwd=self.repo))

    def test_alias_and_canonical_paths_conflict_on_the_same_file(self):
        def write(sid, cwd, target):
            msg = dict(cwd=str(cwd), hook_event_name="PreToolUse", session_id=sid,
                       tool_name="Write", tool_input=dict(file_path=str(target)))
            return self.cli("--root", self.root, "hook", "codex", "Pilot", stdin=json.dumps(msg), cwd=cwd)
        self.assertEqual({}, json.loads(write("one", self.entry/"src", "file.txt")))
        self.assertEqual({}, json.loads(write("one", self.repo, self.entry/"src"/"next.txt")))
        key, = load(self.root, "records/tasks.json")
        self.assertIn(key, write("two", self.repo, "src/file.txt"))
        self.assertIn(key, write("two", self.entry, "src/next.txt"))
        self.assertIn("deny", write("one", self.entry, "../other.txt"))
        self.assertIn("deny", write("one", self.entry, self.entry/".git"/"config"))
        self.assertEqual({"src/file.txt", "src/next.txt"}, set(load(self.root, "records/tasks.json")[key]["targets"]))

    def test_only_listed_entry_can_receive_updates_or_open_tasks(self):
        self.cli("records", "start", "internal-progress", "--agent", "codex", "--project", "Pilot")
        unknown = self.base/"unknown"
        nested = self.repo/"another-src"
        self.junction(unknown, self.repo)
        self.junction(nested, self.repo/"src")

        def send(cwd, event):
            msg = dict(cwd=str(cwd), hook_event_name=event, session_id="probe", tool_name="Bash",
                       tool_input={"command": "build"})
            return json.loads(self.cli("--root", self.root, "hook", "codex", "Pilot",
                                       stdin=json.dumps(msg), cwd=cwd))
        for cwd in (unknown, self.entry/"another-src"):
            for event in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"):
                self.assertNotIn("additionalContext", str(send(cwd, event)))
        self.assertEqual(1, len(load(self.root, "records/tasks.json")))
        self.assertIn("internal-progress", str(send(self.entry, "SessionStart")))
        self.assertEqual({}, send(self.entry, "UserPromptSubmit"))
        self.assertEqual({}, send(self.entry, "PreToolUse"))
        self.assertEqual({}, send(self.entry, "Stop"))
        self.assertEqual({"active", "review"}, {t["state"] for t in load(self.root, "records/tasks.json").values()})

    def test_unlink_forgets_entry_but_preserves_both_folders(self):
        self.cli("connect", "Pilot", "--remove")
        self.cli("unlink", "Pilot")
        self.assertNotIn("Pilot", json.loads((self.root/"workspace.json").read_bytes()).get("junctions", {}))
        self.assertTrue(self.entry.samefile(self.repo))
