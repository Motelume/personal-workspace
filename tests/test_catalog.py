"""Use the catalog entry points only in isolated workspaces."""
import codecs
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ws


class CatalogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-catalog-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "新空间"
        self.cli("init", str(self.root))
        self.personal = self.root / "capabilities.json"
        self.example = self.root / "capabilities.example.json"

    def cli(self, *args, code=0, root=None):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            actual = ws.main(["--root", str(root or self.root), *args])
        self.assertEqual(actual, code, out.getvalue())
        return out.getvalue()

    def installed(self, *args):
        cmd = ([str(self.root / "ws.cmd")] if os.name == "nt" else
               [sys.executable, "-B", str(self.root / "ws.py")])
        result = subprocess.run([*cmd, *args], cwd=self.root, env=dict(os.environ, PYTHONIOENCODING="utf-8"),
                                capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def test_standalone_capabilities_before_projects_and_overrides_afterward(self):
        starter = self.example.read_bytes()
        self.assertIn("默认　空", self.installed("catalog", "defaults", "roles"))
        self.assertFalse(self.personal.exists())
        guide = self.root / "指南.md"
        guide.write_text("临时核对步骤", encoding="utf-8")
        self.installed("catalog", "set", "skills", "查票", "--description", "复核票数", "--path", "指南.md")
        self.installed("catalog", "set", "skills", "核稿", "--description", "调用宿主", "--host-skill", "writing:review")
        self.installed("catalog", "set", "roles", "复核员", "--description", "独立复算")
        self.installed("catalog", "set", "settings", "短交接", "--description", "写一条可执行命令")
        self.installed("catalog", "defaults", "settings", "短交接")
        data = json.loads(self.personal.read_bytes())
        self.assertEqual(self.example.read_bytes(), starter)
        self.assertEqual(data["skills"]["analysis-review"], json.loads(starter)["skills"]["analysis-review"])
        self.assertEqual(data["skills"]["核稿"]["host_skill"], "writing:review")
        self.installed("new", "first")
        self.installed("new", "second")
        self.installed("profile", "second", "--setting", "preserve-approved", "--skill", "查票", "--role", "复核员")
        records = {name: (self.root / "projects" / name / "project.json").read_bytes() for name in ("first", "second")}
        self.installed("catalog", "set", "settings", "短交接", "--description", "写下下次复核入口")
        self.assertIn("写下下次复核入口", self.installed("resume", "first"))
        second = self.installed("profile", "second")
        for value in ("preserve-approved", "指南.md", "复核员"):
            self.assertIn(value, second)
        self.assertNotIn("写下下次复核入口", second)
        self.installed("catalog", "defaults", "settings", "--clear")
        self.assertNotIn("短交接", self.installed("profile", "first"))
        self.assertEqual(records, {name: (self.root / "projects" / name / "project.json").read_bytes() for name in records})
        self.assertEqual(guide.read_text(encoding="utf-8"), "临时核对步骤")

    def test_remove_explains_every_explicit_use_and_never_changes_projects(self):
        self.cli("catalog", "set", "settings", "extra", "--description", "多写一条核对")
        self.cli("catalog", "defaults", "settings", "preserve-approved", "extra")
        for name in ("a", "b", "inherits"):
            self.cli("new", name)
            if name != "inherits":
                self.cli("profile", name, "--setting", "extra")
        saved = self.personal.read_bytes()
        projects = {p: p.read_bytes() for p in (self.root / "projects").glob("*/project.json")}
        report = self.cli("catalog", "remove", "settings", "extra", code=2)
        for cmd in ("catalog defaults settings preserve-approved", "profile a --remove settings extra",
                    "profile b --remove settings extra"):
            self.assertIn(cmd, report)
        self.assertNotIn("profile inherits --remove", report)
        self.assertEqual(saved, self.personal.read_bytes())
        self.assertEqual(projects, {p: p.read_bytes() for p in projects})
        self.cli("catalog", "defaults", "settings", "preserve-approved")
        for name in ("a", "b"):
            self.cli("profile", name, "--remove", "settings", "extra")
        self.cli("catalog", "remove", "settings", "extra")
        self.assertNotIn("extra", json.loads(self.personal.read_bytes())["settings"])
        before = self.personal.read_bytes()
        self.cli("catalog", "remove", "settings", "extra")
        self.assertEqual(before, self.personal.read_bytes())

    def test_two_projects_resolve_shared_role_and_preference_files_after_an_edit_and_migration(self):
        guides = self.root / "个人 说明"
        guides.mkdir()
        role = guides / "编辑 [复核].md"
        preference = guides / "投稿偏好.md"
        role.write_text("抽查五段", encoding="utf-8")
        preference.write_text("双栏排版", encoding="utf-8")
        for group, key, guide in (("roles", "编辑", role), ("settings", "投稿", preference)):
            self.cli("catalog", "set", group, key, "--description", "先读完整说明",
                     "--path", str(guide.relative_to(self.root)))
        self.cli("catalog", "set", "roles", "复读", "--description", "旧格式仍然有效")
        self.cli("catalog", "defaults", "roles", "复读", "编辑")
        self.cli("catalog", "defaults", "settings", "投稿")
        for name in ("甲", "乙"):
            self.cli("new", name)
        self.cli("profile", "乙", "--role", "编辑", "--role", "复读", "--setting", "投稿")
        personal_bytes = self.personal.read_bytes()
        selected_paths = [self.root / "projects" / name / "project.json" for name in ("甲", "乙")]
        selections = {path: path.read_bytes() for path in selected_paths}
        role.write_text("改为抽查九段\n" * 32, encoding="utf-8")
        preference.write_text("改为单栏排版\n" * 32, encoding="utf-8")
        for name in ("甲", "乙"):
            for command in ("profile", "resume"):
                output = self.installed(command, name)
                files = [Path(line.split("工作区文件 ", 1)[1]) for line in output.splitlines() if "工作区文件 " in line]
                self.assertEqual(files, [role, preference])
                self.assertIn("抽查九段", files[0].read_text(encoding="utf-8"))
                self.assertIn("单栏排版", files[1].read_text(encoding="utf-8"))
                self.assertNotIn("抽查九段", output)
                self.assertNotIn("单栏排版", output)
                self.assertIn("旧格式仍然有效", output)
        self.assertEqual(personal_bytes, self.personal.read_bytes())
        self.assertEqual(selections, {path: path.read_bytes() for path in selected_paths})

        fresh = self.root.with_name("迁移 后")
        self.cli("init", str(fresh))
        shutil.copy2(self.personal, fresh / "capabilities.json")
        for name in ("甲", "乙"):
            shutil.copytree(self.root / "projects" / name, fresh / "projects" / name)
        for args, code in ((("profile", "甲"), 0), (("resume", "乙"), 0), (("doctor", "乙"), 2)):
            output = self.cli(*args, root=fresh, code=code)
            for missing in ("roles.编辑", "settings.投稿", str(fresh)):
                self.assertIn(missing, output)
            if code == 0:
                self.assertIn("旧格式仍然有效", output)
        restored = fresh / guides.name
        restored.mkdir()
        shutil.copy2(role, restored / role.name)
        one_restored = self.cli("profile", "甲", root=fresh)
        self.assertIn("工作区文件 " + str(restored / role.name), one_restored)
        self.assertIn("settings.投稿", one_restored)
        shutil.copy2(preference, restored / preference.name)
        self.cli("doctor", "甲", root=fresh)
        self.cli("doctor", "乙", root=fresh)
        output = self.cli("profile", "乙", root=fresh)
        self.assertIn("工作区文件 " + str(restored / preference.name), output)
        self.assertNotIn(str(self.root), output)

    def test_file_backed_role_and_setting_reject_invalid_changes_without_touching_the_catalog(self):
        self.cli("catalog", "set", "roles", "原项", "--description", "保留此说明")
        original = self.personal.read_bytes()
        for group in ("roles", "settings"):
            for flag, value in (("--host-skill", "client:writer"), ("--path", "不存在.md"),
                                ("--path", "../outside.md"), ("--path", "workflows")):
                with self.subTest(group=group, flag=flag, value=value):
                    self.cli("catalog", "set", group, "原项", "--description", "改用文件",
                             flag, value, code=2)
                    self.assertEqual(original, self.personal.read_bytes())
        catalog = json.loads(original)
        catalog["settings"]["手写宿主项"] = {"description": "只适用于技能", "host_skill": "writer"}
        self.personal.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        self.assertIn("settings.手写宿主项", self.cli("doctor", code=2))
        self.assertIn("保留此说明", self.cli("profile", "--list"))

    def test_idempotent_invalid_and_malformed_operations_preserve_exact_bytes(self):
        self.cli("catalog", "set", "roles", "review", "--description", "读材料")
        self.cli("catalog", "defaults", "roles", "review")
        pretty = json.dumps(json.loads(self.personal.read_bytes()), ensure_ascii=False, indent=4)
        original = codecs.BOM_UTF8 + pretty.replace("\n", "\r\n").encode("utf-8")
        self.personal.write_bytes(original)
        for args in (("set", "skills", "../bad", "--description", "说明", "--path", "workflows/brief.md"),
                     ("set", "skills", "bad", "--description", "说明", "--path", "../outside"),
                     ("set", "skills", "empty", "--description", "说明"),
                     ("set", "roles", "bad", "--description", "说明", "--host-skill", "writer"),
                     ("set", "skills", "bad", "--description", "说明", "--host-skill", "a:b:c"),
                     ("defaults", "roles", "unknown"),
                     ("defaults", "roles", "review", "--clear")):
            self.cli("catalog", *args, code=2)
        self.cli("catalog", "set", "roles", "review", "--description", "读材料")
        self.cli("catalog", "defaults", "roles", "review")
        self.assertEqual(original, self.personal.read_bytes())
        for malformed in (b"{", b'{"schema":1,"roles":[]}', b'{"schema":1,"roles":{},"roles":{}}'):
            self.personal.write_bytes(malformed)
            self.cli("catalog", "set", "roles", "new", "--description", "说明", code=2)
            self.assertEqual(malformed, self.personal.read_bytes())

    def test_concurrent_personal_creation_and_edit_win_over_pending_cli_write(self):
        manual = b'{"schema":1,"settings":{"manual":"kept"}}'
        with patch("workspace_bootstrap.os.fsync", side_effect=lambda _: self.personal.write_bytes(manual)):
            self.cli("catalog", "set", "roles", "new", "--description", "说明", code=2)
        self.assertEqual(manual, self.personal.read_bytes())
        revised = b'{"schema":1,"settings":{"manual":"changed"}}'
        with patch("workspace_common.os.fsync", side_effect=lambda _: self.personal.write_bytes(revised)):
            self.cli("catalog", "set", "roles", "new", "--description", "说明", code=2)
        self.assertEqual(revised, self.personal.read_bytes())
        self.cli("catalog", "set", "roles", "new", "--description", "说明")
        self.assertEqual(json.loads(self.personal.read_bytes())["settings"], {"manual": "changed"})
