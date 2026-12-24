"""Only disposable, local file remotes. No user branches or project files."""
import os
from pathlib import Path
import shutil
import subprocess
import unittest

from test_ws2_runtime import Sandbox
import workspace_autosync as auto


@unittest.skipUnless(shutil.which("git"), "needs Git")
class Repo(Sandbox):
    def setUp(self):
        super().setUp()
        self.pub = self.base / (self.root.name + "-public")
        self.repo = self.base / "checkout"
        self.remote = self.base / "local.git"
        self.git(self.base, "init", "--bare", "-q", "-b", "main", self.remote)
        self.git(self.base, "init", "-q", "-b", "main", self.repo)
        (self.repo / "code.py").write_text("print(1)")
        self.commit(self.repo, "initial")
        self.git(self.repo, "remote", "add", "origin", self.remote)
        self.git(self.repo, "push", "-u", "origin", "main")
        self.baseline = self.tip()

    def git(self, path, *args):
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update(GIT_ALLOW_PROTOCOL="file", GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_TERMINAL_PROMPT="0", HOME=str(self.home), USERPROFILE=str(self.home), CODEX_THREAD_ID="")
        run = subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=demo@example.org",
                              *args], cwd=path, env=env, capture_output=True, timeout=90)
        self.assertEqual(run.returncode, 0, run.stderr.decode("utf8", "replace"))
        return run.stdout.decode("utf8", "replace").strip()

    def tip(self):
        return self.git(self.remote, "rev-parse", "main")

    def commit(self, path, subject, *extra):
        self.git(path, "add", "-A")
        self.git(path, "commit", "-qm", subject, *extra)
        return self.git(path, "rev-parse", "HEAD")

    def enroll(self):
        self.cli("link", "DemoRepo", self.repo)
        self.cli("privacy", "install", "--project", "DemoRepo", "--apply")
        self.assertIn("已匹配", self.cli("autosync", "projects", "--apply"))

    def checked(self, value="updated", extra=False):
        task = self.cli("records", "start", "change code", "--project", "DemoRepo", "--agent", "codex",
                        "--path", "code.py").split()[0]
        (self.repo / "code.py").write_text(value)
        if extra:
            (self.repo / "other.py").write_text("another task")
        self.commit(self.repo, "phase")
        self.cli("records", "check", task, "--text", "verified")
        return task

    def framework(self):
        self.git(self.base, "clone", "-q", self.remote, self.pub)
        self.git(self.root, "init", "-q", "-b", "work")
        from workspace_bootstrap import DISTRIBUTION
        for file in DISTRIBUTION:
            (self.pub / file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.root / file, self.pub / file)
        (self.pub / "tests").mkdir()
        shutil.copyfile(Path(__file__).with_name("check_workspace.py"), self.pub / "tests/check_workspace.py")
        self.commit(self.pub, "baseline")
        self.git(self.pub, "push", "origin", "main")
        self.commit(self.root, "private")
        self.cli("privacy", "install", "--public", "--apply")
        self.cli("privacy", "install", "--workspace", "--apply")
        self.cli("autosync", "enable", "--remote", self.remote, "--apply")
        self.baseline = self.tip()


