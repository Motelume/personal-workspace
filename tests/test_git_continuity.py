"""Only real temporary Git repositories. No external commands configured in the user's Git profile."""
import json
import os
from pathlib import Path
import re
import subprocess

from test_ws2_runtime import Sandbox


class GitContinuity(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.base / "独立 开发 #1"
        self.repo.mkdir()
        self.git("init", "--quiet", "-b", "codex/base")
        for name in ("甲 1.txt", "乙.txt", "丙.txt"):
            (self.repo / name).write_bytes(b"1\n")
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "baseline")
        self.cli("link", "linked", self.repo, "--workflow", "code")
        self.cli("new", "default")

    def git(self, *args):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
        subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "commit.gpgsign=false",
                        "-c", "user.name=Local", "-c", "user.email=test@example.invalid",
                        "-c", "core.autocrlf=false", *args], cwd=self.repo, env=env, check=True, timeout=15)

    def note(self):
        self.cli("checkpoint", "--project", "linked", "--done", "基线已核实", "--checked", "现场检查",
                 "--next", "执行上次分支计划")

    def view(self):
        return json.loads(self.cli("resume", "--here", "--json", cwd=self.repo))

    def test_switch_to_branch_at_same_commit_or_new_commit_requires_review(self):
        self.note()
        before = self.view()
        self.assertEqual("plan", before["mode"])
        self.git("switch", "--quiet", "-c", "codex/another")
        other = self.view()
        self.assertEqual(before["git"]["commit"], other["git"]["commit"])
        self.assertEqual("review", other["mode"])
        self.assertIn("分支", other["action"])
        self.assertNotIn("执行上次分支计划", self.cli("resume", "--smart", cwd=self.repo))
        self.git("switch", "--quiet", "codex/base")
        self.assertEqual("plan", self.view()["mode"])
        self.git("commit", "--quiet", "--allow-empty", "-m", "another")
        self.assertEqual("review", self.view()["mode"])
        self.assertIn("提交", self.view()["action"])

    def test_porcelain_rename_staged_unstaged_and_same_count_drift(self):
        self.git("mv", "甲 1.txt", "新版 名.txt")
        (self.repo / "乙.txt").write_text("edit")
        (self.repo / "未追踪.txt").write_text("new")
        self.note()
        before = self.view()
        info = before["git"]
        self.assertEqual((1, 1, 1), (info["staged"], info["unstaged"], info["untracked"]))
        for sample in ("新版 名.txt", "乙.txt", "未追踪.txt"):
            self.assertIn(sample, str(info["paths"]))
        (self.repo / "乙.txt").write_bytes(b"1\n")
        (self.repo / "丙.txt").write_text("other")
        after = self.view()
        self.assertEqual(info["changed"], after["git"]["changed"])
        self.assertEqual("review", after["mode"])
        self.assertIn("变更", after["action"])

    def test_implicit_read_and_write_do_not_escape_nested_repo(self):
        nested = self.repo / "nested"
        nested.mkdir()
        self.git("init", "--quiet", nested)
        before = (self.root / "projects/linked/HANDOFF.md").read_bytes()
        for args in (("resume", "--smart"), ("sync",), ("records", "start", "不可登记"),
                     ("checkpoint", "--done", "错误目录", "--checked", "无", "--next", "无")):
            self.assertIn("嵌套", self.cli(*args, cwd=nested, code=2))
        self.assertEqual(before, (self.root / "projects/linked/HANDOFF.md").read_bytes())
        self.assertEqual("linked", json.loads(self.cli("resume", "linked", "--json"))["project"])

    def test_old_recovery_code_cannot_cross_branches(self):
        key = self.cli("records", "start", "编辑乙", "--project", "linked", "--agent", "codex",
                       "--session", "previous", "--path", "乙.txt").split()[0]
        token = re.search(r"--seen (\w+)", self.cli("records", "show", key))[1]
        self.git("switch", "--quiet", "-c", "codex/fresh")
        result = self.cli("records", "recover", key, "--project", "linked", "--agent", "codex",
                          "--session", "current", "--confirm-stopped", "--seen", token,
                          "--text", "旧会话退出", code=2)
        self.assertIn("重新核对", result)

    def test_same_commit_switch_without_checkpoint_suppresses_plan_and_invalidates_check(self):
        key = self.cli("records", "start", "跨轮任务", "--project", "linked", "--agent", "codex",
                       "--session", "one", "--path", "乙.txt", "--next", "旧分支专用步骤").split()[0]
        self.cli("records", "check", key, "--text", "旧分支验证成功")
        self.git("commit", "--quiet", "--allow-empty", "-m", "same branch")
        self.assertIn("旧分支专用步骤", self.cli("sync", "linked"))
        self.git("switch", "--quiet", "-c", "codex/new")
        for text in (self.cli("sync", "linked"), self.cli("records", "show", key)):
            self.assertNotIn("旧分支专用步骤", text)
            self.assertIn("分支", text)
        self.assertTrue(self.view()["tasks"][0]["gap"])
        self.assertIn("分支", self.cli("records", "finish", key, code=2))
        self.cli("records", "progress", key, "--text", "已核对新分支", "--next", "重新验证")
        latest = self.cli("sync", "linked")
        self.assertIn("重新验证", latest)
        self.assertNotIn("旧分支验证成功", latest)
        self.assertIn("分支", self.cli("records", "finish", key, code=2))
        self.cli("records", "check", key, "--text", "新分支验证成功")
        self.cli("records", "finish", key)

    def test_detached_check_without_next_is_not_portable(self):
        self.git("commit", "--quiet", "--allow-empty", "-m", "detached test")
        self.git("switch", "--quiet", "--detach")
        key = self.cli("records", "start", "游离检出", "--project", "linked", "--agent", "codex").split()[0]
        self.cli("records", "check", key, "--text", "仅核对当前检出")
        self.git("switch", "--quiet", "--detach", "HEAD~1")
        self.assertIn("分支", self.cli("records", "finish", key, code=2))
        self.git("switch", "--quiet", "codex/base")
        self.cli("records", "check", key, "--text", "核对当前分支")
        self.git("commit", "--quiet", "--allow-empty", "-m", "same branch")
        self.cli("records", "finish", key)

    def test_review_cannot_transfer_to_another_branch_at_the_same_commit(self):
        key = self.cli("records", "start", "实现代码并测试", "--project", "linked", "--agent", "codex",
                       "--session", "lead", "--path", "乙.txt").split()[0]
        def agent(*args, code=0):
            return self.cli("agent", *args, "--task", key, "--project", "linked", "--json", code=code)
        job = json.loads(agent("plan", "--apply", "--limit", "1"))["jobs"][0]["id"]
        agent("start", job, "--session", "helper")
        agent("report", job, "--session", "helper", "--text", "逐行检查", "--result", "pass", "--path", "乙.txt")
        self.cli("records", "check", key, "--text", "主会话验证")
        self.git("switch", "-q", "-c", "codex/review")
        accept = ("accept", "--text", "已核对", "--confirm")
        self.assertIn("分支", agent(*accept, code=2))
        self.assertIn("重新核对", json.loads(agent("board"))["status"])
        self.git("switch", "-q", "codex/base")
        agent(*accept)
        self.git("switch", "-q", "codex/review")
        self.cli("checkpoint", "--project", "linked", "--record", key, "--done", "另一处工作",
                 "--next", "收尾", "--checked", "另一分支已检查")
        self.assertIn("分支", self.cli("records", "finish", key, code=2))

    def test_missing_registered_input_at_check_time_cannot_be_backfilled_later(self):
        source = self.root / "projects/linked/materials/input"
        source.write_bytes(b"one")
        self.cli("register", "--project", "linked", "--input", "materials/input")
        key = self.cli("records", "start", "检查输入", "--project", "linked", "--agent", "codex",
                       "--session", "one", "--path", "乙.txt").split()[0]
        source.rename(source.with_name("original"))
        self.assertIn("无法完整读取", self.cli("records", "check", key, "--text", "已通过"))
        source.write_bytes(b"another")
        self.assertIn("依据", self.cli("records", "finish", key, code=2))
        self.assertIn("重新核验", self.cli("sync", "linked"))
        (self.root / "projects/linked/work/output").write_bytes(b"result")
        pub = ("publish", "first", "--project", "linked", "--record", key, "--file", "work/output",
               "--registered", "--note", "首版", "--check", "已检查")
        self.assertIn("依据", self.cli(*pub, code=2))
        self.cli("records", "check", key, "--text", "重新核对输入")
        self.cli(*pub)
        self.cli("records", "finish", key)

    def test_history_queries_leave_index_and_unowned_task_unchanged(self):
        from workspace_connect import is_write
        from workspace_work import TASKS
        self.cli("checkpoint", "--project", "linked", "--done", "核对", "--checked", "相符",
                 "--next", "确认结论", "--repo-evidence", "乙.txt", "--fingerprint")
        key = self.cli("records", "start", "日常任务", "--project", "linked").split()[0]
        ledger = self.data / TASKS
        before = ledger.read_bytes()
        index = self.repo / ".git/index"
        original = index.read_bytes()
        (self.repo / "甲 1.txt").touch()
        args = ["--no-optional-locks", "-c", "diff.autoRefreshIndex=false", "diff",
                "--no-ext-diff", "--no-textconv", "--stat"]
        self.assertFalse(is_write({"tool_name":"Bash", "tool_input":{"command":"git " + " ".join(args)}}))
        self.git(*args)
        self.view()
        self.cli("verify", "--handoff", "--project", "linked")
        self.assertEqual(original, index.read_bytes())
        self.assertEqual(before, ledger.read_bytes())
        self.cli("verify", "--handoff", "--project", "linked", "--record", key)
        self.assertNotEqual(before, ledger.read_bytes())

    def test_further_edit_to_same_dirty_file_invalidates_advice(self):
        target = self.repo / "甲 1.txt"
        target.write_text("change one")
        self.note()
        self.assertEqual("plan", self.view()["mode"])
        target.write_text("another edit of the same file")
        newer = self.view()
        self.assertEqual(1, newer["git"]["changed"])
        self.assertEqual("review", newer["mode"])
        self.assertIn("变化", newer["action"])

    def test_tip_only_does_not_scan_worktree_and_matches_porcelain(self):
        from unittest.mock import patch
        from workspace_resume import git_info
        for action in (None, ("switch", "-q", "-c", "codex/本机"), ("switch", "-q", "--detach")):
            if action:
                self.git(*action)
            current = git_info(self.repo)
            with patch("workspace_resume.subprocess.run", wraps=subprocess.run) as launch:
                tip = git_info(self.repo, tip_only=True)
                self.assertEqual(1, launch.call_count)
                self.assertNotIn("status", launch.call_args.args[0])
            self.assertEqual(current["branch"], tip["branch"])
            self.assertEqual(current["commit"], tip["commit"])

    def test_session_brief_includes_distinct_evidence_drift_warning(self):
        from workspace_resume import session_brief
        self.cli("checkpoint", "--project", "linked", "--done", "核对", "--checked", "相符",
                 "--next", "确认结论", "--repo-evidence", "乙.txt", "--fingerprint")
        (self.repo / "乙.txt").write_bytes(b"new")
        text = session_brief(self.root, self.root/"projects/linked", "reader", "startup")
        self.assertEqual(1, text.count("Git 变更清单"))
        self.assertIn("依据", text)
        self.assertNotIn("确认结论", text)
