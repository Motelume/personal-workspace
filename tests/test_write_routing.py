import contextlib
from io import StringIO
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ws
from workspace_bootstrap import init_workspace
import workspace_intake


class WriteRoutingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-write-route-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "工作区"
        self.x = self.base / "甲目录"
        self.y = self.base / "乙目录"
        for folder in (self.x, self.y):
            (folder / "src").mkdir(parents=True)
            (folder / "src/依据.txt").write_text(folder.name, encoding="utf-8")
        init_workspace(ws.ENGINE, self.root)
        for name in ("mapped", "current", "anchor"):
            self.cli("new", name)
        self.cli("link", "mapped", self.x)
        self.project = self.root / "projects/mapped"
        (self.project / "materials/材料.txt").write_text("材料", encoding="utf-8")
        (self.project / "work/成果.txt").write_text("内容", encoding="utf-8")
        self.checkpoint = ("checkpoint", "--done", "核对甲原件", "--checked", "点收成功", "--next", "继续核对")

    def cli(self, *args, cwd=None, code=0):
        output = StringIO()
        with contextlib.chdir(cwd or self.root), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = ws.main(["--root", str(self.root), *map(str, args)])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def data(self):
        files = [self.root / "workspace.json", self.root / "STATUS.md"]
        for folder in (self.root / "projects", self.x, self.y):
            files.extend(path for path in folder.rglob("*") if path.is_file())
        return {path: path.read_bytes() for path in files}

    @contextlib.contextmanager
    def before_lock(self, change, module=ws):
        original = module.workspace_lock
        after_change = {}

        @contextlib.contextmanager
        def interleave(root, **options):
            with patch.object(module, "workspace_lock", original):
                change()
                after_change.update(self.data())
            with original(root, **options):
                yield

        with patch.object(module, "workspace_lock", interleave):
            yield after_change
        self.assertTrue(after_change, "no writer lock was reached")

    def second_cli(self, *args):
        subprocess.run([sys.executable, "-X", "utf8", "-B", str(self.root / "ws.py"), *map(str, args)],
                       cwd=self.root, capture_output=True, check=True, timeout=20)

    def test_changed_external_owner_cannot_write_or_fingerprint_another_project(self):
        def rebind():
            self.second_cli("link", "mapped", self.y, "--replace")
            self.second_cli("link", "current", self.x)

        with self.before_lock(rebind) as expected:
            result = self.cli(*self.checkpoint, "--repo-evidence", "src/依据.txt", "--fingerprint",
                              cwd=self.x / "src", code=2)
        self.assertIn("目录关联已改变", result)
        self.assertIn("mapped", result)
        self.assertIn("current", result)
        self.assertEqual(self.data(), expected)

    def test_project_write_commands_check_owner_before_writing(self):
        commands = ((workspace_intake, ["import", "依据.txt"]), (ws, ["register", "--input", "materials/材料.txt"]),
                    (ws, ["state", "--set", "paused"]), (ws, ["profile", "--clear", "roles"]),
                    (ws, ["publish", "v1", "--file", "work/成果.txt", "--source", "materials/材料.txt",
                          "--check", "独立复核", "--note", "首版"]))
        for module, args in commands:
            with self.subTest(args=args):
                self.cli("unlink", "current")
                self.cli("link", "mapped", self.x, "--replace")

                def rebind():
                    self.cli("link", "mapped", self.y, "--replace")
                    self.cli("link", "current", self.x)

                with self.before_lock(rebind, module) as expected:
                    self.assertIn("目录关联已改变", self.cli(*args, cwd=self.x / "src", code=2))
                self.assertEqual(self.data(), expected)

    def test_same_explicit_id_with_external_evidence_rejects_changed_binding(self):
        with self.before_lock(lambda: self.cli("link", "mapped", self.y, "--replace")) as expected:
            result = self.cli(*self.checkpoint, "--project", "mapped", "--repo-evidence", "src/依据.txt", code=2)
        self.assertIn(str(self.x), result)
        self.assertIn(str(self.y), result)
        self.assertEqual(self.data(), expected)

    def test_same_project_from_external_cwd_rejects_moved_or_removed_binding(self):
        self.cli("use", "mapped")
        for change in (lambda: self.cli("link", "mapped", self.x / "src", "--replace"),
                       lambda: self.cli("unlink", "mapped")):
            with self.before_lock(change) as expected:
                result = self.cli(*self.checkpoint, cwd=self.x / "src", code=2)
                self.assertIn("目录关联已改变", result)
            self.assertEqual(self.data(), expected)

    def test_an_internal_directory_and_explicit_id_ignore_unrelated_default_changes(self):
        for explicit, directory in (((), self.project / "work"), (("--project", "mapped"), self.root)):
            with self.subTest(explicit=explicit):
                self.cli("use", "anchor")
                with self.before_lock(lambda: self.cli("use", "current")):
                    self.cli(*self.checkpoint, *explicit, "--repeat", cwd=directory)
                self.assertIn("核对甲原件", (self.project / "HANDOFF.md").read_text(encoding="utf-8"))
                self.assertNotIn("核对甲原件", (self.root / "projects/current/HANDOFF.md").read_text(encoding="utf-8"))

    def test_default_change_aborts_and_unrelated_binding_is_allowed(self):
        with self.before_lock(lambda: self.cli("use", "current")) as expected:
            self.assertIn("项目选择", self.cli(*self.checkpoint, code=2))
        self.assertEqual(self.data(), expected)
        with self.before_lock(lambda: self.cli("link", "mapped", self.y, "--replace")):
            self.cli(*self.checkpoint)
        self.assertIn("核对甲原件", (self.root / "projects/current/HANDOFF.md").read_text(encoding="utf-8"))

    def test_directory_recreated_under_the_same_explicit_project_id_is_detected(self):
        def swap_project_directory():
            saved = self.base / "原有记录"
            self.project.rename(saved)
            shutil.copytree(saved, self.project)

        with self.before_lock(swap_project_directory) as expected:
            self.assertIn("项目选择", self.cli(*self.checkpoint, "--project", "mapped", code=2))
        self.assertEqual(self.data(), expected)


if __name__ == "__main__":
    unittest.main()
