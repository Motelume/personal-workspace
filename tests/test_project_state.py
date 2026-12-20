"""Use the regular CLI with isolated records for projects at different stages."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws


class ProjectStateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-project-state-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "工作 区"
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(ws.main(["init", str(self.root)]), 0)
        self.repo = base / "周刊 原文"
        self.repo.mkdir()
        self.cli("new", "A", "--workflow", "brief", "--title", "春季读书会")
        self.cli("link", "B", self.repo, "--workflow", "brief")
        self.cli("new", "Z", "--workflow", "analysis", "--title", "本周报名")
        self.a = self.root / "projects/A"
        self.b = self.root / "projects/B"
        self.z = self.root / "projects/Z"
        # Old installations predate the structured status field.
        for folder in (self.a, self.b, self.z):
            path = folder / "project.json"
            cfg = json.loads(path.read_bytes())
            cfg.pop("project_state")
            path.write_text(json.dumps(cfg), encoding="utf8")

    def cli(self, *args, code=0, cwd=None):
        out = io.StringIO()
        with contextlib.chdir(cwd or self.root), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            actual = ws.main(["--root", str(self.root), *map(str, args)])
        self.assertEqual(actual, code, out.getvalue())
        return out.getvalue()

    def test_filtered_overview_does_not_change_the_default_or_original_plan(self):
        self.cli("checkpoint", "--project", "B", "--done", "已发校样", "--checked", "核对页数",
                 "--next", "按回复逐项改稿")
        note = (self.b / "HANDOFF.md").read_bytes()
        self.cli("use", "B")
        routing = (self.root / "workspace.json").read_bytes()
        self.cli("state", "春季读书会", "--set", "done")
        self.cli("state", "--set", "paused", "--reason", "等待作者邮件", cwd=self.repo)
        all_projects = self.cli("list")
        self.assertIn("A  春季读书会  [已完成]", all_projects)
        self.assertIn("* B  B  [已暂停　等待作者邮件]", all_projects)
        active = self.cli("list", "--next", "--state", "active")
        self.assertNotIn("Z  本周报名", active)
        self.assertIn("Z  本周报名", self.cli("list", "--state", "unregistered"))
        self.assertNotIn("等待作者邮件", active)
        self.assertNotIn("春季读书会", active)
        paused = self.cli("list", "--next", "--state", "paused")
        self.assertLess(paused.index("已暂停　等待作者邮件"), paused.index("原定下一步　按回复逐项改稿"))
        resumed = self.cli("resume", cwd=self.repo)
        self.assertLess(resumed.index("项目状态　已暂停　等待作者邮件"), resumed.index("下一步　按回复逐项改稿"))
        summary = (self.root / "STATUS.md").read_text(encoding="utf-8")
        self.assertLess(summary.index("**项目状态**"), summary.index("**原定下一步**"))
        self.assertIn("等待作者邮件", summary)
        self.assertEqual((self.b / "HANDOFF.md").read_bytes(), note)
        self.assertEqual((self.root / "workspace.json").read_bytes(), routing)
        self.cli("use", "A")
        self.assertIn("项目状态　已完成", self.cli("resume"))
        self.assertIn("A  春季读书会", self.cli("list", "--state", "done"))
        self.assertIn("B　已暂停", self.cli("state", cwd=self.repo))

    def test_legacy_active_and_repeated_updates_preserve_bytes(self):
        config = self.z / "project.json"
        old = config.read_bytes()
        self.assertNotIn("project_state", json.loads(old))
        self.assertIn("Z　状态未登记", self.cli("state", "Z"))
        self.assertNotIn("项目状态", self.cli("resume", "Z"))
        self.assertEqual(config.read_bytes(), old)
        self.assertIn("Z　进行中", self.cli("state", "Z", "--set", "active"))
        confirmed = config.read_bytes()
        self.assertEqual(json.loads(confirmed), dict(json.loads(old), project_state={"status": "active"}))
        with patch.object(ws, "atomic_text", side_effect=AssertionError("rewrote confirmed active state")):
            self.cli("state", "Z", "--set", "active")
            self.assertNotIn("状态未登记", self.cli("state", "Z"))
        self.assertEqual(config.read_bytes(), confirmed)
        self.cli("state", "Z", "--set", "paused", "--reason", "等补件")
        marked = config.read_bytes()
        status_file = self.root / "STATUS.md"
        saved = status_file.read_bytes()
        with patch.object(ws, "atomic_text", side_effect=AssertionError("rewrote unchanged state")):
            self.cli("state", "Z", "--set", "paused")
            self.cli("state", "Z", "--set", "paused", "--reason", "等补件")
            self.cli("state", "Z")
            self.cli("list", "--state", "paused")
        self.assertEqual(config.read_bytes(), marked)
        self.assertEqual(status_file.read_bytes(), saved)
        self.cli("state", "Z", "--set", "active")
        resumed = self.cli("resume", "Z")
        self.assertIn("项目状态　进行中", resumed)
        self.assertNotIn("等补件", resumed)
        self.assertIn("**项目状态**　进行中", status_file.read_text(encoding="utf-8"))
        self.assertEqual(json.loads(config.read_bytes())["project_state"], {"status": "active"})
        self.assertIn("没有可确认为「已暂停」的项目", self.cli("list", "--state", "paused"))

    def test_active_filter_distinguishes_registration_from_contradictory_handoff_text(self):
        for slug, next_step in (("A", "工作已暂停，等通知"), ("Z", "继续整理材料")):
            self.cli("checkpoint", "--project", slug, "--done", "整理旧项目",
                     "--checked", "已核对", "--next", next_step)
        self.cli("state", "Z", "--set", "active")
        originals = {p: p.read_bytes() for folder in (self.a, self.z)
                     for p in (folder / "project.json", folder / "HANDOFF.md")}
        for mode in ((), ("--next",)):
            with self.subTest(mode=mode):
                output = self.cli("list", "--state", "active", *mode)
                self.assertNotIn("A  春季读书会", output)
                legacy = self.cli("list", "--state", "unregistered", *mode)
                self.assertIn("A  春季读书会  [状态未登记]", legacy)
                self.assertIn("Z  本周报名  [进行中]", output)
                if mode:
                    self.assertIn("原定下一步　工作已暂停，等通知", legacy)
        self.assertIn("A　状态未登记", self.cli("state", "A"))
        self.assertNotIn("春季读书会", self.cli("list", "--state", "paused"))
        self.assertEqual(originals, {p: p.read_bytes() for p in originals})

    def test_invalid_reason_is_atomic_and_bad_state_can_be_repaired_independently(self):
        self.cli("state", "Z", "--set", "active")
        config = self.a / "project.json"
        original = config.read_bytes()
        self.cli("state", "A", "--reason", "等回复", code=2)
        self.cli("state", "A", "--set", "paused", "--reason", "甲\n乙", code=2)
        self.assertEqual(config.read_bytes(), original)
        data = json.loads(original)
        data["project_state"] = {"status": ["坏值"], "local_note": "保留"}
        config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        self.assertIn("project_state.status", self.cli("state", "A", code=2))
        preview = self.cli("resume", "A", code=2)
        self.assertIn("项目状态待核对", preview)
        self.assertIn("本轮目标", preview)
        self.assertIn("project_state.status", self.cli("doctor", "A", code=2))
        filtered = self.cli("list", "--state", "active", code=2)
        self.assertIn("Z  本周报名", filtered)
        self.assertIn("project_state.status", filtered)
        self.assertNotIn("A  春季读书会", filtered)
        self.cli("state", "A", "--set", "done", "--reason", "阶段结束")
        self.assertEqual(json.loads(config.read_bytes())["project_state"],
                         {"status": "done", "reason": "阶段结束", "local_note": "保留"})
        self.cli("doctor", "A")

    def test_hand_edit_during_configuration_write_is_preserved(self):
        config = self.a / "project.json"
        actual_save = ws.atomic_text

        def edit_first(path, text, *, expected_bytes):
            self.assertEqual(path, config)
            data = json.loads(config.read_bytes())
            data["manual"] = "后来补的说明"
            config.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return actual_save(path, text, expected_bytes=expected_bytes)

        with patch.object(ws, "atomic_text", side_effect=edit_first):
            self.assertIn("在保存期间已被编辑", self.cli("state", "A", "--set", "done", code=2))
        self.assertEqual(json.loads(config.read_bytes())["manual"], "后来补的说明")
        self.assertNotIn("project_state", json.loads(config.read_bytes()))
        self.cli("state", "A", "--set", "done")
        self.assertEqual(json.loads(config.read_bytes())["manual"], "后来补的说明")

    def test_finished_project_can_still_verify_its_release(self):
        (self.a / "work/总结.md").write_text("8 人参加", encoding="utf-8")
        (self.a / "materials/签到.txt").write_text("8", encoding="utf-8")
        self.cli("publish", "v1", "--project", "A", "--file", "work/总结.md", "--source", "materials/签到.txt",
                 "--check", "核对签到", "--note", "活动总结")
        release = self.a / "deliverables/v1"
        before = {path.name: path.read_bytes() for path in release.iterdir() if path.is_file()}
        self.cli("state", "A", "--set", "done")
        self.assertIn("deliverables/v1", self.cli("resume", "A"))
        self.cli("verify", "v1", "--project", "A")
        self.assertEqual({path.name: path.read_bytes() for path in release.iterdir() if path.is_file()}, before)

    def test_default_switch_before_lock_does_not_mark_either_project(self):
        records = {p: (p / "project.json").read_bytes() for p in (self.a, self.z)}
        actual_lock = ws.workspace_lock

        @contextlib.contextmanager
        def switch_first(root):
            ws.set_active(root, "A")
            with actual_lock(root):
                yield

        with patch.object(ws, "workspace_lock", switch_first):
            output = self.cli("state", "--set", "paused", code=2)
        self.assertIn("项目选择或目录关联已改变", output)
        self.assertIn(str(self.z), output)
        self.assertIn(str(self.a), output)
        self.assertEqual(records, {p: (p / "project.json").read_bytes() for p in records})


if __name__ == "__main__":
    unittest.main()
