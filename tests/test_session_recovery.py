"""Exercise an interrupted client through normal CLI entry points and temporary projects."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import re
from test_ws2_runtime import Sandbox
from workspace_runtime import load


class Recovery(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--apply", "--skip-sessions")

    def send(self, sid, event="PreToolUse", path="work/alpha.txt", **extra):
        msg = dict(cwd=str(self.p), session_id=sid, hook_event_name=event, tool_name="Write",
                   tool_input=dict(file_path=path, content="BODY_NOT_STORED"))
        msg.update(extra)
        return json.loads(self.cli("hook", "codex", "report", stdin=json.dumps(msg), cwd=self.p))

    def tasks(self):
        return load(self.root, "records/tasks.json")

    def claim(self, task, sid, code=0, version=None):
        report = self.cli("records", "show", task)
        token = version or re.search(r"--seen ([0-9a-f]+)", report)[1]
        alias = hashlib.sha256(sid.encode()).hexdigest()[:24]
        return self.cli("records", "recover", task, "--project", "report", "--agent", "codex",
                        "--session", alias, "--seen", token, "--confirm-stopped",
                        "--text", "已核对工作稿和旧进程", code=code)

    def test_quota_then_kill_then_normal_stop(self):
        self.send("original-session")
        key, = self.tasks()
        report = self.cli("resume", "--here", cwd=self.p)
        self.assertIn("work/alpha.txt", report)
        self.assertIn("未见变化", report)
        self.assertLess(report.index(key), report.index("TASK.md") if "TASK.md" in report else len(report))
        self.assertIn(key, self.cli("context", "report", "--budget", "500"))
        (self.p / "work/alpha.txt").write_text("BODY_NOT_STORED")
        self.cli("records", "progress", key, "--text", "已添加用例", "--next", "复跑边界")
        start = str(self.send("second-session", "SessionStart"))
        self.assertIn(key, start)
        self.assertIn("records recover", start)
        self.assertIn("已新增", self.cli("resume", "report"))
        old = re.search(r"--seen ([0-9a-f]+)", self.cli("records", "show", key))[1]
        self.cli("records", "check", key, "--text", "检查了一次")
        self.claim(key, "second-session", code=2, version=old)
        self.claim(key, "second-session")
        self.assertIn("deny", str(self.send("original-session")))
        self.send("original-session", "Stop")
        self.assertEqual("active", self.tasks()[key]["state"])
        self.send("second-session", path="work/beta.py")
        (self.p / "work/beta.py").write_text("x=1")
        self.cli("records", "finish", key, code=2)
        self.claim(key, "third-session")
        self.send("third-session", "Stop")
        report = self.cli("resume", "report")
        for part in ("待补交接", "已添加用例", "复跑边界", "work/beta.py", "work/alpha.txt"):
            self.assertIn(part, report)
        self.cli("records", "resume", key)
        self.cli("records", "check", key, "--text", "测试已复核")
        self.cli("records", "finish", key)
        self.assertNotIn(key, self.cli("resume", "report"))
        self.assertEqual([key], list(self.tasks()))
        self.assertIn("work/beta.py", self.cli("records", "show", key))
        for part in ("original-session", "second-session", "third-session", "BODY_NOT_STORED", str(self.p)):
            self.assertNotIn(part, str(self.tasks()))

    def test_three_clients_and_no_implicit_claim(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            # Same-target contention has its own test. Independent work must still proceed.
            replies = list(pool.map(lambda sid: self.send(sid, path=f"work/{sid}.txt"), ("a", "b", "c")))
        self.assertEqual([{}, {}, {}], replies)
        self.assertEqual(3, len(self.tasks()))
        self.send("a", "Stop")
        self.send("b", tool_name="Bash", tool_input=dict(command="echo SECRET_NOT_STORED > z"))
        task = next(k for k,v in self.tasks().items() if v["state"]=="review")
        self.claim(task, "b", code=2)
        self.cli("records", "recover", task, "--project", "report", "--session", "z",
                 "--agent", "codex", "--text", "不能自动接手", code=2)
        self.cli("records", "pause", task)
        self.claim(task, "fresh", code=2, version="0"*16)
        self.assertNotIn("SECRET_NOT_STORED", str(self.tasks()))
        self.assertIn("Shell", self.cli("resume", "report"))
        self.assertEqual(3, len(self.tasks()))

    def test_guard_changed_again_and_check_after_last_attempt(self):
        path = self.p / "work/alpha.txt"
        path.write_text("before")
        self.send("a")
        key, = self.tasks()
        path.write_text("changed")
        self.assertIn("内容已变", self.cli("resume", "report"))
        self.cli("records", "check", key, "--text", "旧验证")
        self.send("a")
        self.cli("records", "finish", key, code=2)
        self.assertIn("内容已变", self.cli("records", "show", key))
        path.unlink()
        self.assertIn("现已缺失", self.cli("records", "show", key))
        self.cli("records", "check", key, "--text", "重新核对")
        self.cli("records", "finish", key)

    def test_late_write_paused_project_and_grants_block_transfer(self):
        self.send("old")
        key, = self.tasks()
        snapshot = re.search(r"--seen ([0-9a-f]+)", self.cli("records", "show", key))[1]
        (self.p / "work/alpha.txt").write_text("late")
        self.assertIn("文件已变化", self.claim(key, "new", code=2, version=snapshot))
        self.cli("state", "report", "--set", "paused", "--reason", "等待")
        self.assertIn("项目状态", self.claim(key, "new", code=2))
        self.cli("state", "report", "--set", "active")
        alias = hashlib.sha256(b"old").hexdigest()[:24]
        self.cli("agent", "lease", "codex", "--task", key, "--session", alias,
                 "--permission", "write", "--path", "work")
        self.assertIn("授权记录", self.claim(key, "new", code=2))
