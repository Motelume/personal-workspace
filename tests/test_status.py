import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from workspace_status import BEGIN, END, refresh_status
from ws import set_active


class StatusTests(unittest.TestCase):
    def test_manual_status_edit_survives_during_staged_save(self):
        replacement=self.raw.replace("我的备注","同事刚写下的安排").encode()
        with patch("workspace_common.os.fsync", side_effect=lambda _: self.status.write_bytes(replacement)):
            with self.assertRaisesRegex(ValueError,"已被编辑"):
                refresh_status(self.root)
        self.assertEqual(self.status.read_bytes(),replacement)

    def test_manual_workspace_edit_survives_switch_and_retry(self):
        path=self.root/"workspace.json"
        edited=json.dumps({"schema":1,"active":None,"个人选项":"新加的值"},ensure_ascii=False).encode()
        with patch("workspace_common.os.fsync", side_effect=lambda _: path.write_bytes(edited)):
            with self.assertRaisesRegex(ValueError,"已被编辑"):
                set_active(self.root,"analysis")
        self.assertEqual(path.read_bytes(),edited)
        set_active(self.root,"analysis")
        self.assertEqual(json.loads(path.read_bytes()),{"schema":1,"active":"analysis","个人选项":"新加的值"})

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-status-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.status = self.root / "STATUS.md"
        self.raw = f"\ufeff# 手工状态\r\n\r\n两行  \r\n{BEGIN}\r\n旧摘要\r\n{END}\r\n\r\n我的备注\r\n"
        self.status.write_bytes(self.raw.encode())
        self.select(None)

    def select(self, name):
        (self.root / "workspace.json").write_text(json.dumps({"schema": 1, "active": name}), encoding="utf-8")

    def project(self, name):
        path = self.root / "projects" / name
        path.mkdir(parents=True)
        (path / "project.json").write_text(json.dumps({"schema": 1, "title": f"{name}课题", "workflow": "brief"}), encoding="utf-8")
        (path / "TASK.md").write_text("# 目标", encoding="utf-8")
        (path / "HANDOFF.md").write_text("**当前状态**　已接收材料。\n\n**下一步**　核对第一行。", encoding="utf-8")
        self.select(name)
        return path

    def version(self, project, name, date, filename="manifest.json"):
        path = project / "deliverables" / name
        path.mkdir(parents=True)
        (path / filename).write_text(json.dumps({"created_at": date}), encoding="utf-8")

    def test_unselected_workspace_replaces_only_block_and_preserves_bom_crlf(self):
        self.assertTrue(refresh_status(self.root))
        data = self.status.read_bytes()
        prefix, suffix = self.raw.split("旧摘要")
        self.assertTrue(data.startswith(prefix.encode()))
        self.assertTrue(data.endswith(suffix.encode()))
        self.assertIn("尚未选中项目".encode(), data)
        self.assertNotIn(b"\n", data.replace(b"\r\n",b""))
        before = self.status.stat().st_mtime_ns
        self.assertFalse(refresh_status(self.root))
        self.assertEqual(before, self.status.stat().st_mtime_ns)

    def test_switches_project_and_uses_only_latest_checkpoint(self):
        self.project("甲")
        refresh_status(self.root)
        path = self.project("乙")
        (path / "HANDOFF.md").write_text(
            "# 项目\n\n## 接续记录 · 01:00\n已完成　旧进展\n下一步　旧计划\n\n"
            "## 接续记录 · 02:00\n已完成　来源见 [清单](materials/证据.md)。\n\n下一步　填写新摘要。", encoding="utf-8")
        self.version(path, "v20", "2026-11-18T23:00:00+08:00")
        self.version(path, "v2", "2026-11-19T02:00:00+08:00", "receipt.json")
        (path / "deliverables/.pending-123").mkdir()
        self.assertTrue(refresh_status(self.root))
        text = self.status.read_text(encoding="utf-8-sig")
        for value in ("乙课题", "projects/乙/TASK.md", "projects/乙/HANDOFF.md",
                      "projects/乙/deliverables/v2/receipt.json", "来源见 清单", "填写新摘要"):
            self.assertIn(value, text)
        for value in ("甲课题", "旧计划", "旧进展", "v20", ".pending", "](materials/", str(self.root)):
            self.assertNotIn(value, text)
        self.assertFalse(refresh_status(self.root))

    def test_first_handoff_and_legacy_headings(self):
        path = self.project("demo")
        refresh_status(self.root)
        text = self.status.read_text(encoding="utf-8-sig")
        self.assertIn("已接收材料。", text)
        self.assertIn("核对第一行。", text)
        self.assertIn("尚无已登记的正式版本", text)
        (path / "HANDOFF.md").write_text("# 老项目\n\n## 上次做到哪\n\n已完成访谈。\n\n## 下次继续\n\n整理编码。", encoding="utf-8")
        self.assertTrue(refresh_status(self.root))
        text = self.status.read_text(encoding="utf-8-sig")
        self.assertIn("已完成访谈。", text)
        self.assertIn("整理编码。", text)

    def test_manual_only_and_damaged_marker_files(self):
        manual = b"# A wholly hand-written status\r\n"
        self.status.write_bytes(manual)
        self.assertFalse(refresh_status(self.root))
        self.assertEqual(self.status.read_bytes(), manual)
        for text in (BEGIN, END, END + "\n" + BEGIN, BEGIN + "\n" + END + "\n" + END,
                     "<!-- workspace-status:edited -->\n" + END):
            original = text.encode()
            self.status.write_bytes(original)
            with self.subTest(markers=text), self.assertRaisesRegex(ValueError, "标记"):
                refresh_status(self.root)
            self.assertEqual(self.status.read_bytes(), original)

    def test_missing_or_escaped_active_project_keeps_manual_bytes(self):
        for active in ("missing", "../outside", "D:/外部"):
            self.select(active)
            with self.subTest(active=active), self.assertRaises(ValueError):
                refresh_status(self.root)
            self.assertEqual(self.status.read_bytes(), self.raw.encode())
        self.status.unlink()
        with self.assertRaisesRegex(ValueError,"STATUS.md"):
            refresh_status(self.root)

    def test_hardlinked_status_and_bad_receipt_do_not_change_other_files(self):
        copy = self.root / "manual.md"
        os.link(self.status, copy)
        with self.assertRaises(ValueError):
            refresh_status(self.root)
        self.assertEqual(copy.read_bytes(), self.raw.encode())
        copy.unlink()
        path = self.project("case")
        self.version(path, "v1", "yesterday")
        receipt = path / "deliverables/v1/manifest.json"
        original = receipt.read_bytes()
        self.assertTrue(refresh_status(self.root))
        summary = self.status.read_text(encoding="utf-8")
        self.assertIn("manifest.json 缺少带时区的交付时间", summary)
        self.assertIn("我的备注", summary)
        self.assertIn("核对第一行。", summary)
        self.assertEqual(receipt.read_bytes(), original)

    def test_manual_edit_while_summary_is_being_read_is_not_lost(self):
        import workspace_status
        summary = workspace_status.summary
        def edit(root):
            self.status.write_bytes(self.status.read_bytes() + b"user edited this line\r\n")
            return summary(root)
        with patch("workspace_status.summary", edit), self.assertRaisesRegex(ValueError, "已修改"):
            refresh_status(self.root)
        self.assertTrue(self.status.read_bytes().endswith(b"user edited this line\r\n"))

    def test_handoff_text_cannot_create_another_editable_block(self):
        path = self.project("notes")
        (path / "HANDOFF.md").write_text("已完成　提到了 " + END + "\n下一步　[外站](https://example.com)", encoding="utf-8")
        refresh_status(self.root)
        text = self.status.read_text(encoding="utf-8-sig")
        self.assertEqual(text.count(END),1)
        self.assertNotIn("example.com",text)
        self.assertFalse(refresh_status(self.root))
