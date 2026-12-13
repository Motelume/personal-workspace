"""Read-only migration checks for the default project and local repository routes."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ws


class MigrationRouteTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-migration-routes-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.old = self.base / "旧工作区"
        self.new = self.base / "新工作区"
        self.repo = self.base / "O'Brien 账本"
        self.repo.mkdir()
        (self.repo / "既有代码.py").write_bytes(b"private source")
        for root in (self.old, self.new):
            self.cli(root, "init", str(root))
        self.cli(self.old, "new", "alpha", "--title", "账本")
        self.cli(self.old, "link", "alpha", str(self.repo))
        self.cli(self.old, "new", "notes", "--title", "读书会")
        self.cli(self.old, "new", "archived")
        self.cli(self.old, "use", "alpha")
        for name in ("alpha", "notes"):
            shutil.copytree(self.old / "projects" / name, self.new / "projects" / name)
        self.cli(self.new, "use", "notes")

    def cli(self, root, *args, code=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            actual = ws.main(["--root", str(root), *args])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue()

    def snapshot(self):
        return {p.relative_to(self.base): p.read_bytes() for p in self.base.rglob("*") if p.is_file()}

    def test_differences_and_suggested_commands_preserve_project_trees(self):
        before = self.snapshot()
        ordinary_open, ordinary_iter = Path.open, Path.iterdir
        def protected_open(path, *args, **kwargs):
            if path.is_relative_to(self.repo):
                self.fail("检查不应读取原目录中的文件")
            return ordinary_open(path, *args, **kwargs)
        def protected_iter(path):
            if path.is_relative_to(self.repo):
                self.fail("检查不应枚举原目录")
            return ordinary_iter(path)
        with patch.object(Path, "open", protected_open), patch.object(Path, "iterdir", protected_iter):
            report = self.cli(self.new, "doctor", "--migrated-from", str(self.old), code=2)
        self.assertEqual(self.snapshot(), before)
        for text in ("旧空间 alpha", "当前 notes", "use alpha", "新空间尚未关联原目录",
                     "link alpha", "archived　只在旧空间", "notes　旧空间未关联原目录"):
            self.assertIn(text, report)
        self.assertNotIn("use archived", report)
        if os.name == "nt":
            self.assertIn("O''Brien 账本'", report)
        ordinary = self.cli(self.new, "doctor", "alpha")
        self.assertIn("本机尚未关联", ordinary)
        self.assertIn("按名查看项目记录可直接继续", ordinary)
        self.assertEqual(self.snapshot(), before)

        # Paste the exact commands from the report to verify quoting and the data root.
        lines = report.splitlines()
        use = next(line.split("　", 1)[1] for line in lines if "运行" not in line and " use alpha" in line)
        link = next(line.split("　", 1)[1] for line in lines if " link alpha " in line)
        for command in (link, use):
            argv = (["powershell", "-NoProfile", "-NonInteractive", "-Command", command + "\nexit $LASTEXITCODE"]
                    if os.name == "nt" else ["sh", "-c", command])
            result = subprocess.run(argv, cwd=Path.cwd(), capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr)
        agreed = self.cli(self.new, "doctor", "--migrated-from", str(self.old))
        self.assertIn("两边关联同一可访问目录", agreed)
        self.assertIn("旧空间 alpha　当前 alpha", agreed)

    def test_offline_and_overlapping_former_directory_are_reported_without_rebinding(self):
        self.cli(self.new, "link", "notes", str(self.repo))
        before = self.snapshot()
        conflict = self.cli(self.new, "doctor", "alpha", "--migrated-from", str(self.old), code=2)
        self.assertIn("与项目 notes", conflict)
        self.assertIn("选定本机实际目录后运行", conflict)
        self.assertNotIn("确认该位置仍是本项目后可运行", conflict)
        self.assertEqual(self.snapshot(), before)
        self.repo.rename(self.base / "搬迁后的账本")
        offline = self.cli(self.new, "doctor", "alpha", "--migrated-from", str(self.old), code=2)
        self.assertIn("旧位置待确认", offline)
        self.assertIn("找不到已指定的目录", offline)

    def test_different_local_directory_and_intentional_unlink_remain_usable(self):
        moved = self.base / "本机的实际位置"
        moved.mkdir()
        self.cli(self.new, "link", "alpha", str(moved))
        before = self.snapshot()
        report = self.cli(self.new, "doctor", "alpha", "--migrated-from", str(self.old))
        self.assertIn("当前已关联 " + str(moved), report)
        self.assertNotIn("--replace", report)
        self.assertEqual(self.snapshot(), before)
        self.cli(self.new, "unlink", "alpha")
        self.assertIn("本机尚未关联", self.cli(self.new, "doctor", "alpha"))
        self.assertIn("账本", self.cli(self.new, "resume", "alpha"))

    def test_paste_resume_repair_command_when_unbound_and_after_the_directory_moves(self):
        folder = self.repo
        for repair in (False, True):
            if repair:
                folder = self.base / "搬家后 [项目]'s"
                self.repo.rename(folder)
            report = self.cli(self.new, "resume", "alpha")
            command = next(line.strip() for line in report.splitlines() if " link alpha " in line)
            self.assertEqual("--replace" in command, repair)
            if os.name == "nt":
                script = "function Read-Host($prompt) { $env:REPAIR_DIR }\n" + command + "\nexit $LASTEXITCODE"
                argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
            else:
                argv = ["sh", "-c", command]
            completed = subprocess.run(argv, cwd=Path.cwd(), env={**os.environ, "REPAIR_DIR": str(folder)},
                                       input=(str(folder) + "\n").encode("utf-8"), capture_output=True, timeout=30)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("原项目目录　" + str(folder), self.cli(self.new, "resume", "alpha"))
