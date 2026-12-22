"""Local-only privacy boundaries and a Codex entrance above a checkout."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import unittest
from urllib.parse import quote

from test_ws2_runtime import Sandbox
from workspace_privacy import Policy


@unittest.skipUnless(shutil.which("git"), "needs Git")
class Managed(Sandbox):
    def setUp(self):
        super().setUp()
        self.entry = self.base / "入口 2"
        self.repo = self.entry / "nested"
        self.sibling = self.entry / "separate"
        self.sibling.mkdir(parents=True)
        self.git(self.base, "init", "-q", "-b", "main", self.repo)
        (self.repo / "AGENTS.md").write_text("original")
        self.cli("link", "StudyKit", self.repo, "--workflow", "code")
        self.cli("setup")

    def git(self, cwd, *args, fail=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
        out = subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org", *args],
                             cwd=cwd, capture_output=True, env=env, timeout=20)
        self.assertEqual(out.returncode == 0, not fail, out.stderr)
        return out.stderr.decode("utf8", "replace")

    def test_entry_and_neighbors(self):
        self.cli("connect", "StudyKit", "--client", "codex", "--codex-entry", self.entry,
                 "--apply", "--skip-sessions")
        self.cli("connect", "StudyKit", "--check")
        self.cli("health")
        for cwd in (self.entry, self.repo):
            self.assertIn("StudyKit", self.cli("resume", "--here", "--smart", cwd=cwd))
            self.assertIn("StudyKit", self.cli("sync", "--here", cwd=cwd))
        self.cli("resume", "--here", cwd=self.sibling, code=2)
        self.cli("resume", cwd=self.sibling, code=2)
        self.cli("records", "start", "错误位置", cwd=self.sibling, code=2)
        self.cli("records", "list", cwd=self.sibling, code=2)
        self.assertIn("尚无提交", self.cli("resume", "--here", "--smart", cwd=self.entry))
        def send(cwd, event, path=None):
            msg = dict(cwd=str(cwd), session_id="fixture", hook_event_name=event, turn_id="a",
                       tool_name="Write", tool_input={"file_path":path})
            return json.loads(self.cli("hook", "codex", "StudyKit", stdin=json.dumps(msg), cwd=cwd))
        self.assertIn("nested", str(send(self.entry, "SessionStart")))
        self.assertEqual({}, send(self.sibling, "SessionStart"))
        self.assertIn("deny", str(send(self.entry, "PreToolUse", "separate/file")))
        self.assertNotIn("deny", str(send(self.entry, "PreToolUse", "nested/file")))
        self.assertIn("file", self.cli("sync", "--here", cwd=self.repo))
        self.cli("connect", "StudyKit", "--remove")
        self.assertFalse((self.entry / "AGENTS.md").exists())
        self.assertFalse((self.repo / ".codex/hooks.json").exists())
        self.assertEqual((self.repo / "AGENTS.md").read_text(), "original")
        self.cli("resume", "--here", cwd=self.entry, code=2)

    def test_reject_wrong_or_git_parent(self):
        args = ("connect", "StudyKit", "--client", "codex", "--apply", "--skip-sessions", "--codex-entry")
        self.cli(*args, self.sibling, code=2)
        self.git(self.entry, "init", "-q")
        self.cli(*args, self.entry, code=2)
        self.assertFalse((self.entry / ".codex/hooks.json").exists())

    def test_project_exemption_cannot_cross_boundaries(self):
        self.cli("privacy", "install", "--project", "StudyKit", "--apply")
        cfg = self.data / "privacy/projects/StudyKit.json"
        cfg.parent.mkdir(parents=True)
        cfg.write_text(json.dumps(dict(allow_own_name=True, terms=["PrivateAlias"], aliases=["StudyLab"])))
        (self.repo / "item").write_text("StudyKit")
        self.git(self.repo, "add", "item")
        self.git(self.repo, "commit", "-qm", "fixture")
        self.cli("privacy", "check", "--project", "StudyKit")
        (self.repo / "private").write_text("study-lab")
        self.cli("privacy", "check", "--project", "StudyKit", "--file", "private", code=2)
        (self.p / "work/demo").write_text("study-lab")
        self.cli("privacy", "check", "--project", "report", "--file", "work/demo", code=2)
        (self.p / "work/demo").write_text("study-kit")
        self.cli("privacy", "check", "--project", "report", "--file", "work/demo", code=2)
        (self.repo / "item").write_text("private_alias")
        self.cli("privacy", "check", "--project", "StudyKit", "--file", "item", code=2)
        bare = self.base / "sink.git"
        self.git(self.base, "init", "--bare", "-q", bare)
        self.git(self.repo, "push", bare, "main")
        self.git(self.repo, "commit", "-qam", "next")
        self.assertIn("禁用词", self.git(self.repo, "push", bare, "main", fail=True))
        cfg.write_text('{"block_push":true}')
        self.assertIn("禁止推送", self.git(self.repo, "push", bare, "main", fail=True))
        cfg.write_text('{"allow_own_name":"no"}')
        self.cli("privacy", "check", "--project", "StudyKit", code=2)

    def test_encoded_private_names_and_contact_boundaries(self):
        rules = Policy(["内部练习"])
        for note in ["person@" + "实验室.cn", quote("内部练习"), json.dumps("内部练习"), "联系person@" + "example.test即可"]:
            self.assertIsNotNone(rules.reason(note))
        self.assertIsNone(rules.reason("测试用test@example.org即可"))