class Sync(Repo):
    def test_registered_project_finish_updates_upstream_only_after_check(self):
        self.enroll()
        task = self.checked()
        self.assertEqual(self.baseline, self.tip())
        msg = self.cli("records", "finish", task)
        self.assertIn("已核对远端", msg)
        self.assertEqual(self.tip(), self.git(self.repo, "rev-parse", "HEAD"))
        self.assertIn("检查通过", self.cli("privacy", "last", "--project", "DemoRepo"))

    def test_private_history_or_unrelated_work_stops_publication(self):
        self.enroll()
        task = self.checked("DemoRepo")
        self.assertIn("隐私", self.cli("records", "finish", task))
        task = self.checked("public again")
        self.assertIn("范围", self.cli("records", "finish", task))
        task = self.checked("next", extra=True)
        self.assertIn("范围", self.cli("records", "finish", task))
        self.assertEqual(self.baseline, self.tip())

    def test_out_of_scope_file_and_remote_drift(self):
        self.enroll()
        task = self.checked(extra=True)
        self.assertIn("范围", self.cli("records", "finish", task))
        self.assertEqual(self.baseline, self.tip())

    def test_remote_advanced_after_check(self):
        self.enroll()
        task = self.checked()
        other = self.base / "second"
        self.git(self.base, "clone", "-q", self.remote, other)
        (other / "separate").write_text("safe")
        expected = self.commit(other, "other process")
        self.git(other, "push", "origin", "main")
        self.assertIn("远端已更新", self.cli("records", "finish", task))
        self.assertEqual(expected, self.tip())

    def test_dirty_checked_commit_and_changed_remote_are_not_pushed(self):
        self.enroll()
        task = self.checked()
        (self.repo / "unrelated").write_text("new")
        self.assertIn("未提交", self.cli("records", "finish", task))
        (self.repo / "unrelated").unlink()
        task = self.checked("later")
        other = self.base / "other.git"
        self.git(self.base, "init", "--bare", "-q", other)
        self.git(self.repo, "remote", "set-url", "origin", other)
        self.assertIn("不符", self.cli("records", "finish", task))
        self.assertEqual(self.baseline, self.tip())
        self.assertFalse(self.git(other, "for-each-ref"))

    def test_no_push_and_pause(self):
        self.enroll()
        self.assertIn("仅本地", self.cli("records", "finish", self.checked(), "--no-push"))
        self.cli("autosync", "pause-projects", "--apply")
        self.cli("records", "finish", self.checked("later"))
        self.assertEqual(self.baseline, self.tip())

    def test_verified_marker_publishes_only_pinned_blobs(self):
        self.framework()
        (self.root / "local.txt").write_text("private-only")
        self.commit(self.root, "ordinary")
        self.assertEqual(self.baseline, self.tip())
        with (self.root / "ws.py").open("a", encoding="utf8") as out:
            out.write("\n# tested\n")
        self.commit(self.root, "private title", "-m", auto.MARK)
        self.assertIn("已核对远端", self.cli("autosync", "status"))
        self.assertNotEqual(self.baseline, self.tip())
        self.assertEqual(self.tip(), self.git(self.pub, "rev-parse", "HEAD"))
        self.assertEqual(self.baseline, self.git(self.remote, "rev-parse", "main^"))
        self.assertEqual("ws.py", self.git(self.remote, "diff", "--name-only", "main^", "main"))
        self.assertNotIn("private", self.git(self.remote, "log", "-1", "--format=%s"))
        self.cli("autosync", "disable", "--apply")
        self.assertFalse((self.root / ".git/hooks/post-commit").exists())
        self.assertTrue((self.root / ".git/hooks/pre-push").is_file())

    def test_failed_candidate_never_reaches_remote(self):
        self.framework()
        with (self.root / "ws.py").open("a", encoding="utf8") as out:
            out.write("\n# person@" + "local.test\n")
        self.commit(self.root, "trial", "-m", auto.MARK)
        self.assertIn("隐私核验未通过", self.cli("autosync", "status"))
        self.assertEqual(self.baseline, self.tip())

    def test_failed_program_check_stops_push(self):
        self.framework()
        (self.root / "workspace_ops.py").write_text("invalid syntax !", encoding="utf8")
        self.commit(self.root, "trial", "-m", auto.MARK)
        self.assertEqual(self.baseline, self.tip())
        self.assertEqual("test", auto.load(self.root, auto.LAST)["result"])

    def test_foreign_post_commit_preserved(self):
        self.git(self.root, "init", "-q", "-b", "work")
        path = self.root / ".git/hooks/post-commit"
        path.write_text("custom")
        self.cli("autosync", "enable", "--remote", self.remote, "--apply", code=2)
        self.assertEqual(path.read_text(), "custom")
