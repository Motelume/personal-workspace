"""A damaged historical receipt must not hide a working project or silently select a release."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws


class DamagedHistoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-damaged-history-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "workspace"
        self.cli("init", str(self.root))
        self.cli("new", "books", "--workflow", "brief", "--goal", "核对本期书单")
        self.project = self.root / "projects/books"
        self.releases = self.project / "deliverables"
        (self.project / "materials/votes").write_text("A A B", encoding="utf-8")
        (self.project / "work/summary").write_text("A", encoding="utf-8")
        self.cli("checkpoint", "--done", "已收到票单", "--checked", "三张票",
                 "--next", "准备两条读书会问题")
        for version in ("v1", "v2"):
            self.cli("publish", version, "--file", "work/summary", "--source", "materials/votes",
                     "--check", "已核三票", "--note", "保存书单")

    def cli(self, *args, code=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            actual = ws.main(["--root", str(self.root), *args])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue()

    def test_one_damaged_version_keeps_handoff_and_explicit_verification(self):
        bad = self.releases / "v1/manifest.json"
        bad.write_bytes(b"{")
        before = {p: p.read_bytes() for p in self.releases.rglob("*") if p.is_file()}
        with patch("workspace_delivery.fingerprint", side_effect=AssertionError("hashed an output")):
            resumed = self.cli("resume")
            root_status = self.cli("status", "--refresh")
        self.assertIn("核对本期书单", resumed)
        self.assertIn("verify --history --project books", resumed)
        for report in (resumed, root_status):
            self.assertIn("准备两条读书会问题", report)
            self.assertIn("暂不能确定最近正式版本", report)
            self.assertIn("deliverables/v1", report)
            self.assertIn("manifest.json 不是完整有效的 UTF-8 JSON", report)
            self.assertIn("verify v2 --project books", report)
            self.assertNotIn("先核验已保存的 v2", report)
        self.assertIn("verify v2 --project books", self.cli("verify", code=2))
        self.assertIn("不是完整有效", self.cli("verify", "v1", code=2))
        self.assertIn("当前依据与交付时相符：1/1", self.cli("verify", "v2"))
        self.assertIn("books/deliverables/v1", self.cli("doctor", code=2))
        self.assertEqual(before, {p: p.read_bytes() for p in self.releases.rglob("*") if p.is_file()})

    def test_all_unreadable_versions_give_separate_causes(self):
        first = self.releases / "v1/manifest.json"
        first.write_bytes(b'{"created_at":"yesterday"}')
        second = self.releases / "v2/manifest.json"
        second.rename(second.with_name("leftover.txt"))
        (self.releases / ".pending-extra").mkdir()
        ordinary = (self.cli("resume"), self.cli("status", "--refresh"), self.cli("verify", code=2))
        inspection = self.cli("doctor", code=2)
        for report in (*ordinary, inspection):
            self.assertIn("deliverables/v1", report)
            self.assertIn("交付时间", report)
            self.assertIn("deliverables/v2", report)
            self.assertIn("缺少完整凭据", report)
            self.assertNotIn("尚无已登记的交付版本", report)
        for report in ordinary:
            self.assertNotIn(".pending-extra", report)
        self.assertIn("交付暂存目录", inspection)
        self.assertIn("books/deliverables/.pending-extra", inspection)

    def test_ambiguous_receipt_and_hardlink_are_isolated(self):
        (self.releases / "v1/receipt.json").write_text("{}", encoding="utf-8")
        external = self.root.parent / "original"
        external.write_text("这份原件不应被读取", encoding="utf-8")
        folder = self.releases / "v3"
        folder.mkdir()
        os.link(external, folder / "manifest.json")
        for report in (self.cli("resume"), self.cli("doctor", code=2)):
            self.assertIn("deliverables/v1", report)
            self.assertIn("两份不同", report)
            self.assertIn("deliverables/v3", report)
            self.assertIn("链接", report)
            self.assertNotIn("这份原件不应被读取", report)
        self.assertIn("成果指纹通过", self.cli("verify", "v2"))

    def test_merged_receipt_cannot_select_a_conflicting_publication_date(self):
        receipt = self.releases / "v1/manifest.json"
        original = receipt.read_bytes()
        receipt.write_bytes(original.replace(b'{', b'{"created_at":"2099-01-01T00:00:00+08:00",', 1))
        for report in (self.cli("resume"), self.cli("verify", code=2), self.cli("verify", "v1", code=2)):
            self.assertIn("created_at 重复", report)
        self.assertIn("成果指纹通过", self.cli("verify", "v2"))

    def test_merged_active_project_cannot_redirect_a_checkpoint(self):
        self.cli("new", "ledger", "--goal", "核账")
        state = self.root / "workspace.json"
        state.write_bytes(b'{"schema":1,"active":"ledger","active":"books"}')
        paths = [state, self.root / "STATUS.md", *(self.root / "projects").glob("*/HANDOFF.md")]
        before = {path: path.read_bytes() for path in paths}
        for args in (("use", "books"), ("checkpoint", "--done", "已对账", "--checked", "合计正确",
                                      "--next", "填写明细")):
            self.assertIn("active 重复", self.cli(*args, code=2))
        self.assertEqual(before, {path: path.read_bytes() for path in paths})

    def test_merged_input_lists_preserve_both_lists_for_review(self):
        config = self.project / "project.json"
        saved = config.read_bytes().replace(b'{', b'{"inputs":[],"inputs":["materials/votes"],', 1)
        config.write_bytes(saved)
        self.assertIn("inputs 重复", self.cli("register", "--input", "materials/votes", code=2))
        self.assertEqual(config.read_bytes(), saved)
