"""Real worktrees, relocation and UTF-8 paths in a fresh, disposable installation."""
import json
import os
import subprocess

from test_ws2_runtime import Sandbox


class CheckoutLifecycle(Sandbox):
    def worktrees(self):
        main = self.base / "主仓库 #1"
        repo = self.base / "开发副本 [A]"
        moved = self.base / "重命名 & 空格"
        main.mkdir()
        def git(*args):
            env = {k:v for k,v in os.environ.items() if not k.upper().startswith("GIT_")}
            env.update(HOME=str(self.home), USERPROFILE=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                       GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
            result = subprocess.run(["git", "-c", "core.hooksPath=" + os.devnull, "-c", "user.name=Local",
                                     "-c", "user.email=test@example.invalid", *args], cwd=main, env=env,
                                    capture_output=True, timeout=20)
            self.assertEqual(0, result.returncode, result.stderr)
        git("init", "-b", "main")
        (main / "input.txt").write_bytes(b"input")
        git("add", "input.txt")
        git("commit", "-m", "initial")
        git("worktree", "add", "-b", "codex/trial", str(repo))
        return main, repo, moved, git

    def assert_ignored(self, folder):
        before = {f:f.read_bytes() for f in (self.data/"cache").glob("dialogs-*.json")}
        for event in ("SessionStart", "UserPromptSubmit", "PreToolUse", "Stop"):
            msg = dict(session_id="foreign", cwd=str(folder), hook_event_name=event,
                       tool_name="Write", tool_input={"file_path":"input.txt"})
            out = self.cli("hook", "codex", "report", cwd=folder, stdin=json.dumps(msg))
            self.assertEqual({}, json.loads(out), event)
        self.assertEqual(before, {f:f.read_bytes() for f in (self.data/"cache").glob("dialogs-*.json")})
        self.assertFalse((self.data / "records/tasks.json").exists())

    def test_moved_worktree_never_blocks_main_checkout(self):
        main, repo, moved, git = self.worktrees()
        self.cli("link", "report", repo)
        self.cli("connect", "report", "--codex-root", main, "--client", "codex", "--skip-sessions", "--apply")
        git("worktree", "move", str(repo), str(moved))
        self.assert_ignored(main)
        self.cli("connect", "report", "--check", code=2)

    def test_main_binding_does_not_control_linked_checkout(self):
        main, repo, _, _ = self.worktrees()
        self.cli("link", "report", main)
        self.cli("connect", "report", "--client", "codex", "--skip-sessions", "--apply")
        self.assert_ignored(repo)
        child = repo / "docs"
        child.mkdir()
        self.assert_ignored(child)
        self.cli("connect", "report", "--check")

    def test_real_linked_checkout_moves_and_does_not_forward_parent_events(self):
        main, repo, moved, git = self.worktrees()
        self.cli("link", "report", repo)
        self.cli("new", "default")
        self.cli("connect", "report", "--codex-root", main, "--client", "codex", "--skip-sessions", "--apply")
        self.cli("connect", "report", "--check")
        self.cli("health")
        def boot(folder):
            msg = dict(session_id="reader", cwd=str(folder), hook_event_name="SessionStart")
            return json.loads(self.cli("hook", "codex", "report", cwd=folder, stdin=json.dumps(msg)))
        self.assertEqual({}, boot(main))
        self.assertIn("codex/trial", str(boot(repo)))
        self.cli("connect", "report", "--remove")
        self.assertFalse((main / ".codex/hooks.json").exists())
        self.cli("checkpoint", "--done", "已对照", "--checked", "通过", "--repo-evidence", "input.txt",
                 "--fingerprint", "--next", "继续核对内容", cwd=repo)
        git("worktree", "move", str(repo), str(moved))
        self.cli("resume", "--here", cwd=moved, code=2)
        stale = json.loads(self.cli("resume", "report", "--json"))
        self.assertNotEqual("plan", stale["mode"])
        self.cli("link", "report", moved, "--replace")
        data = json.loads(self.cli("resume", "--here", "--json", cwd=moved))
        self.assertEqual("report", data["project"])
        self.assertEqual("codex/trial", data["git"]["branch"])
        self.assertEqual(1, data["evidence"]["passed"])
        self.assertEqual("plan", data["mode"])
        self.assertEqual(b"input", (main / "input.txt").read_bytes())

    def test_long_path_claim_edit_and_checkpoint(self):
        name = "work/" + ("一段名称 [1] & 中文 空格 #" * 2 + "/") * 9 + "长名称.txt"
        self.assertGreater(len(name), 300)
        file = self.p / name
        file.parent.mkdir(parents=True)
        file.write_bytes(b"draft")
        key = self.cli("records", "start", "长文件", "--agent", "codex", "--session", "A",
                       "--path", name).split()[0]
        self.cli("sync", "--session", "B", "--path", name, code=2)
        self.cli("checkpoint", "--done", "已写入", "--checked", "复算", "--evidence", name,
                 "--fingerprint", "--next", "核对", "--record", key)
        self.assertIn("1/1", self.cli("verify", "--handoff"))
        file.write_bytes(b"later")
        self.assertIn("0/1", self.cli("verify", "--handoff", code=3))
        self.cli("records", "finish", key, code=2)
