"""Smart resume through the installed CLI and a disposable project."""
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

from test_ws2_runtime import Sandbox
from workspace_runtime import identity


class SmartResume(Sandbox):
    def data_view(self):
        return json.loads(self.cli("resume", "--here", "--json", cwd=self.p))

    def checkpoint(self, *extra, plan="执行旧动作"):
        self.cli("checkpoint", "--done", "已完成初稿", "--checked", "目检", "--next", plan, *extra)

    def publish(self, version):
        (self.p / "work/out.txt").write_text(version)
        self.cli("publish", version, "--file", "work/out.txt", "--registered", "--check", "ok", "--note", version)

    def test_effective_decision_replacement_invalidates_existing_release(self):
        (self.p / "materials/v1").write_text("abc")
        self.cli("register", "--input", "materials/v1")
        self.checkpoint("--decision-key", "范围", "--decision", "按行")
        self.publish("v1")
        view = self.data_view()
        self.assertEqual("v1", view["release"]["version"])
        self.assertIn("out.txt", view["release"]["files"][0])
        self.assertIn("verify --history", view["command"])
        self.checkpoint("--decision-key", "范围", "--decision", "按人", plan="按新范围重做汇总")
        view = self.data_view()
        self.assertEqual({"范围": "按人"}, view["decisions"])
        self.assertEqual("按新范围重做汇总", view["proposal"])
        self.assertNotEqual(view["proposal"], view["action"])
        self.assertIsNone(view["release"]["version"])
        self.assertNotIn("执行旧动作", self.cli("resume", "--smart"))
        self.publish("v2")
        (self.p / "materials/v2").write_text("new")
        self.cli("register", "--input", "materials/v2", "--replaces", "materials/v1")
        view = self.data_view()
        self.assertEqual(["materials/v2"], view["inputs"])
        self.assertIsNone(view["release"]["version"])

    def test_damaged_latest_keeps_older_checked_file_without_marking_latest_safe(self):
        (self.p / "materials/source").write_text("abc")
        self.cli("register", "--input", "materials/source")
        self.checkpoint()
        self.publish("v1")
        self.publish("v2")
        Path(self.data_view()["release"]["files"][0]).write_text("corrupted")
        view = self.data_view()
        self.assertEqual("v1", view["release"]["version"])
        self.assertIn("v2", str(view["release"]["reasons"]))
        self.assertEqual("review", view["mode"])
        (self.p / "materials/source").write_text("changed")
        self.assertIsNone(self.data_view()["release"]["version"])

    def test_changed_file_same_size_and_time_hides_obsolete_step(self):
        doc = self.p / "work/draft.md"
        doc.write_text("abc")
        self.checkpoint("--evidence", "work/draft.md", "--fingerprint")
        self.assertEqual("plan", self.data_view()["mode"])
        stamp = doc.stat()
        doc.write_text("def")
        os.utime(doc, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        view = self.data_view()
        self.assertEqual("review", view["mode"])
        self.assertEqual(0, view["evidence"]["passed"])
        self.assertIn("draft.md", view["evidence"]["failures"][0])
        self.assertNotIn("执行旧动作", self.cli("context", "--budget", "500"))

    def test_hold_and_missing_snapshot_are_never_verified(self):
        (self.p / "work/draft.md").write_text("abc")
        self.checkpoint("--evidence", "work/draft.md")
        view = self.data_view()
        self.assertEqual("未保存指纹", view["evidence"]["status"])
        self.assertEqual("review", view["mode"])
        self.cli("state", "--set", "paused", "--reason", "等待老师")
        view = self.data_view()
        self.assertIn("等待老师", view["action"])
        self.assertEqual("hold", view["mode"])

    def test_latest_dialog_is_not_auto_recovered_or_marked_delivered(self):
        self.cli("connect", "report", "--apply", "--skip-sessions")
        self.checkpoint()
        sid = "writer"
        key = self.cli("records", "start", "编辑草稿 token=NOT_FOR_OTHERS", "--agent", "codex",
                       "--session", identity(sid)[:24], "--path", "work/note.txt").split()[0]
        event = dict(session_id=sid, hook_event_name="PreToolUse", tool_name="Write",
                     tool_input={"file_path": "work/note.txt"}, cwd=str(self.p))
        self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(event))
        (self.p / "work/note.txt").write_text("private")
        ledger = self.data / "records/tasks.json"
        before = ledger.read_bytes()
        with patch.dict(os.environ, CODEX_THREAD_ID="reader"):
            data = self.data_view()
            self.assertEqual("其他对话", data["tasks"][0]["owner"])
            self.assertTrue(data["tasks"][0]["gap"])
            self.assertIn(key, data["command"])
            self.assertNotIn("NOT_FOR_OTHERS", str(data))
            text = self.cli("context", "--budget", "500")
            self.assertIn(key, text)
            self.assertNotIn("执行旧动作", text)
        with patch.dict(os.environ, CODEX_THREAD_ID=sid):
            self.assertEqual("本对话", self.data_view()["tasks"][0]["owner"])
        self.assertEqual(before, ledger.read_bytes())
        self.assertFalse((self.data/"cache/dialogs-report.json").exists())
        event.update(session_id="reader", hook_event_name="SessionStart")
        context = json.loads(self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(event)))
        prompt = context["hookSpecificOutput"]["additionalContext"]
        self.assertIn(key, prompt)
        self.assertIn("resume report --here --smart", prompt)

    def test_project_isolation_git_detection_and_wrong_here(self):
        outside = self.base / "outside"
        repo = outside / "plain"
        repo.mkdir(parents=True)
        git_env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
        subprocess.run(["git", "init", "-q", outside], check=True, env=git_env)
        self.cli("link", "external", repo)
        self.cli("new", "default")
        self.assertIsNone(json.loads(self.cli("resume", "--here", "--json", cwd=repo))["git"])
        self.cli("resume", "default", "--here", "--json", cwd=repo, code=2)
        subprocess.run(["git", "init", "-q", "-b", "codex/current", repo], check=True, env=git_env)
        (repo/"draft.txt").write_text("x")
        with patch.dict(os.environ, GIT_DIR=str(outside/".git")):
            result = json.loads(self.cli("resume", "--here", "--json", cwd=repo))
        self.assertEqual("external", result["project"])
        self.assertEqual("codex/current", result["git"]["branch"])
        self.assertEqual(1, result["git"]["untracked"])
        self.assertEqual("default", json.loads(self.cli("resume", "--json"))["project"])

    def test_concurrent_update_aborts_recommendation(self):
        from workspace_resume import collect
        with patch("workspace_resume.changes", side_effect=[1, 2]):
            with self.assertRaisesRegex(ValueError, "已变化"):
                collect(self.root, self.p)

    def test_closed_task_newer_than_handoff_blocks_duplicate_execution(self):
        self.checkpoint()
        key = self.cli("records", "start", "编辑资料").split()[0]
        self.cli("records", "progress", key, "--text", "新汇总已完成", "--next", "历史安排")
        self.cli("records", "check", key, "--text", "内容已复核")
        self.cli("records", "finish", key)
        view = self.data_view()
        self.assertEqual("review", view["mode"])
        self.assertIn(key, view["command"])
        self.assertEqual([], view["tasks"])
        self.assertEqual("新汇总已完成", view["recent"]["progress"])
        self.assertNotIn("历史安排", str(view))
        self.checkpoint(plan="现在归档")
        self.assertEqual("现在归档", self.data_view()["action"])

    def test_changed_generated_handoff_cannot_supply_unverified_instructions(self):
        self.checkpoint("--decision-key", "计算", "--decision", "按月")
        note = self.p / "HANDOFF.md"
        note.write_text(note.read_text(encoding="utf8").replace("执行旧动作", "未经核对的动作"), encoding="utf8")
        data = self.data_view()
        self.assertEqual("review", data["mode"])
        self.assertIsNone(data["decisions"])
        self.assertNotIn("未经核对的动作", str(data))

    def test_readable_text_does_not_silently_clip_a_long_instruction(self):
        instruction = "完整检查" * 50 + "，只在副本中执行"
        self.checkpoint(plan=instruction)
        self.assertEqual(instruction, self.data_view()["action"])
        self.assertIn(instruction, self.cli("resume", "--smart"))
