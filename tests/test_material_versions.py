"""An explicit replacement changes today's inputs without rewriting a historical release."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

import ws


class MaterialVersionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "workspace"
        self.cli("init", str(self.root))
        self.cli("new", "roster", "--title", "活动报名")
        self.project = self.root / "projects/roster"
        self.old = self.material("初稿", "甲\n乙\n丙\n")
        self.draft = self.project / "work/count.txt"
        self.draft.write_text("3\n", encoding="utf-8")
        self.publish("v1")

    def cli(self, *args, code=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            actual = ws.main(["--root", str(self.root), *args])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue()

    def material(self, folder, text):
        relative = f"materials/{folder}/名单.txt"
        path = self.project / relative
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")
        self.cli("register", "--input", relative)
        return relative

    def publish(self, name):
        self.cli("publish", name, "--file", "work/count.txt", "--registered",
                 "--check", "逐行核对有效名单", "--note", "保存本次点算")

    def test_confirmed_revision_and_parallel_same_name(self):
        archive = self.project / "deliverables/v1"
        before = {p.name: p.read_bytes() for p in archive.iterdir()}
        final = self.material("终稿", "甲\n丙\n")
        parallel = self.material("另一组", "丁\n")
        self.cli("register", "--input", final, "--replaces", self.old)
        old_report = self.cli("verify", "v1")
        self.assertIn(f"{self.old} → {final}", old_report)
        self.assertIn(f"{self.old} → {final}", self.cli("resume"))
        self.assertIn("当前依据与交付时相符：1/1", old_report)
        self.draft.write_text("2\n", encoding="utf-8")
        self.cli("publish", "formal", "--file", "work/count.txt", "--source", final,
                 "--check", "单独核对主办组", "--note", "主办组名单")
        report = self.cli("verify", "formal")
        missing = next(line for line in report.splitlines() if "未列入 formal" in line)
        self.assertIn(parallel, missing)
        self.assertNotIn(self.old, report)
        self.draft.write_text("3\n", encoding="utf-8")
        self.publish("combined")
        manifest = json.loads((self.project / "deliverables/combined/manifest.json").read_bytes())
        self.assertEqual([row["path"] for row in manifest["sources"]], [final, parallel])
        self.assertNotIn("未列入", self.cli("verify", "combined"))
        self.assertIn(f"{self.old} → {final}", self.cli("verify", "--history"))
        self.assertEqual(before, {p.name: p.read_bytes() for p in archive.iterdir()})

    def test_invalid_manual_relation_preserves_read_only_access_to_archive_and_handoff(self):
        cfg = self.project / "project.json"
        data = json.loads(cfg.read_bytes())
        data["input_replacements"] = {self.old: self.old}
        cfg.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        original = cfg.read_bytes()
        self.assertIn("材料替换", self.cli("doctor", "roster", code=2))
        self.assertIn("材料替换", self.cli("resume"))
        self.assertIn("活动报名", self.cli("resume"))
        report = self.cli("verify", "v1")
        self.assertIn("成果指纹通过", report)
        self.assertIn("材料替换", report)
        self.assertEqual(cfg.read_bytes(), original)

    def test_replaced_checkpoint_evidence_qualifies_the_original_action_in_every_entry(self):
        note = self.project / "HANDOFF.md"
        self.cli("checkpoint", "--done", "三人名单已校对", "--checked", "逐行已核",
                 "--evidence", self.old, "--next", "按初稿发出入场名单")
        saved = note.read_bytes()
        final = self.material("签字稿", "甲\n丙\n")
        self.cli("register", "--input", final, "--replaces", self.old)
        publications = ("交接引用的材料已被替换", f"{self.old} → {final}", "按初稿发出入场名单")
        for report in (self.cli("resume"), self.cli("list", "--next"), self.cli("status")):
            for expected in publications:
                self.assertIn(expected, report)
            self.assertLess(report.index(publications[0]), report.index(publications[2]))
        self.assertEqual(note.read_bytes(), saved)
        self.cli("register", "--undo-replacement", self.old)
        self.assertNotIn(publications[0], self.cli("status"))
        self.cli("register", "--input", final, "--replaces", self.old)
        self.cli("checkpoint", "--done", "两份对照完成", "--checked", "以签字稿为准",
                 "--evidence", self.old, "--evidence", final, "--next", "排版")
        for report in (self.cli("resume"), self.cli("list", "--next"), self.cli("status")):
            self.assertNotIn(publications[0], report)
            self.assertIn("排版", report)
