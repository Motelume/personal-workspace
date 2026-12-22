"""Parallel Codex conversations using actual CLI processes and isolated storage."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from unittest.mock import patch

from test_ws2_runtime import Sandbox
from workspace_runtime import load


def alias(sid):
    return hashlib.sha256(sid.encode()).hexdigest()[:24]


class DialogSync(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--apply", "--skip-sessions")

    def test_selected_client_check_is_read_only_and_keeps_removal_guard(self):
        receipt = self.data / "backups/connections/report.json"
        original = receipt.read_bytes()
        for client in ("codex", "claude"):
            output = self.cli("connect", "report", "--client", client, "--check")
            self.assertIn("所选客户端配置完整", output)
            self.assertIn(client, output)
            self.cli("connect", "report", "--client", client, "--remove", code=2)
        self.assertEqual(original, receipt.read_bytes())
        self.cli("connect", "report", "--check")

    def hook(self, sid, event="UserPromptSubmit", **kw):
        obj = dict(session_id=sid, cwd=str(self.p), hook_event_name=event, **kw)
        reply = json.loads(self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(obj)))
        return reply.get("hookSpecificOutput", {})

    def writing(self, sid, path):
        return self.hook(sid, "PreToolUse", tool_name="Write",
                         tool_input={"file_path": path, "content": "PRIVATE_PATCH"})

    def start(self, sid, title, *options):
        return self.cli("records", "start", title, "--project", "report", "--agent", "codex",
                        "--session", alias(sid), *options).split()[0]

    def test_git_push_reminds_codex_to_report_the_actual_reason_only(self):
        def invoke(cmd):
            return self.hook("publisher", "PreToolUse", tool_name="PowerShell",
                             tool_input={"command": cmd}).get("additionalContext", "")
        self.assertNotIn("privacy last", invoke("git --no-optional-locks status --short"))
        msg = invoke('git -C "dir with spaces" push origin main')
        self.assertIn("privacy last", msg)
        self.assertIn("无法自动核验", msg)
        self.assertIn("身份字段待复核", msg)
        self.assertIn("Office", msg)
        self.assertIn("用户", msg)
        self.assertNotIn("dir with spaces", msg)
        self.assertNotIn("privacy last", invoke("git push-not-a-command"))

    def test_open_chats_get_changes_without_copying_conversation_or_repeating(self):
        self.hook("private-beta", "SessionStart")
        self.hook("private-gamma", "SessionStart")
        key = self.start("private-alpha", "改日期筛选")
        self.cli("records", "progress", key, "--text", "已补边界", "--next", "重跑日期测试")
        self.writing("private-alpha", "work/filter.py")
        before = self.cli("records", "show", key)
        data = self.hook("private-beta", prompt="PRIVATE_PROMPT")["additionalContext"]
        for part in (key, "改日期筛选", "已补边界", "重跑日期测试", "work/filter.py"):
            self.assertIn(part, data)
        self.assertEqual({}, self.hook("private-beta"))
        self.assertIn(key, self.hook("private-gamma", "PreToolUse", tool_name="Bash",
                                    tool_input={"command": "git status"})["additionalContext"])
        self.assertNotIn(key, str(self.hook("private-alpha", "SessionStart")))
        self.assertEqual(before, self.cli("records", "show", key))
        self.assertEqual(1, len(load(self.root, "records/tasks.json")))
        self.cli("records", "check", key, "--text", "三项通过")
        self.hook("private-alpha", "Stop", last_assistant_message="PRIVATE_ANSWER")
        stopped = self.hook("private-beta")["additionalContext"]
        for part in ("待补交接", "三项通过", "已补边界"):
            self.assertIn(part, stopped)
        self.cli("records", "finish", key, "--text", "完成筛选")
        completed = self.hook("private-beta")["additionalContext"]
        self.assertIn("完成筛选", completed)
        self.assertNotIn("重跑日期测试", completed)
        self.assertNotIn("重跑日期测试", self.cli("sync", "report"))
        self.assertIn("已完成", self.hook("new", "SessionStart")["additionalContext"])
        store = "".join(p.read_text(encoding="utf8") for p in self.data.rglob("*.json"))
        for marker in ("private-alpha", "private-beta", "PRIVATE_PROMPT", "PRIVATE_PATCH", "PRIVATE_ANSWER"):
            self.assertNotIn(marker, store + data)

    def test_shared_prefix_and_middle_changes_still_reach_peer(self):
        key = self.start("author", "复测")
        for mark in ("01", "02", "03"):
            note = "同一项复测 " * 50 + mark + "不变" * 50 + "结果-" + min(mark, "02")
            self.cli("records", "progress", key, "--text", note, "--next", "继续复查")
            sent = self.hook("reader")["additionalContext"]
            self.assertIn("结果-" + min(mark, "02"), sent)
            self.assertIn(key, sent)
            self.assertEqual({}, self.hook("reader"))
        self.assertIn("结果-02", self.cli("sync", "report"))

    def test_different_codex_thread_cannot_edit_foreign_task(self):
        key = self.start("writer", "复核")
        with patch.dict(os.environ, CODEX_THREAD_ID="reader"):
            self.cli("records", "show", key)
            self.cli("records", "start", "不能代登记", "--agent", "codex", "--session", alias("third"), code=2)
            self.cli("records", "progress", key, "--text", "不应覆盖", "--next", "错误动作", code=2)
            self.cli("records", "check", key, "--text", "不能替对方验收", code=2)
            self.cli("records", "pause", key, code=2)
            self.cli("checkpoint", "--project", "report", "--record", key, "--done", "别的任务",
                     "--checked", "测试", "--next", "错误动作", code=2)
        with patch.dict(os.environ, CODEX_THREAD_ID="writer"):
            self.cli("records", "progress", key, "--text", "正确记录", "--next", "复测")
        self.assertNotIn("不应覆盖", self.cli("records", "show", key))

    def test_no_leak_and_bounded_context(self):
        self.cli("new", "elsewhere")
        self.cli("records", "start", "OTHER_PROJECT", "--agent", "codex", "--session", "else")
        self.cli("records", "start", "OTHER_CLIENT", "--agent", "claude", "--project", "report")
        for i in range(7):
            self.start(str(i), "打磨列表" + str(i) + "长"*500)
        note = self.hook("reader", "SessionStart")["additionalContext"]
        self.assertLess(len(note), 3100)
        self.assertIn("打磨列表", note)
        self.assertIn("sync", note)
        report = self.cli("sync", "report", "--here", cwd=self.p)
        self.cli("sync", "elsewhere", "--here", cwd=self.p, code=2)
        self.assertIn("打磨列表0", report)
        for text in ("OTHER_PROJECT", "OTHER_CLIENT"):
            self.assertNotIn(text, report+note)

    def test_concurrent_overlap_is_guarded_and_released(self):
        for name in ("one", "two"):
            self.hook(name, "SessionStart")
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda sid: self.writing(sid, "work/a.py"), ("one", "two")))
        self.assertEqual(sum(r.get("permissionDecision")=="deny" for r in replies), 1)
        key, = load(self.root, "records/tasks.json")
        loser = ("one", "two")[next(i for i,v in enumerate(replies) if "permissionDecision" in v)]
        attempt = "*** Begin Patch\n*** Add File: work/x.py\n+abc\n*** Update File: work/a.py\n*** End Patch"
        blocked = self.hook(loser, "PreToolUse", tool_name="apply_patch", tool_input={"command": attempt})
        self.assertIn(key, blocked["permissionDecisionReason"])
        self.assertEqual([key], list(load(self.root, "records/tasks.json")))
        self.cli("records", "pause", key, "--text", "已放下编辑")
        self.assertNotIn("permissionDecision", self.writing(loser, "work/a.py"))

    def test_manual_scope_and_project_instructions_without_hooks(self):
        key = self.start("mine", "调整表单", "--path", "work/form.js")
        self.hook("peer", "SessionStart")
        self.assertIn(key, self.writing("peer", "work/form.js")["permissionDecisionReason"])
        with patch.dict(os.environ, CODEX_THREAD_ID="mine"):
            board = self.cli("sync", "--here", cwd=self.p)
            self.assertIn("本对话", board)
            self.assertIn(alias("mine"), board)
        self.cli("sync", "--here", "--session", alias("peer"), "--path", "work/form.js", cwd=self.p, code=2)
        self.assertIn("sync report --here", (self.p/"AGENTS.md").read_text(encoding="utf8"))
        self.assertNotIn("permissionDecision", self.writing("peer", "work/other.js"))
        self.cli("records", "start", "越界", "--path", "../other", "--project", "report", code=2)

    def test_declared_overlap_rechecked_on_resume_and_wait_releases(self):
        key = self.start("one", "筛选", "--path", "work/date.py")
        name = "work/DATE.py" if os.name == "nt" else "work/date.py"
        self.cli("records", "wait", key, "--text", "等待新接口")
        other = self.start("two", "接口", "--path", name)
        self.cli("records", "resume", key, code=2)
        self.assertEqual("waiting", load(self.root, "records/tasks.json")[key]["state"])
        self.cli("records", "plan", other, "--text", "改用独立文件", "--path", "work/other.py")
        self.cli("records", "resume", key)

    def test_overlap_after_eighth_target_also_checked_when_resuming(self):
        patch_text = "*** Begin Patch\n" + "".join(f"*** Add File: work/{i}.txt\n+x\n" for i in range(9))
        self.hook("first", "PreToolUse", tool_name="apply_patch",
                  tool_input={"command": patch_text + "*** End Patch"})
        key, = load(self.root, "records/tasks.json")
        self.assertIn(key, self.writing("second", "work/8.txt")["permissionDecisionReason"])
        self.cli("records", "pause", key)
        self.assertNotIn("permissionDecision", self.writing("second", "work/8.txt"))
        self.cli("records", "resume", key, code=2)
        self.assertEqual("paused", load(self.root, "records/tasks.json")[key]["state"])

    def test_upgrade_preserves_later_edits(self):
        agents = self.p/"AGENTS.md"
        edited = agents.read_bytes()+b"\nmanual edit"
        agents.write_bytes(edited)
        receipt = self.data/"backups/connections/report.json"
        original = receipt.read_bytes()
        self.cli("connect", "report", "--upgrade", "--apply", code=2)
        self.assertEqual(edited, agents.read_bytes())
        self.assertEqual(original, receipt.read_bytes())

    def test_upgrades_only_managed_codex_files_and_undoes_to_original(self):
        self.cli("connect", "report", "--remove")
        config = self.p/".codex/hooks.json"
        original = b'{"hooks":{"Stop":[]},"unrelated":1}\n'
        config.write_bytes(original)
        self.cli("connect", "report", "--apply", "--skip-sessions")
        path = self.data/"backups/connections/report.json"
        state = json.loads(path.read_bytes())
        old = json.loads(config.read_bytes())
        del old["hooks"]["UserPromptSubmit"]
        config.write_bytes(json.dumps(old).encode())
        state["files"][".codex/hooks.json"]["hash"] = hashlib.sha256(config.read_bytes()).hexdigest()
        path.write_bytes(json.dumps(state).encode())
        preview = self.cli("connect", "report", "--upgrade")
        self.assertIn("hooks.json", preview)
        self.assertNotIn("UserPromptSubmit", config.read_text())
        self.cli("connect", "report", "--upgrade", "--apply")
        self.assertIn("UserPromptSubmit", json.loads(config.read_bytes())["hooks"])
        self.assertNotIn("UserPromptSubmit", (self.p/".claude/settings.local.json").read_text())
        self.cli("connect", "report", "--check")
        self.cli("connect", "report", "--remove")
        self.assertEqual(original, config.read_bytes())
