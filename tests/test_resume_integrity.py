"""Trust the facts on disk, including earlier sealed checkpoints and later work."""
import json
from test_ws2_runtime import Sandbox


class Continuation(Sandbox):
    def view(self):
        return json.loads(self.cli("resume", "--json"))

    def note(self, done="确认口径", step="计算活动人数", *extra):
        self.cli("checkpoint", "--done", done, "--checked", "核对过名单", "--next", step, *extra)

    def test_finished_without_progress_and_archiving_do_not_repeat(self):
        self.note()
        key = self.cli("records", "start", "统计参加人数").split()[0]
        self.cli("records", "check", key, "--text", "表格逐行核对")
        self.cli("records", "finish", key, "--text", "已算出 23 人")
        for archived in (False, True):
            if archived:
                self.cli("records", "archive", key)
            view = self.view()
            self.assertEqual("review", view["mode"])
            self.assertEqual(key, view["recent"]["id"])
            self.assertIn("23 人", view["recent"]["progress"])
            self.assertNotIn("计算活动人数", self.cli("resume", "--smart"))
        self.note("收到确认", "封存表格")
        self.assertEqual("封存表格", self.view()["action"])

    def test_ordinary_closure_of_task_after_its_checkpoint_is_not_new_work(self):
        key = self.cli("records", "start", "会议纪要").split()[0]
        self.note("已完成", "交给负责人", "--record", key)
        self.cli("records", "finish", key, "--text", "交接完毕")
        self.assertEqual("交给负责人", self.view()["action"])

    def test_new_task_check_without_explicit_finish_note_counts_as_work(self):
        self.note()
        key = self.cli("records", "start", "核验名单").split()[0]
        self.cli("records", "check", key, "--text", "核验完成")
        self.cli("records", "finish", key)
        self.assertEqual("核验完成", self.view()["recent"]["progress"])

    def test_earlier_damaged_decision_blocks_recall_and_matching_release(self):
        self.note("确认范围", "汇总", "--decision-key", "Scope", "--decision", "按人")
        item = self.cli("knowledge", "inbox").split()[0]
        self.cli("knowledge", "keep", item, "--confirm")
        self.assertIn("按人", self.cli("knowledge", "recall"))
        (self.p / "materials/in").write_text("abc")
        (self.p / "work/out").write_text("123")
        self.cli("register", "--input", "materials/in")
        self.cli("publish", "v1", "--file", "work/out", "--registered",
                 "--check", "相符", "--note", "版次")
        self.note("完成计算", "通知参与者")
        note = self.p / "HANDOFF.md"
        raw = note.read_text(encoding="utf8")
        self.assertEqual("v1", self.view()["release"]["version"])
        for change in ("具名约定 [scope]　按行", ""):
            altered = raw.replace("具名约定 [scope]　按人", change)
            self.assertNotEqual(raw, altered)
            note.write_text(altered, encoding="utf8")
            view = self.view()
            self.assertEqual("review", view["mode"])
            self.assertIsNone(view["decisions"])
            self.assertIsNone(view["release"]["version"])
            self.assertEqual([], view["memories"])
            self.assertNotIn("通知参与者", self.cli("resume", "--smart"))
            self.assertIn("无法确定当前具名约定", self.cli("verify", "v1"))
            self.assertIn("指纹", self.cli("decisions"))
        note.write_text(raw, encoding="utf8")
        self.assertEqual({"scope": "按人"}, self.view()["decisions"])

    def test_lost_retirement_line_does_not_revive_old_rule(self):
        self.note("确认范围", "汇总", "--decision-key", "计数", "--decision", "按人")
        self.note("结束", "整理书目", "--retire-decision", "计数", "--decision", "退出")
        self.note("整理完", "归档")
        note = self.p / "HANDOFF.md"
        lines = note.read_text(encoding="utf8").splitlines(keepends=True)
        note.write_text("".join(line for line in lines if not line.startswith("取消约定")), encoding="utf8")
        self.assertIsNone(self.view()["decisions"])
        self.assertNotIn("按人", self.cli("resume", "--smart"))

    def test_missing_delivery_dir_is_a_risk_not_a_fresh_project(self):
        self.note()
        dest = self.p / "deliverables"
        dest.rename(self.p / "not-here")
        view = self.view()
        self.assertEqual("review", view["mode"])
        self.assertIn("deliverables", str(view))
        self.assertFalse(dest.exists())
