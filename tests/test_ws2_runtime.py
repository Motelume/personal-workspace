"""Real entrypoint, fresh installations and isolated host fixtures only."""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from workspace_bootstrap import init_workspace
from workspace_runtime import load
import ws


class Sandbox(unittest.TestCase):
    def setUp(self):
        # A fixture owns its synthetic dialogs, never the invoking developer's conversation.
        thread = patch.dict(os.environ, CODEX_THREAD_ID="")
        thread.start()
        self.addCleanup(thread.stop)
        tmp = tempfile.TemporaryDirectory(prefix="ws2-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "个人 空间"
        self.home = self.base / "host"
        self.home.mkdir()
        init_workspace(ws.ENGINE, self.root)
        self.cli("new", "report", "--goal", "确认读书会时间")
        self.p = self.root / "projects/report"
        self.data = self.base / "个人 空间-data"

    def cli(self, *args, stdin="", code=0, cwd=None):
        env = dict(os.environ, USERPROFILE=str(self.home), HOME=str(self.home),
                   CODEX_HOME=str(self.home / ".codex"), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        out = subprocess.run([sys.executable, "-B", "-X", "utf8", self.root / "ws.py", *args],
                             cwd=cwd or self.root, encoding="utf8", input=stdin, env=env,
                             capture_output=True, timeout=25)
        self.assertEqual(out.returncode, code, out.stderr + out.stdout)
        return out.stdout + out.stderr

    def event(self, event="PreToolUse", target="work/foo.txt", tool="Write", client="claude", **extra):
        message = dict(cwd=str(self.p), session_id="NOT-TO-BE-SAVED", hook_event_name=event,
                       tool_name=tool, tool_input=dict(file_path=target, **extra))
        return self.cli("hook", client, "report", stdin=json.dumps(message))


class Cases(Sandbox):
    def test_plan_dependencies(self):
        key = self.cli("todo", "add", "获取时间").split()[0]
        dep = self.cli("todo", "add", "通知", "--after", key).split()[0]
        self.cli("todo", "finish", dep, code=2)
        self.cli("todo", "finish", key)
        self.cli("todo", "resume", dep)
        self.assertIn(dep, self.cli("today"))
        t = self.cli("records", "start", "定稿").split()[0]
        self.cli("records", "finish", t, code=2)
        self.cli("records", "check", t, "--text", "通过")
        self.cli("records", "finish", t)
        self.cli("records", "archive", t)
        self.assertIn("已归档", self.cli("records", "show", t))

    def test_connect_and_resume(self):
        old = b'{"notes":"keep","hooks":{"Stop":[]}}\r\n'
        (self.p / ".codex").mkdir()
        path = self.p / ".codex/hooks.json"
        path.write_bytes(old)
        self.cli("connect", "report")
        self.assertEqual(old, path.read_bytes())
        self.cli("connect", "report", "--apply", "--skip-sessions")
        self.cli("connect", "report", "--check")
        self.assertIn("SessionStart", self.event("SessionStart"))
        self.event(tool="Bash", command="git status")
        self.assertFalse(self.data.joinpath("records/tasks.json").exists())
        self.assertIn("deny", self.event(target="../other/file"))
        self.assertIn("deny", self.event(tool="apply_patch", command="*** Update File: work/a\n*** Add File: materials/x"))
        self.assertIn("deny", self.event(tool="NotebookEdit", target="", notebook_path="deliverables/v1"))
        self.assertFalse(load(self.root, "records/tasks.json"))
        alias = hashlib.sha256(b"NOT-TO-BE-SAVED").hexdigest()[:24]
        key = self.cli("records", "start", "复核日期", "--agent", "claude", "--session", alias).split()[0]
        self.event()
        self.event()
        self.assertEqual(len(load(self.root, "records/tasks.json")), 1)
        self.cli("checkpoint", "--done", "取得回执", "--checked", "逐项核对", "--next", "通知成员",
                 "--decision", "每月一次", "--decision-key", "频率", "--record", key)
        self.event("Stop")
        self.assertIn("待补交接", self.cli("resume"))
        self.assertIn("取得回执", self.cli("records", "show", key))
        self.assertNotIn("NOT-TO-BE-SAVED", self.data.joinpath("records/tasks.json").read_text(encoding="utf8"))
        self.cli("new", "second")
        self.assertNotIn(key, self.cli("resume"))
        self.assertIn(key, self.cli("resume", cwd=self.p))
        self.cli("connect", "report", "--remove")
        self.assertEqual(old, path.read_bytes())
        self.assertFalse((self.p / "CLAUDE.md").exists())

    def test_rebind_and_edits(self):
        ext = self.base / "repo"
        ext.mkdir()
        self.cli("link", "code", ext)
        self.cli("connect", "code", "--client", "codex", "--apply", "--skip-sessions")
        self.cli("unlink", "code", code=2)
        path = ext / "AGENTS.md"
        path.write_text("changed", encoding="utf8")
        self.cli("connect", "code", "--remove", code=2)
        self.assertEqual(path.read_text(), "changed")
        self.cli("link", "bad", self.data, code=2)

    def test_skills(self):
        def action(op, *args, **options):
            return self.cli("skill", op, *args, "--home", self.home, **options)
        path = self.home / ".codex/skills/tool"
        path.mkdir(parents=True)
        old = "---\nname: tool\ndescription: tool for math\n---\nbody"
        (path / "SKILL.md").write_text(old, encoding="utf8")
        action("adopt")
        self.assertFalse((self.root / "skills/tool").exists())
        action("adopt", "--apply")
        version = action("versions", "tool").split()[0]
        self.assertIn("tool", action("select", "math"))
        master = self.root / "skills/tool/SKILL.md"
        master.write_text(old + " v2", encoding="utf8")
        action("update", "tool", "--apply")
        action("sync", "tool", "--apply")
        self.assertEqual(master.read_bytes(), (path / "SKILL.md").read_bytes())
        action("restore", "tool", "--version", version, "--apply")
        self.assertEqual(master.read_text(), old)
        (path / "SKILL.md").write_text(old + " new local edits")
        action("sync", "tool", "--apply", code=2)
        self.assertIn("local edits", (path / "SKILL.md").read_text())
        action("disable", "tool")
        self.assertIn("无匹配", action("select", "math"))
        action("enable", "tool")
        action("pack", "tool", "--apply")
        self.assertTrue(list(self.data.glob("backups/packages/*.zip")))

    def test_knowledge(self):
        self.cli("records", "start", "查验")
        self.cli("checkpoint", "--done", "复核", "--checked", "重算", "--next", "交付",
                 "--decision-key", "计数", "--decision", "受限项目内容")
        key = self.cli("knowledge", "inbox").split()[0]
        self.assertNotIn("受限", self.cli("knowledge", "list"))
        self.cli("knowledge", "approve", key, code=2)
        self.cli("knowledge", "approve", key, "--confirm", "--text", "先确认统计口径再计算")
        self.assertIn("口径", self.cli("knowledge", "find", "统计"))
        self.assertNotIn("受限", self.cli("knowledge", "list"))
        self.cli("knowledge", "retire", key, "--confirm")
        self.assertNotIn("口径", self.cli("knowledge", "list"))

    def test_migration_read_only(self):
        folder = self.home / re.sub(r"[^a-zA-Z0-9]", "-", str(self.p))
        folder.mkdir()
        (folder / "a.jsonl").write_text("secret body")
        db = self.home / "db.sqlite"
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE session (id TEXT, directory TEXT)")
            conn.execute("INSERT INTO session VALUES (?,?)", ("do-not-save", str(self.p)))
        conn.close()
        args = ["report", "--claude-index", self.home, "--opencode-db", db]
        before = db.read_bytes()
        self.cli("migration", "baseline", *args)
        (folder / "a.jsonl").unlink()
        self.assertIn("缺失 1", self.cli("migration", "check", *args, code=2))
        self.assertEqual(db.read_bytes(), before)
        text = (self.data / "sessions/report.json").read_text(encoding="utf8")
        self.assertNotIn("secret body", text)
        self.assertNotIn("do-not-save", text)
