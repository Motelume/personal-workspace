import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from workspace_delivery import check_version, publish
from workspace_sources import register_sources, registered_sources
from workspace_common import atomic_text


class SourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-register-")
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name).resolve() / "项目"
        self.project.mkdir()
        self.path = self.project / "project.json"
        self.config = {"schema": 1, "title": "协调简报", "workflow": "brief", "kind":"brief", "inputs": [], "methods": [],
                       "personal": {"labels": ["保留这个字段"], "weight": 3}}
        self.write_config()
        self.a = "materials/第一天/安排.md"
        self.b = "materials/第二天/安排.md"
        self.method = "核验口径.md"
        for name in (self.a, self.b, self.method, "work/简报.md"):
            file = self.project / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(("合成资料 " + name + "\r\n").encode())
        (self.project / "deliverables").mkdir()

    def write_config(self):
        data = json.dumps(self.config, ensure_ascii=False, indent=4).replace("\n", "\r\n")
        self.path.write_bytes(data.encode("utf-8-sig"))

    def test_add_and_repeat_preserves_originals_and_unknown_fields(self):
        stat = {f: ((self.project / f).read_bytes(), (self.project / f).stat().st_mtime_ns)
                for f in (self.a, self.method)}
        added = register_sources(self.project, [self.a, ".\\" + self.a.replace("/", "\\")], [self.method])
        self.assertEqual(added["added"], {"inputs": [self.a], "methods": [self.method]})
        self.assertEqual(added["unchanged"], {"inputs": [], "methods": []})
        config = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(config["personal"], self.config["personal"])
        before, mtime = self.path.read_bytes(), self.path.stat().st_mtime_ns
        again = register_sources(self.project, [self.a], [self.method])
        self.assertEqual(again["unchanged"], {"inputs": [self.a], "methods": [self.method]})
        self.assertEqual((self.path.read_bytes(), self.path.stat().st_mtime_ns), (before, mtime))
        for name in stat:
            self.assertEqual(stat[name], ((self.project / name).read_bytes(), (self.project / name).stat().st_mtime_ns))

    def test_identical_basenames_remain_distinct_and_ordered(self):
        register_sources(self.project, [self.a], [self.method])
        result = register_sources(self.project, [self.b], [])
        self.assertEqual(result["same_names"], [{"name":"安排.md", "paths":[self.a, self.b]}])
        self.assertEqual(registered_sources(self.project), [self.a, self.b, self.method])
        original = self.path.read_bytes()
        register_sources(self.project, [self.b], [])
        self.assertEqual(self.path.read_bytes(), original)

    def test_manual_editor_saves_between_read_and_registration(self):
        original = self.path.read_bytes()
        edited = {**self.config, "personal": {"labels": ["编辑器新保存的内容"]}}
        edited_bytes = json.dumps(edited, ensure_ascii=False).encode("utf-8-sig")
        def save_in_editor_then_commit(path, text, *, expected_bytes):
            self.assertEqual(expected_bytes, original)
            subprocess.run([sys.executable, "-c",
                            "from pathlib import Path; import sys; Path(sys.argv[1]).write_bytes(sys.stdin.buffer.read())",
                            str(path)], input=edited_bytes, check=True, timeout=10)
            return atomic_text(path, text, expected_bytes=expected_bytes)
        with patch("workspace_sources.atomic_text", side_effect=save_in_editor_then_commit):
            with self.assertRaisesRegex(ValueError, "在保存期间已被编辑"):
                register_sources(self.project, [self.a], [])
        self.assertEqual(self.path.read_bytes(), edited_bytes)
        register_sources(self.project, [self.a], [])
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual((saved["inputs"], saved["personal"]), ([self.a], edited["personal"]))

    def test_registered_can_retain_preexisting_project_relative_inputs(self):
        self.config["inputs"] = [self.method]
        self.write_config()
        original = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "交付清单会将它标为方法"):
            registered_sources(self.project)
        self.assertEqual(register_sources(self.project, [self.method], [])["unchanged"]["inputs"], [self.method])
        self.assertEqual(self.path.read_bytes(), original)

    def test_method_in_materials_reports_receipt_role_without_writing(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "将它标为原始材料.*--input"):
            register_sources(self.project, [], [self.a])
        self.assertEqual(self.path.read_bytes(), before)
        self.config["methods"] = [self.a]
        self.write_config()
        with self.assertRaisesRegex(ValueError, "将它标为原始材料"):
            registered_sources(self.project)

    def test_bad_batch_commits_nothing(self):
        before = self.path.read_bytes()
        for invalid in ("../outside", "materials/missing.txt", "materials/第一天", "deliverables/报告.md",
                        ".git/HEAD", "project.json", str(self.project / self.method)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                register_sources(self.project, [self.a], [invalid])
            self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaisesRegex(ValueError, "materials/"):
            register_sources(self.project, [self.method], [])
        with self.assertRaisesRegex(ValueError, "至少"):
            register_sources(self.project, [], [])

    def test_role_conflict_identifies_the_path(self):
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "已作为材料登记"):
            register_sources(self.project, [self.a], [self.a])
        self.assertEqual(self.path.read_bytes(), before)
        self.config["inputs"], self.config["methods"] = [self.a], [self.a]
        self.write_config()
        with self.assertRaisesRegex(ValueError, "同时登记为材料和方法"):
            registered_sources(self.project)

    def test_missing_registered_file_has_remedy(self):
        with self.assertRaisesRegex(ValueError, "尚未登记依据"):
            registered_sources(self.project)
        register_sources(self.project, [self.a], [self.method])
        (self.project / self.method).unlink()
        with self.assertRaisesRegex(ValueError, "核验口径.md.*核对"):
            registered_sources(self.project)

    def test_hardlinked_material_cannot_enter_registry(self):
        alias = "materials/alias.md"
        try:
            os.link(self.project / self.a, self.project / alias)
        except OSError:
            self.skipTest("hard links unavailable on this test filesystem")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "链接"):
            register_sources(self.project, [alias], [])
        self.assertEqual(self.path.read_bytes(), before)

    def test_publish_registered_captures_the_method_and_each_original(self):
        register_sources(self.project, [self.a, self.b], [self.method])
        result = publish(self.project, "v1", ["work/简报.md"], registered_sources(self.project),
                         "逐项核对时间与地点", "变更简报")
        manifest = json.loads((result / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual([r["path"] for r in manifest["sources"]], [self.a, self.b, self.method])
        self.assertTrue(check_version(self.project, "v1")[1])
        (self.project / self.method).write_bytes(b"changed revision")
        self.assertFalse(check_version(self.project, "v1")[1])


if __name__ == "__main__":
    unittest.main()
