"""Real CLI claims, stale editor protection and recovery. Only disposable workspaces."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import json
import os
import re
import subprocess
import sys

from test_ws2_runtime import Sandbox
from workspace_runtime import identity, load, save
from workspace_work import TASKS


class Claims(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")

    def start(self, name, *paths, title="修订议程", **kw):
        return self.cli("records", "start", title, "--agent", "codex", "--session", identity(name)[:24],
                        *(arg for f in paths for arg in ("--path", f)), **kw).split()[0]

    def event(self, sid, name=None, kind="PreToolUse", turn="first"):
        msg = dict(cwd=str(self.p), session_id=sid, hook_event_name=kind, turn_id=turn,
                   tool_name="Write" if name else "Bash",
                   tool_input={"file_path": name} if name else {"command": "python example.py"})
        return json.loads(self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(msg)))

    def test_same_unscoped_task_racing_in_two_processes_has_one_owner(self):
        def claim(sid):
            return subprocess.run([sys.executable, "-X", "utf8", "-B", "ws.py", "records", "start",
                                   "复核  提交清单" if sid == "A" else "复核 提交清单",
                                   "--agent", "codex", "--session", identity(sid)[:24]],
                                  cwd=self.root, encoding="utf8", capture_output=True, timeout=25)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(claim, ("A", "B")))
        self.assertEqual([0, 2], sorted(r.returncode for r in results))
        key, = load(self.root, TASKS)
        self.assertIn(key, next(r for r in results if r.returncode).stderr)
        self.assertIn("复核", self.cli("sync"))

    def test_same_title_on_separate_paths_and_long_idle_owner(self):
        key = self.start("A", "work/x")
        self.start("B", "work/y")
        rows = load(self.root, TASKS)
        rows[key]["updated"] = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
        save(self.data / TASKS, rows)
        for out in (self.cli("sync"), self.cli("resume", "--smart"), self.cli("records", "show", key)):
            self.assertIn("长时间", out)
        self.assertIn(key, str(self.event("C", "work/x")))
        self.assertEqual("active", load(self.root, TASKS)[key]["state"])

    def test_shell_attempt_retains_earlier_declared_scope_including_ninth_path(self):
        names = ["work/new" + str(i) for i in range(10)]
        key = self.start("A", *names)
        self.event("A")
        (self.p / names[-1]).write_bytes(b"updated")
        self.cli("records", "progress", key, "--text", "已补日期", "--next", "核对时间", "--path", "work/next")
        self.event("A", kind="Stop")
        self.assertIn(key, str(self.event("B", names[-1])))
        self.assertIn(names[-1], self.cli("sync", "report"))
        self.assertIn(names[-1], self.cli("resume", "--json"))
        self.cli("records", "pause", key)
        self.start("C", names[-1], title="独立工作")
        self.cli("records", "resume", key, code=2)

    def test_unseen_change_between_turns_requires_a_fresh_check(self):
        file = self.p / "work/index"
        file.write_bytes(b"v1")
        key = self.start("A", "work/index")
        self.cli("records", "progress", key, "--text", "已检查", "--next", "按第一版修订")
        self.event("A", kind="Stop")
        info = file.stat()
        file.write_bytes(b"v2")
        os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns))
        stale = self.event("A", "work/index", turn="next")
        self.assertIn("deny", str(stale))
        self.assertIn("核对", str(stale))
        self.assertNotIn("按第一版修订", self.cli("sync", "report"))
        self.cli("records", "progress", key, "--text", "已核对差异", "--next", "按第二版修订")
        self.assertNotIn("deny", str(self.event("A", "work/index", turn="next")))

    def test_large_changed_content_same_size_same_time_needs_new_check_and_code(self):
        file = self.p / "work/big"
        file.write_bytes(b"a" * (4_194_304 + 1))
        key = self.start("A", "work/big")
        self.cli("records", "check", key, "--text", "独立核验")
        before = re.search(r"--seen (\w+)", self.cli("records", "show", key))[1]
        info = file.stat()
        with file.open("r+b") as f:
            f.write(b"b")
        os.utime(file, ns=(info.st_atime_ns, info.st_mtime_ns))
        after = re.search(r"--seen (\w+)", self.cli("records", "show", key))[1]
        self.assertNotEqual(before, after)
        self.cli("records", "finish", key, code=2)
        self.cli("records", "check", key, "--text", "内容改变，重新核实")
        self.cli("records", "finish", key)

    def batch(self, names):
        patch = "*** Begin Patch\n" + "".join(f"*** Add File: {name}\n+x\n" for name in names) + "*** End Patch"
        event = dict(cwd=str(self.p), session_id="lead", hook_event_name="PreToolUse",
                     tool_name="apply_patch", tool_input=dict(command=patch))
        return self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(event))

    def test_ninth_target_changes_invalidate_both_seen_and_close(self):
        paths = [f"work/item-{i}.txt" for i in range(12)]
        self.assertNotIn("deny", self.batch(paths))
        key, = load(self.root, TASKS)
        for path in paths:
            (self.p/path).write_bytes(b"ok")
        self.cli("records", "check", key, "--text", "已检查")
        def seen():
            report = self.cli("records", "show", key)
            return re.search("--seen ([0-9a-f]+)", report)[1]
        token = seen()
        (self.p/paths[-1]).write_bytes(b"NO")
        self.assertNotEqual(token, seen())
        self.cli("records", "finish", key, code=2)
        self.cli("records", "check", key, "--text", "核实末项")
        self.cli("records", "finish", key)

    def test_nested_repository_and_nested_configuration_reject_entire_batch(self):
        target = self.p / "work/nested"
        target.mkdir()
        for marker in ("dir", "file"):
            git = target / ".git"
            if marker == "dir":
                git.mkdir()
            else:
                git.rmdir()
                git.write_text("gitdir: another")
            self.assertIn("deny", self.batch(["work/normal.txt", "work/nested/a.py"]))
            self.cli("records", "start", "跨仓库", "--agent", "codex", "--session", "new",
                     "--path", "work/nested/a.py", code=2)
        for name in (".git/config", "sub/.codex/hooks.json", "deep/.env", "sub/AGENTS.md"):
            self.assertIn("deny", self.batch(["work/" + name]))
        self.assertFalse(load(self.root, TASKS))

    def test_resume_rechecks_title_after_other_dialog_reclaims(self):
        for action in ("pause", "wait"):
            title = "恢复  清单 " + action
            key = self.start(action, title=title)
            self.cli("records", action, key, "--text", "其他工作优先")
            competing = self.start(action + "B", title=title.lower().replace("  ", " "))
            self.assertIn(competing, self.cli("records", "resume", key, code=2))
            self.assertNotEqual("active", load(self.root, TASKS)[key]["state"])
            self.cli("records", "pause", competing)
            self.cli("records", "resume", key)
            self.assertEqual("active", load(self.root, TASKS)[key]["state"])
