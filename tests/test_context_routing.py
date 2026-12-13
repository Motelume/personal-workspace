import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ws
from workspace_bootstrap import init_workspace, new_project


class ContextRoutingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-context-")
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        self.a = self.folder / "第一 中文 空间"
        self.b = self.folder / "第二's 中文 空间"
        for root in (self.a, self.b):
            init_workspace(ws.ENGINE, root)
            for name in ("当前课题", "默认课题"):
                new_project(root, name, "共享 显示题名", "交付来源可追溯的简报")
            (root / "workspace.json").write_text(json.dumps({"schema":1, "active":"默认课题"}), encoding="utf-8")
        self.current = self.b / "projects/当前课题"
        self.deep = self.current / "materials/两份 材料/第一周"
        self.deep.mkdir(parents=True)

    def checkpoint(self, directory, marker, *options):
        result = StringIO()
        with patch.object(ws, "ENGINE", self.a), contextlib.chdir(directory), \
             contextlib.redirect_stdout(result), contextlib.redirect_stderr(result):
            code = ws.main([*options, "checkpoint", "--done", marker, "--checked", "核对资料", "--next", "整理归档"])
        return code, result.getvalue()

    def test_other_launcher_uses_current_project_before_both_active_pointers(self):
        code, log = self.checkpoint(self.deep, "当前材料目录的记录")
        self.assertEqual(code, 0, log)
        self.assertIn(str(self.current), log)
        for root in (self.a, self.b):
            for project in (root / "projects").iterdir():
                if not project.is_dir():
                    continue
                saved = (project / "HANDOFF.md").read_text(encoding="utf-8")
                self.assertEqual("当前材料目录的记录" in saved, project == self.current)
            self.assertEqual(json.loads((root / "workspace.json").read_bytes())["active"], "默认课题")

    def test_explicit_external_and_safe_relative_roots(self):
        for name, root_arg, project in (("跨空间", self.a, self.a / "projects/默认课题"),
                                        ("当前空间", os.path.relpath(self.b, self.deep), self.current)):
            code, log = self.checkpoint(self.deep, name, "--root", str(root_arg))
            self.assertEqual(code, 0, log)
            self.assertIn(str(project), log)
            self.assertIn(name, (project / "HANDOFF.md").read_text(encoding="utf-8"))

    def test_nearest_workspace_can_be_nested_but_materials_are_read_only(self):
        inner = self.b / "研究空间/独立空间"
        shutil.copytree(self.a, inner)
        retained = self.current / "materials/参考空间"
        shutil.copytree(self.a, retained)
        for base, expected in ((inner, inner / "projects/当前课题"), (retained, self.current)):
            code, log = self.checkpoint(base / "projects/当前课题/work", "只写所在研究项目")
            self.assertEqual(code, 0, log)
            self.assertIn(str(expected / "HANDOFF.md"), log)
        self.assertNotIn("只写所在研究项目", (retained / "projects/当前课题/HANDOFF.md").read_text(encoding="utf-8"))

    def test_ordinary_matching_names_outside_a_workspace_do_not_select_it(self):
        ordinary = self.folder / "普通用户目录"
        path = ordinary / "projects/当前课题/work/临时"
        path.mkdir(parents=True)
        (ordinary / "workspace.json").write_text('{"theme":"custom"}', encoding="utf-8")
        code, log = self.checkpoint(path, "使用启动器默认项目")
        self.assertEqual(code, 0, log)
        self.assertIn(str(self.a / "projects/默认课题/HANDOFF.md"), log)
        self.assertFalse((ordinary / "projects/当前课题/HANDOFF.md").exists())

    @unittest.skipUnless(os.name == "nt", "Windows junction traversal")
    def test_explicit_parent_traversal_cannot_mask_a_junction(self):
        alias = self.folder / "链接"
        mklink = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(self.b)], capture_output=True)
        if mklink.returncode:
            self.skipTest("当前 Windows 文件系统无法创建测试 junction")
        self.addCleanup(alias.rmdir)
        code, log = self.checkpoint(self.folder, "越过目录链接", "--root", str(alias / ".." / self.a.name))
        self.assertEqual(code, 2, log)
        self.assertIn("链接", log)
        self.assertNotIn("越过目录链接", (self.a / "projects/默认课题/HANDOFF.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
