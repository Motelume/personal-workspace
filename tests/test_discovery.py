import contextlib
import codecs
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws
from workspace_bootstrap import init_workspace


class ProjectDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "个人 工作区"
        init_workspace(ws.ENGINE, self.root)

    def command(self, *arguments):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = ws.main(["--root", str(self.root), *arguments])
        return code, output.getvalue()

    def new(self, name):
        code, report = self.command("new", name)
        self.assertEqual(code, 0, report)
        return self.root / "projects" / name

    @unittest.skipUnless(os.name == "nt", "Windows project lookup")
    def test_windows_alias_uses_on_disk_casing_in_every_entry_point(self):
        project = self.new("AI课题")
        if not project.with_name("ai课题").is_dir():
            self.skipTest("This directory uses case-sensitive Windows names")
        self.new("另一个")
        self.assertEqual(self.command("use", "ai课题")[0], 0)
        state = json.loads((self.root / "workspace.json").read_bytes())
        self.assertEqual(state["active"], "AI课题")
        self.assertIn("* AI课题", self.command("list")[1])
        self.assertEqual(self.command("doctor", "Ai课题")[0], 0)
        self.assertEqual(self.command("doctor")[0], 0)
        self.assertIn(str(project), self.command("resume", "aI课题")[1])

    def test_bad_project_remains_visible_without_hiding_other_projects(self):
        broken = self.new("A_旧项目") / "project.json"
        self.new("B_可接续")
        broken.write_bytes(b'{"schema": 1,')
        code, report = self.command("list")
        self.assertEqual(code, 2)
        for expected in ("A_旧项目", "需要修复", "* B_可接续", "project.json"):
            self.assertIn(expected, report)
        self.assertEqual(self.command("doctor", "B_可接续")[0], 0)
        self.assertEqual(self.command("resume", "B_可接续")[0], 0)
        self.assertEqual(broken.read_bytes(), b'{"schema": 1,')

    def test_exact_title_resolves_from_new_chat_but_duplicate_needs_id(self):
        title = "读书会 冬季选题"
        self.assertEqual(self.command("new", "winter", "--title", title)[0], 0)
        self.new("unrelated")
        self.assertIn(str(self.root / "projects/winter"), self.command("resume", title)[1])
        self.assertEqual(self.command("doctor", title)[0], 0)
        self.assertEqual(self.command("resume", "冬季")[0], 2)
        self.assertEqual(self.command("new", "archive", "--title", title)[0], 0)
        state = (self.root / "workspace.json").read_bytes()
        code, message = self.command("use", title)
        self.assertEqual(code, 2)
        for name in ("winter", "archive"):
            self.assertIn(name, message)
        self.assertEqual((self.root / "workspace.json").read_bytes(), state)
        self.assertEqual(self.command("resume", "winter")[0], 0)

    def test_id_precedes_title_and_unrelated_broken_record_does_not_hide_known_title(self):
        self.assertEqual(self.command("new", "ledger", "--title", "家庭账本")[0], 0)
        self.assertEqual(self.command("new", "different", "--title", "ledger")[0], 0)
        (self.new("broken") / "project.json").write_bytes(b"{")
        for label in ("家庭账本", "ledger"):
            code, message = self.command("resume", label)
            self.assertEqual(code, 0, message)
            self.assertIn(str(self.root / "projects/ledger"), message)

    def test_invalid_saved_selection_can_be_repaired_without_losing_other_settings(self):
        self.new("读书会")
        path = self.root / "workspace.json"
        original = {"schema": 1, "active": "读书 会", "本地选项": {"标签": ["中文", "保留"]}}
        path.write_text(json.dumps(original, ensure_ascii=False), encoding="utf-8")
        for action in (("list",), ("doctor",), ("resume",)):
            code, report = self.command(*action)
            self.assertEqual(code, 2)
            self.assertIn("ws.cmd use", report)
        self.assertIn("读书会", self.command("list")[1])
        self.assertEqual(self.command("resume", "读书会")[0], 0)
        self.assertEqual(self.command("doctor", "读书会")[0], 0)
        self.assertEqual(json.loads(path.read_bytes()), original)
        self.assertEqual(self.command("use", "读书会")[0], 0)
        self.assertEqual(json.loads(path.read_bytes()), {**original, "active": "读书会"})
        self.assertEqual(self.command("resume")[0], 0)

    def test_missing_workflow_only_affects_projects_using_it(self):
        self.new("读书会")
        project = self.new("备课")
        path = project / "project.json"
        data = json.loads(path.read_bytes())
        data["workflow"] = "analysis"
        path.write_text(json.dumps(data), encoding="utf-8")
        (self.root / "workflows" / "analysis.md").unlink()
        self.assertEqual(self.command("doctor", "读书会")[0], 0)
        self.assertEqual(self.command("doctor", "备课")[0], 2)
        self.assertEqual(self.command("doctor")[0], 2)
        code, report = self.command("resume", "备课")
        self.assertEqual(code, 0, report)
        self.assertIn("缺少本任务共用方法 workflows/analysis.md", report)
        self.assertNotIn("本任务共用方法  ", report)
        self.assertIn("从工作区源码恢复", report)

    def test_doctor_and_resume_explain_each_missing_project_directory(self):
        project = self.new("备课")
        for directory in ("materials", "work", "deliverables"):
            with self.subTest(directory=directory):
                (project / directory / ".gitkeep").unlink()
                (project / directory).rmdir()
                code, report = self.command("doctor", "备课")
                self.assertEqual(code, 2)
                self.assertIn(f"缺少项目目录 {directory}/", report)
                self.assertIn("从项目备份恢复", self.command("resume", "备课")[1])
                self.assertFalse((project / directory).exists())
                (project / directory).mkdir()
        self.assertEqual(self.command("doctor", "备课")[0], 0)

    def test_windows_device_name_does_not_replace_active_project(self):
        self.new("中文长题名_第三期")
        status = (self.root / "workspace.json").read_bytes()
        for name in ("con", "NUL", "COM1", "Lpt9"):
            with self.subTest(name=name):
                self.assertEqual(self.command("new", name)[0], 2)
                self.assertEqual(self.command("use", name)[0], 2)
                self.assertEqual((self.root / "workspace.json").read_bytes(), status)
        self.assertEqual([p.name for p in (self.root / "projects").iterdir() if p.is_dir()], ["中文长题名_第三期"])

    def checkpoint(self, name):
        return self.command("checkpoint", "--project", name, "--done", "核对两行\n手工复算",
                            "--checked", "两项一致", "--next", "补第三行")

    def test_checkpoint_preserves_exact_handwritten_bytes_and_line_endings(self):
        note = self.new("读书会") / "HANDOFF.md"
        for prefix, newline, separator in (
                (codecs.BOM_UTF8 + "旧文  \r\n第二行  \r\n\r\n".encode(), b"\r\n", b""),
                ("行末有空格  ".encode(), b"\n", b"\n\n"),
                ("已有一个换行  \n".encode(), b"\n", b"\n"),
                ("第一行\r第二行\r".encode(), b"\r", b"\r"),
                (codecs.BOM_UTF8, b"\n", b""),
        ):
            with self.subTest(prefix=prefix):
                note.write_bytes(prefix)
                code, report = self.checkpoint("读书会")
                self.assertEqual(code, 0, report)
                actual = note.read_bytes()
                self.assertTrue(actual.startswith(prefix + separator + "## 接续记录".encode()))
                addition = actual[len(prefix):]
                self.assertNotIn(b"\n", addition.replace(newline, b""))
                self.assertNotIn(b"\r", addition.replace(newline, b""))
                self.assertIn("手工复算".encode(), addition)

    def test_checkpoint_preserves_manual_save_during_update(self):
        note = self.new("读书会") / "HANDOFF.md"
        manual = "编辑器刚保存的内容  \r\n".encode()
        original_write = ws.atomic_text

        def save_in_editor(path, text, **kwargs):
            self.assertEqual(path, note)
            note.write_bytes(manual)
            return original_write(path, text, **kwargs)

        with patch.object(ws, "atomic_text", side_effect=save_in_editor):
            code, report = self.checkpoint("读书会")
        self.assertEqual(code, 2)
        self.assertIn("已被编辑", report)
        self.assertEqual(note.read_bytes(), manual)
        self.assertFalse(list(note.parent.glob(".writing-*")))

    def test_checkpoint_rejects_non_utf8_without_changing_bytes(self):
        note = self.new("读书会") / "HANDOFF.md"
        raw = "尚未转码的交接".encode("utf-16")
        note.write_bytes(raw)
        code, report = self.checkpoint("读书会")
        self.assertEqual(code, 2)
        self.assertIn("另存为 UTF-8", report)
        self.assertEqual(note.read_bytes(), raw)

    def test_explicit_checkpoint_survives_invalid_active_and_first_new_can_repair_it(self):
        state = self.root / "workspace.json"
        damaged = {"schema": 1, "active": "误填 的标题", "自定": ["保留"]}
        state.write_text(json.dumps(damaged, ensure_ascii=False), encoding="utf-8")
        project = self.new("首个项目")
        self.assertEqual(json.loads(state.read_bytes()), {**damaged, "active": "首个项目"})
        state.write_text(json.dumps(damaged, ensure_ascii=False), encoding="utf-8")
        code, report = self.checkpoint("首个项目")
        self.assertEqual(code, 0, report)
        self.assertEqual((project / "HANDOFF.md").read_text(encoding="utf-8").count("## 接续记录"), 1)
        self.assertEqual(json.loads(state.read_bytes()), damaged)


if __name__ == "__main__":
    unittest.main()
