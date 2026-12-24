"""Exercise actual CLI processes against disposable checkouts and a bare remote."""
from concurrent.futures import ThreadPoolExecutor
import subprocess
import sys

from test_autosync import Repo
from workspace_runtime import load


class Stage(Repo):
    def setUp(self):
        super().setUp()
        self.enroll()

    def start(self, path="code.py", session=None, code=0):
        return self.cli("records", "start", "work " + path, "--agent", "codex",
                        "--project", "DemoRepo", "--path", path,
                        *(["--session", session] if session else []), code=code).split()[0]

    def close(self, task, *args, code=0):
        return self.cli("stage", "finish", task, "--checked", "unit pass",
                        "--next", "review delivery", "--apply", *args, code=code)

    def test_new_file_scoped_finish(self):
        path = "中文 文件.py"
        task = self.start(path)
        (self.repo / path).write_text("print(2)\n")
        self.assertIn(path, self.cli("stage", "plan", task))
        self.assertEqual(self.baseline, self.git(self.repo, "rev-parse", "HEAD"))
        self.assertIn("已核对远端", self.close(task))
        self.assertNotEqual(self.tip(), self.baseline)
        self.assertEqual("print(2)", self.git(self.remote, "show", "main:" + path))
        self.assertIn("review delivery", self.cli("resume", "DemoRepo"))
        self.assertEqual(load(self.root, "records/tasks.json")[task]["state"], "done")

    def test_refuse_previous_edit_and_index(self):
        (self.repo / "code.py").write_text("prior")
        task = self.start()
        (self.repo / "code.py").write_text("after")
        self.assertIn("已有改动", self.close(task, code=2))
        self.assertEqual(self.baseline, self.git(self.repo, "rev-parse", "HEAD"))
        self.assertFalse(self.git(self.repo, "diff", "--cached", "--name-only"))

    def test_staged_and_unknown_preserved(self):
        task = self.start()
        (self.repo / "code.py").write_text("my change")
        (self.repo / "unknown.txt").write_text("other work")
        self.assertIn("未归属", self.close(task, code=2))
        self.git(self.repo, "add", "unknown.txt")
        self.assertIn("暂存区", self.close(task, code=2))
        self.assertEqual("other work", self.git(self.repo, "show", ":unknown.txt"))
        self.assertEqual(self.baseline, self.git(self.repo, "rev-parse", "HEAD"))

    def test_stale_check_and_local_only(self):
        task = self.start()
        (self.repo / "code.py").write_text("checked")
        self.cli("records", "check", task, "--text", "unit pass")
        self.assertIn("1 项可收尾", self.cli("stage", "ready", "--project", "DemoRepo"))
        (self.repo / "code.py").write_text("later")
        self.assertIn("0 项可收尾", self.cli("stage", "ready", "--project", "DemoRepo"))
        self.assertIn("变化", self.cli("stage", "finish", task, "--apply", code=2))
        self.assertIn("仅本地", self.close(task, "--no-push"))
        self.assertEqual(self.baseline, self.tip())
        self.assertNotEqual(self.baseline, self.git(self.repo, "rev-parse", "HEAD"))

    def test_sensitive_file_and_failed_check(self):
        task = self.start()
        (self.repo / "code.py").write_text("DemoRepo")
        self.cli("stage", "finish", task, "--checked", "tests failed", "--apply", code=2)
        self.assertIn("隐私", self.close(task, code=2))
        self.assertEqual(self.baseline, self.git(self.repo, "rev-parse", "HEAD"))

    def test_concurrent_writers_and_two_published_commits(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            paths = ["code.py", "lib.py"]
            owners = ["left", "right"]
            tasks = list(pool.map(self.start, paths, owners))
            self.start("code.py", "third", code=2)
            def worker(pair):
                task, path = pair
                subprocess.run([sys.executable, "-B", "-c",
                                "from pathlib import Path;import sys;Path(sys.argv[1]).write_text(sys.argv[1])",
                                path], cwd=self.repo, check=True, timeout=5)
                return self.close(task)
            results = list(pool.map(worker, zip(tasks, paths)))
        for result in results:
            self.assertIn("已核对远端", result)
        self.assertEqual(self.tip(), self.git(self.repo, "rev-parse", "HEAD"))
        self.assertEqual(self.baseline, self.git(self.remote, "rev-parse", "main^^"))
        commits = [self.git(self.remote, "diff", "--name-only", rev + "^", rev) for rev in ("main", "main^")]
        self.assertEqual(sorted(commits), paths)
        for path in paths:
            self.assertEqual(self.git(self.remote, "show", "main:" + path), path)

    def test_hook_decline_leaves_new_file_unstaged(self):
        task = self.start("added.py")
        (self.repo / "added.py").write_text("safe")
        hook = self.repo / ".git/hooks/pre-commit"
        hook.write_bytes(b"#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        self.close(task, code=2)
        self.assertEqual("?? added.py", self.git(self.repo, "status", "--porcelain"))
        self.assertEqual(self.baseline, self.git(self.repo, "rev-parse", "HEAD"))
        hook.unlink()
        self.assertIn("已核对远端", self.close(task))

    def test_previous_failure_is_not_acceptance(self):
        task = self.start()
        (self.repo / "code.py").write_text("fail")
        self.cli("records", "check", task, "--text", "部分通过，集成失败")
        self.cli("stage", "finish", task, "--apply", code=2)
        self.assertEqual(self.baseline, self.git(self.repo, "rev-parse", "HEAD"))

    def test_non_git_handoff(self):
        task = self.cli("records", "start", "reading session", "--project", "report",
                        "--agent", "codex", "--path", "work/notes.md").split()[0]
        (self.p / "work/notes.md").write_text("notes")
        self.assertIn("只保存交接", self.close(task))
        self.assertIn("review delivery", self.cli("resume", "report"))
        self.assertEqual(self.tip(), self.baseline)

    def test_temp_and_unrelated_work_stay_local(self):
        (self.repo / "user.txt").write_text("mine")
        task = self.start()
        (self.repo / "code.py").write_text("safe")
        self.assertIn("未推送", self.close(task))
        self.assertEqual(self.git(self.repo, "diff", "--name-only", "HEAD^", "HEAD"), "code.py")
        self.assertEqual(self.git(self.repo, "status", "--porcelain"), "?? user.txt")
        task = self.start("trial.tmp")
        (self.repo / "trial.tmp").write_text("debug")
        self.assertIn("临时", self.close(task, code=2))
        self.assertEqual(self.tip(), self.baseline)

    def test_branch_change_and_external_commit(self):
        task = self.start()
        self.git(self.repo, "switch", "-c", "alt")
        (self.repo / "code.py").write_text("later")
        self.assertIn("分支", self.close(task, code=2))
        self.git(self.repo, "switch", "main")
        self.commit(self.repo, "third party")
        self.assertIn("不属于", self.close(task, code=2))
        self.assertEqual(self.baseline, self.tip())
