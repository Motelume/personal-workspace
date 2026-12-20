"""Exercise Codex end-of-turn repair using only a fresh workspace and its CLI."""
import hashlib
import json
import os
import unittest
from unittest.mock import patch

from test_ws2_runtime import Sandbox
from workspace_runtime import identity, load, task_stage


class StopHandoff(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--apply", "--skip-sessions")
        self.file = self.p/"work/note.md"

    def send(self, event, turn="turn-private", sid="dialog-private", client="codex", **extra):
        payload = dict(session_id=sid, turn_id=turn, hook_event_name=event, cwd=str(self.p),
                       last_assistant_message="PRIVATE CHAT", **extra)
        return json.loads(self.cli("hook", client, "report", cwd=self.p, stdin=json.dumps(payload)))

    def edit(self, content, turn="turn-private", **extra):
        result = self.send("PreToolUse", turn, tool_name="Write",
                           tool_input={"file_path": "work/note.md", "content": "PRIVATE PATCH"}, **extra)
        self.assertNotIn("permissionDecision", str(result))
        if content is not None:
            self.file.write_text(content, encoding="utf8")
        return next(iter(self.rows()))

    def rows(self):
        return load(self.root, "records/tasks.json")

    @unittest.skipUnless(os.name == "nt", "Windows sandbox staging")
    def test_host_prepares_single_use_stage_for_current_dialog_only(self):
        key = self.edit("PRIVATE FILE")
        sid = "dialog-private"
        alias = identity(sid)[:24]
        stage = task_stage(self.root, alias)
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "python ws.py records list"})
        self.assertFalse(stage.exists())
        cmd = {"command": f"python ws.py records progress {key} --text checked --next review"}
        self.send("PreToolUse", tool_name="Bash", tool_input=cmd)
        self.assertEqual(b"", stage.read_bytes())
        inode = stage.stat().st_ino
        with patch.dict(os.environ, CODEX_THREAD_ID=sid):
            self.cli("records", "progress", key, "--text", "checked", "--next", "review")
            self.assertFalse(stage.exists())
            self.assertEqual(inode, (self.data/"records/tasks.json").stat().st_ino)
            self.assertEqual("review", self.rows()[key]["step"])
            self.send("PreToolUse", tool_name="Bash", tool_input={"command": "python ws.py checkpoint --done one"})
            self.assertEqual(b"", stage.read_bytes())
            self.cli("checkpoint", "--done", "已核对", "--next", "review", "--checked", "通过")
            self.assertFalse(stage.exists())
            self.assertEqual("checkpoint", self.rows()[key]["history"][-1]["event"])
            stage.write_bytes(b"unfinished")
            self.cli("records", "progress", key, "--text", "new", "--next", "next", code=2)
            self.assertEqual(b"unfinished", stage.read_bytes())
            self.assertEqual("review", self.rows()[key]["step"])

    def test_changed_file_prompts_once_and_progress_reaches_peer(self):
        original = (self.p/"HANDOFF.md").read_bytes()
        key = self.edit("PRIVATE FILE")
        self.cli("records", "check", key, "--text", "已核对标题")
        self.assertEqual({}, self.send("Stop", sid="different"))
        self.assertEqual({}, self.send("Stop", agent_id="helper"))
        reply = self.send("Stop", stop_hook_active=False)
        self.assertEqual("block", reply.get("decision"))
        for text in ("records progress "+key, "--next", "--project report", "--session"):
            self.assertIn(text, reply["reason"])
        self.cli("records", "progress", key, "--text", "调整标题", "--next", "复核引用")
        self.assertEqual({}, self.send("Stop", stop_hook_active=True))
        self.assertEqual({}, self.send("Stop"))
        overview = self.send("UserPromptSubmit", sid="peer")["hookSpecificOutput"]["additionalContext"]
        for part in ("调整标题", "已核对标题", "复核引用"):
            self.assertIn(part, overview)
        self.assertNotIn("待补交接", overview)
        self.assertEqual(original, (self.p/"HANDOFF.md").read_bytes())
        self.assertEqual([key], list(self.rows()))
        for private in ("turn-private", "dialog-private", "PRIVATE CHAT", "PRIVATE PATCH", "PRIVATE FILE"):
            self.assertNotIn(private, str(self.rows())+str(reply)+overview)

    def test_no_model_repair_leaves_factual_gap_and_no_loop(self):
        key = self.edit("v1")
        self.assertEqual("block", self.send("Stop").get("decision"))
        self.edit("v2")
        self.assertEqual({}, self.send("Stop", stop_hook_active=True))
        self.assertEqual({}, self.send("Stop"))
        self.assertEqual("review", self.rows()[key]["state"])
        for view in (self.cli("records", "show", key), self.cli("sync", "report")):
            self.assertIn("待补交接", view)
            self.assertIn("work/note.md", view)
            self.assertIn("文件变化", view)
        self.assertEqual({}, self.send("Stop", turn="next"))
        self.cli("records", "finish", key, code=2)

    def test_duplicate_stop_cannot_keep_prompting_or_reuse_an_old_turn(self):
        key = self.edit("first")
        self.assertEqual("block", self.send("Stop").get("decision"))
        self.assertEqual({}, self.send("Stop"))
        self.assertEqual({}, self.send("Stop"))
        self.edit("new content", turn="newer")
        self.assertEqual({}, self.send("Stop", stop_hook_active=True))
        self.assertEqual("active", self.rows()[key]["state"])
        self.assertEqual("block", self.send("Stop", turn="newer").get("decision"))

    def test_delete_after_report_and_explicit_finish_before_stop(self):
        key = self.edit("first")
        self.cli("records", "progress", key, "--text", "首版", "--next", "回读")
        self.edit(None)
        self.file.unlink()
        self.cli("records", "check", key, "--text", "已确认移除")
        self.cli("records", "finish", key)
        self.assertEqual({}, self.send("Stop"))
        self.assertIn("删除 work/note.md", self.cli("sync", "report"))
        self.assertEqual("done", self.rows()[key]["state"])

    def test_read_only_failed_and_reverted_writes_do_not_prompt(self):
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "git status"})
        self.assertEqual({}, self.send("Stop"))
        self.assertEqual({}, self.rows())
        self.edit(None)
        self.assertEqual({}, self.send("Stop"))
        self.edit("new", turn="revert")
        self.file.unlink()
        self.assertEqual({}, self.send("Stop", turn="revert"))

    def test_only_progress_and_next_after_change_or_checkpoint_count(self):
        key = self.edit("one")
        self.cli("records", "progress", key, "--text", "完成前言", "--next", "核对摘要")
        self.assertEqual({}, self.send("Stop"))
        self.edit("two", turn="second")
        self.cli("records", "progress", key, "--text", "已核对")
        self.assertEqual("block", self.send("Stop", turn="second").get("decision"))
        self.cli("checkpoint", "--project", "report", "--record", key, "--done", "完成核对",
                 "--checked", "已复读", "--next", "交付")
        self.assertEqual({}, self.send("Stop", turn="second", stop_hook_active=True))
        self.assertNotIn("待补交接", self.cli("sync", "report"))
        self.edit("three", turn="third")
        self.assertEqual("block", self.send("Stop", turn="third").get("decision"))

    def test_same_turn_late_write_invalidates_old_progress_and_old_stop_is_ignored(self):
        key = self.edit("one")
        self.cli("records", "progress", key, "--text", "首版", "--next", "旧动作")
        self.edit("second")
        self.assertEqual({}, self.send("Stop", turn="older"))
        self.assertEqual("block", self.send("Stop").get("decision"))
        board = self.cli("sync", "report")
        self.assertNotIn("旧动作", board)
        self.assertIn("文件变化", board)

    def test_shell_checks_declared_paths_without_recording_command(self):
        alias = hashlib.sha256(b"dialog-private").hexdigest()[:24]
        self.cli("records", "start", "笔记", "--agent", "codex", "--session", alias, "--path", "work/note.md")
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "echo PRIVATE_COMMAND > work/note.md"})
        self.file.write_text("after")
        self.assertEqual("block", self.send("Stop").get("decision"))
        self.assertNotIn("PRIVATE_COMMAND", str(self.rows()))

    def test_previous_turn_does_not_certify_an_unobservable_shell_edit(self):
        key = self.edit("one")
        self.cli("records", "progress", key, "--text", "完成草稿", "--next", "核对第二段")
        self.assertEqual({}, self.send("Stop"))
        self.send("PreToolUse", turn="other", tool_name="Bash", tool_input={"command": "python build.py"})
        self.assertEqual({}, self.send("Stop", turn="other"))
        board = self.cli("sync", "report")
        self.assertIn("待补交接", board)
        self.assertNotIn("进展已记录", board)
        self.assertIn("Shell", board)

    def test_unknown_shell_after_progress_does_not_reuse_same_turn_note(self):
        key = self.edit("one")
        self.cli("records", "progress", key, "--text", "已复查", "--next", "旧的下一步")
        self.send("PreToolUse", tool_name="Bash", tool_input={"command": "python build.py"})
        self.assertEqual({}, self.send("Stop"))
        view = self.cli("sync", "report")
        self.assertNotIn("进展已记录", view)
        self.assertNotIn("旧的下一步", view)
        self.assertIn("待补交接", view)
        self.cli("records", "progress", key, "--text", "已核实构建", "--next", "跑测试")
        self.assertIn("跑测试", self.cli("sync", "report"))

    def test_untracked_ninth_file_after_progress_requires_review(self):
        key = self.edit("one")
        self.cli("records", "progress", key, "--text", "已核对", "--next", "继续交付第九项")
        for i in range(8):
            self.send("PreToolUse", tool_name="Write", tool_input={"file_path": f"work/item{i}.txt"})
        self.assertEqual({}, self.send("Stop"))
        status = self.cli("sync", "report")
        self.assertNotIn("继续交付第九项", status)
        self.assertIn("待补交接", status)

    def test_other_client_and_paused_dialog_do_not_prompt(self):
        key = self.edit("one")
        self.cli("records", "pause", key, "--text", "等待反馈")
        self.assertEqual({}, self.send("Stop"))
        self.edit("two", client="claude")
        self.assertEqual({}, self.send("Stop", client="claude"))
        self.assertEqual("paused", self.rows()[key]["state"])

    def test_host_cannot_read_reported_file_but_peer_still_gets_report_and_warning(self):
        key = self.edit(None)
        self.file.write_bytes(b"x" * (4_194_304+1))
        self.cli("records", "progress", key, "--text", "已生成附件", "--next", "复查关联")
        self.assertEqual({}, self.send("Stop"))
        report = self.send("SessionStart", sid="peer")["hookSpecificOutput"]["additionalContext"]
        for message in ("已生成附件", "复查关联", "无法独立核实", "尚未验证"):
            self.assertIn(message, report)
        self.assertNotIn("待补交接", report)
        self.assertTrue(self.rows()[key]["handoff_recorded"])
        self.edit("new", turn="next")
        self.cli("records", "progress", key, "--text", "更新", "--next", "核对")
        self.file.write_bytes(b"x" * (4_194_304+1))
        self.assertEqual("block", self.send("Stop", turn="next").get("decision"))

    def test_unreadable_after_write_requests_review_without_claiming_verified_change(self):
        key = self.edit(None)
        self.file.write_bytes(b"x" * (4_194_304+1))
        self.assertEqual("block", self.send("Stop").get("decision"))
        self.assertEqual({}, self.send("Stop", stop_hook_active=True))
        gap = self.rows()[key]["handoff_gap"]
        self.assertIn("无法确认内容", gap)
        self.assertNotIn("检测到文件变化", gap)

    def test_new_turn_rechecks_external_edit_even_when_stop_was_lost(self):
        key = self.edit("v1")
        self.cli("records", "progress", key, "--text", "首版", "--next", "发送")
        self.file.write_bytes(b"v2")
        before = self.rows()
        blocked = self.send("PreToolUse", turn="second", tool_name="Write", tool_input={"file_path": "work/note.md"})
        self.assertIn("records progress", str(blocked))
        self.assertEqual(before, self.rows())
        self.cli("records", "progress", key, "--text", "已核对外部变更", "--next", "追加")
        self.edit("v2+", turn="second")
