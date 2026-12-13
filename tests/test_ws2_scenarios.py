"""End-to-end continuation after changes, plus negative checks at the project boundary."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import unittest
from test_ws2_runtime import Sandbox
from workspace_runtime import load


class Rehearsals(Sandbox):
    def test_changed_basis_in_new_conversation(self):
        self.cli("setup")
        self.cli("new", "orders", "--workflow", "code")
        p = self.root / "projects/orders"
        (p / "materials/v1.txt").write_text("A\nA\nB\n")
        self.cli("register", "--input", "materials/v1.txt")
        self.cli("checkpoint", "--done", "收到原件", "--checked", "3行", "--next", "按行计算",
                 "--decision-key", "计数", "--decision", "每行一单")
        (p / "work/answer.txt").write_text("3")
        self.cli("checkpoint", "--done", "完成草稿", "--checked", "三行三单", "--next", "发布",
                 "--evidence", "materials/v1.txt", "--fingerprint")
        self.cli("publish", "v1", "--file", "work/answer.txt", "--registered", "--check", "3", "--note", "初版")
        sealed = {f.name:f.read_bytes() for f in (p / "deliverables/v1").iterdir()}
        (p / "materials/v2.txt").write_text("A\nA\nD\nD\n")
        self.cli("register", "--input", "materials/v2.txt", "--replaces", "materials/v1.txt")
        self.cli("checkpoint", "--done", "收到新版", "--checked", "四行", "--next", "重新计算",
                 "--decision-key", "计数", "--decision", "按编号去重")
        self.cli("use", "report")
        report = self.cli("context", cwd=p / "work")
        for token in ("按编号去重", "materials/v2.txt", "deliverables/v1", "重新计算"):
            self.assertIn(token, report)
        self.assertLessEqual(len(self.cli("context", "--budget", "500", cwd=p).strip()), 500)
        final = len(set((p / "materials/v2.txt").read_text().splitlines()))
        self.assertEqual(final, 2)
        (p / "work/answer.txt").write_text(str(final))
        self.cli("publish", "v2", "--file", "work/answer.txt", "--registered", "--check", "2", "--note", "修订", cwd=p)
        self.assertIn("v2", self.cli("workflow", "check", "--project", "orders"))
        self.assertEqual(sealed, {f.name:f.read_bytes() for f in (p / "deliverables/v1").iterdir()})

    def test_task_scope_across_directories(self):
        self.cli("new", "code")
        key = self.cli("records", "start", "代码项目").split()[0]
        self.cli("records", "check", key, "--text", "核验", cwd=self.p, code=2)
        self.cli("records", "start", "跨项目依赖", "--after", key, cwd=self.p, code=2)
        self.cli("checkpoint", "--record", key, "--done", "完成", "--checked", "通过", "--next", "复核",
                 cwd=self.p, code=2)
        self.assertNotIn("核验", self.cli("records", "show", key))

    def test_hook_without_stop_and_recovery(self):
        self.cli("connect", "report", "--apply", "--skip-sessions")
        self.event()
        rows = load(self.root, "records/tasks.json")
        task = next(iter(rows))
        self.assertIn(task, self.cli("resume", "report", "--here", cwd=self.p))
        self.cli("changes", "plan", "--task", task, "--path", "work/allow.txt")
        self.assertIn("deny", self.event(target="work/other.txt"))
        self.assertIn("deny", self.event(target="project.json"))
        self.assertNotIn("deny", self.event(target="work/allow.txt"))
        self.cli("records", "pause", task)
        self.assertIn("deny", self.event(target="work/allow.txt"))
        self.cli("records", "resume", task)
        self.assertNotIn("deny", self.event(target="work/allow.txt"))
        self.assertEqual(1, len(load(self.root, "records/tasks.json")))

    def test_managed_skill_flags_and_recovery(self):
        args = ("skill", "init", "review", "--description", "review", "--apply")
        self.cli(*args)
        self.cli("profile", "report", "--add", "skills", "review")
        self.cli("skill", "disable", "review")
        self.assertIn("已停用", self.cli("resume"))
        self.cli("skill", "enable", "review")
        self.assertIn("SKILL.md", self.cli("resume"))
        source = self.root / "skills/review/SKILL.md"
        first = source.read_bytes()
        source.write_bytes(first+b"v2")
        self.cli("skill", "update", "review", "--apply")
        key = self.cli("skill", "versions", "review").split()[0]
        (self.data / "backups/skills/review" / key / "SKILL.md").write_bytes(first+b"broken")
        self.cli("skill", "restore", "review", "--version", key, "--apply", code=2)
        self.assertEqual(source.read_bytes(), first+b"v2")

    @unittest.skipUnless(shutil.which("git"), "Git required")
    def test_local_git_publication(self):
        repo = self.base / "local.git"
        # A previous environment-reset test can drop empty Git config values
        # on Windows. The bare, temporary repository has no user configuration.
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        subprocess.run(["git", "init", "--bare", "-q", repo], check=True, env=env)
        log = self.cli("release", "build", "--apply")
        key = re.search("release-[a-f0-9]{12}", log)[0]
        self.cli("release", "sync", key, "--dest", self.base / "public", "--remote", repo, "--push", "--apply")
        names = subprocess.check_output(["git", "-C", repo, "ls-tree", "-r", "--name-only", "codex/"+key], env=env)
        self.assertIn(b"ws.py", names)
        self.assertNotIn(b"workspace.json", names)

    def test_gateway_fixture(self):
        # The stand-in sleeps and has no listener, credentials or service registration.
        self.cli("integration", "gateway-start", "--exe", sys.executable, "--arg=-c",
                 "--arg=import time; time.sleep(20)", "--apply")
        try:
            self.assertIn("匹配", self.cli("integration", "gateway-status"))
        finally:
            self.cli("integration", "gateway-stop", "--apply")
        self.assertFalse(load(self.root, "records/gateway.json"))
