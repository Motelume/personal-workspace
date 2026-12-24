"""Fault injection is local to a child process, always with a disposable file remote."""
import os
import subprocess
import sys

import workspace_autosync as auto
from test_autosync import Repo
from workspace_project_sync import QUEUE


class Recovery(Repo):
    def interrupted(self, task, fault):
        env = dict(os.environ, USERPROFILE=str(self.home), HOME=str(self.home),
                   CODEX_HOME=str(self.home / ".codex"), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", CODEX_THREAD_ID="")
        src = """
import sys, subprocess
import ws
import workspace_project_sync as project
mode = sys.argv[1]
actual = project.push
def interrupted(*args):
    if mode == "lost":
        actual(*args)
    if mode == "exit":
        import os
        os._exit(61)
    if mode == "denied":
        raise subprocess.CalledProcessError(1, "push", stderr=b"remote rejected")
    raise subprocess.TimeoutExpired("push", 1)
project.push = interrupted
sys.exit(ws.main(["records", "finish", sys.argv[2]]))
"""
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", src, fault, task],
                           env=env, cwd=self.root, capture_output=True, encoding="utf8", timeout=60)
        self.assertEqual(p.returncode, 61 if fault == "exit" else 0, p.stderr)
        return p.stdout

    def test_ack_lost_reconciles_without_second_write(self):
        self.enroll()
        task = self.checked()
        self.assertIn("已核对远端", self.interrupted(task, "lost"))
        self.assertEqual(self.tip(), self.git(self.repo, "rev-parse", "origin/main"))
        self.assertEqual(self.baseline, self.git(self.remote, "rev-parse", "main^"))
        self.assertFalse(auto.load(self.root, QUEUE))

    def test_timeouts_preview_then_drain(self):
        self.enroll()
        task = self.checked()
        self.interrupted(task, "timeout")
        self.assertEqual(auto.load(self.root, QUEUE)[task]["attempts"], 2)
        self.assertIn(task, self.cli("autosync", "queue"))
        self.cli("autosync", "drain", "--project", "DemoRepo")
        self.assertEqual(self.tip(), self.baseline)
        self.cli("autosync", "drain", "--project", "DemoRepo", "--apply")
        tip = self.tip()
        self.assertNotEqual(tip, self.baseline)
        self.cli("autosync", "drain", "--apply")
        self.assertEqual(tip, self.tip())
        self.assertFalse(auto.load(self.root, QUEUE))

    def test_process_exit_then_changed_work_and_binding_pause(self):
        self.enroll()
        task = self.checked()
        self.interrupted(task, "exit")
        self.assertIn(task, self.cli("autosync", "queue"))
        (self.repo / "code.py").write_text("other task")
        self.cli("autosync", "drain", "--apply", code=2)
        self.cli("autosync", "pause-projects", "--apply")
        (self.repo / "code.py").write_text("updated")
        self.cli("autosync", "drain", "--apply", code=2)
        self.assertEqual(self.tip(), self.baseline)
        self.assertIn(task, self.cli("autosync", "queue"))

    def test_rejection_not_queued(self):
        self.enroll()
        task = self.checked()
        self.interrupted(task, "denied")
        self.assertFalse(auto.load(self.root, QUEUE))
        self.assertEqual(self.tip(), self.baseline)

    def test_framework_ack_lost_reuses_exact_candidate(self):
        self.framework()
        with (self.root / "ws.py").open("a", encoding="utf8") as f:
            f.write("\n# test change\n")
        self.git(self.root, "add", "ws.py")
        head = self.git(self.root, "rev-parse", "HEAD")
        tree = self.git(self.root, "write-tree")
        commit = self.git(self.root, "commit-tree", tree, "-p", head, "-m", "ok", "-m", auto.MARK)
        self.git(self.root, "update-ref", "HEAD", commit, head)
        # Simulate worker termination after the bare repository accepts the update.
        code = """
import sys, ws, workspace_autosync as a
push = a.push
def interrupted(*args):
    push(*args)
    sys.exit(62)
a.push = interrupted
sys.exit(ws.main(["autosync", "retry", "--apply"]))
"""
        env = dict(os.environ, USERPROFILE=str(self.home), HOME=str(self.home),
                   CODEX_HOME=str(self.home / ".codex"), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file", CODEX_THREAD_ID="")
        p = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", code],
                           cwd=self.root, env=env, capture_output=True, encoding="utf8", timeout=90)
        self.assertEqual(p.returncode, 62, p.stderr + p.stdout)


        remote = self.tip()
        self.assertNotEqual(remote, self.baseline)
        self.assertEqual(self.baseline, self.git(self.pub, "rev-parse", "HEAD"))
        self.assertIn("框架", self.cli("autosync", "queue"))
        self.cli("autosync", "retry", "--apply")
        self.assertEqual(remote, self.tip())
        self.assertEqual(remote, self.git(self.pub, "rev-parse", "HEAD"))
        self.assertFalse(auto.load(self.root, auto.PENDING))
