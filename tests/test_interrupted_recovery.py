"""Check user-visible recovery of staged deliveries and unregistered material files."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ws


class InterruptedRecoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-recovery-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "本机 '空间'"
        self.cli("init", self.root)
        self.cli("new", "review")
        self.project = self.root / "projects/review"
        self.materials = self.project / "materials"

    def cli(self, *args):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = ws.main(["--root", str(self.root), *map(str, args)])
        self.assertEqual(code, 0, out.getvalue())
        return out.getvalue()

    def test_opt_in_discovery_and_pasted_registration_preserve_old_and_new_files(self):
        old = self.materials / "初校.txt"
        old.write_text("A 3", encoding="utf-8")
        self.cli("register", "--input", "materials/初校.txt")
        new = self.materials / "终校" / "O'Brien [五月] 50%.txt"
        new.parent.mkdir()
        new.write_text("A 8", encoding="utf-8")
        hold = self.materials / ".编辑草稿"
        hold.mkdir()
        (hold / "未定案.txt").write_text("unfinished")
        other = self.base / "工作区外.md"
        other.write_text("unrelated")
        try:
            os.link(other, self.materials / "linked.txt")
        except OSError:
            pass
        elsewhere = self.base / "别处的资料"
        elsewhere.mkdir()
        (elsewhere / "另一项目.txt").write_text("unrelated")
        try:
            (self.materials / "外部快捷目录").symlink_to(elsewhere, target_is_directory=True)
        except OSError:
            pass
        self.cli("new", "diary")
        cfg = self.project / "project.json"
        original = cfg.read_bytes()
        regular_open = Path.open
        regular_iter = Path.iterdir
        def no_read(path, *args, **kwargs):
            if path.is_relative_to(self.materials):
                self.fail(f"查找候选不应读取内容：{path}")
            return regular_open(path, *args, **kwargs)
        def no_material_scan(path):
            if path.is_relative_to(self.materials):
                self.fail(f"普通自检不应遍历材料：{path}")
            return regular_iter(path)
        with patch.object(Path, "open", no_read):
            with patch.object(Path, "iterdir", no_material_scan):
                self.assertNotIn(" register --project ", self.cli("doctor"))
            report = self.cli("doctor", "--unregistered")
        self.assertIn("diary 的 materials/ 中未发现", report)
        commands = [line.strip() for line in report.splitlines() if " register --project " in line]
        self.assertEqual(len(commands), 1, report)
        self.assertIn("register --project review --input", commands[0])
        self.assertEqual(cfg.read_bytes(), original)
        command = commands[0]
        args = (["powershell", "-NoProfile", "-NonInteractive", "-Command", command + "\nexit $LASTEXITCODE"]
                if os.name == "nt" else ["sh", "-c", command])
        result = subprocess.run(args, cwd=self.base, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(cfg.read_bytes())["inputs"],
                         ["materials/初校.txt", new.relative_to(self.project).as_posix()])
        self.assertNotIn(" register --project ", self.cli("doctor", "review", "--unregistered"))
        self.assertEqual((old.read_text(encoding="utf-8"), new.read_text(encoding="utf-8")), ("A 3", "A 8"))

    def test_doctor_mentions_only_first_level_staging_without_inspecting_or_promoting_it(self):
        deliveries = self.project / "deliverables"
        stage = deliveries / ".pending-old"
        inside = stage / "version"
        inside.mkdir(parents=True)
        (inside / "manifest.json").write_text("{}", encoding="utf-8")
        unrelated = deliveries / ".个人记录"
        unrelated.mkdir()
        (unrelated / ".pending-nested").mkdir()
        (deliveries / ".pending-file").write_text("kept", encoding="utf-8")
        original_iter = Path.iterdir
        def shallow(path):
            if path.is_relative_to(stage) or path.is_relative_to(unrelated):
                self.fail(f"只需查看交付目录第一层：{path}")
            return original_iter(path)
        with patch.object(Path, "iterdir", shallow):
            report = self.cli("doctor", "review")
        self.assertIn("review/deliverables/.pending-old", report)
        self.assertIn("可能正在发布", report)
        self.assertNotIn(".pending-nested", report)
        self.assertNotIn(".pending-file", report)
        self.assertNotIn(".pending-old", self.cli("resume", "review"))
        self.assertTrue((inside / "manifest.json").is_file())
        self.assertFalse((deliveries / "version").exists())
