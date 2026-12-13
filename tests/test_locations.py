import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import workspace_locations as locations
from workspace_common import atomic_text, workspace_lock


class LocationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-locations-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "工作区"
        self.project_dir = self.root / "projects"
        for name in ("notes", "tickets"):
            project = self.project_dir / name
            project.mkdir(parents=True)
            (project / "project.json").write_text(
                json.dumps({"schema": 1, "title": name, "workflow": "brief"}), encoding="utf-8")
        self.state_file = self.root / "workspace.json"
        self.state_file.write_text('{"schema":1,"active":"notes","other":[7]}', encoding="utf-8")
        self.repo = self.base / "外部'工单 源码"
        self.deep = self.repo / "src/commands"
        self.deep.mkdir(parents=True)
        self.file = self.deep / "原有资料.md"
        self.file.write_bytes(b"private project contents")

    def bind(self, name="tickets", directory=None, **kwargs):
        with workspace_lock(self.root):
            return locations.bind_location(self.root, name, directory or self.repo, **kwargs)

    def test_prepare_and_bind_keep_active_and_do_not_change_the_target(self):
        original = self.state_file.read_bytes()
        self.assertEqual(locations.prepare_location(self.root, "new-project", self.repo), self.repo)
        self.assertEqual(self.state_file.read_bytes(), original)
        with self.assertRaisesRegex(ValueError, "找不到工作区项目"):
            self.bind("new-project")
        with patch.object(Path, "iterdir", side_effect=AssertionError("scanned a directory")):
            self.assertEqual(self.bind(), self.repo)
            saved = self.state_file.read_bytes()
            self.assertEqual(locations.location_owner(self.root, self.deep), "tickets")
            self.assertIsNone(locations.location_owner(self.root, self.base))
            self.assertEqual(self.bind(), self.repo)
        self.assertEqual(self.state_file.read_bytes(), saved)
        self.assertEqual(json.loads(saved), {"schema": 1, "active": "notes", "other": [7],
                                           "locations": {"tickets": str(self.repo)}})
        self.assertEqual(self.file.read_bytes(), b"private project contents")
        self.assertEqual(sorted(p.name for p in self.repo.iterdir()), ["src"])

    def test_overlapping_paths_and_replacement(self):
        self.bind()
        for directory in (self.repo, self.deep):
            with self.subTest(directory=directory), self.assertRaisesRegex(ValueError, "tickets"):
                self.bind("notes", directory)
        sibling_root = self.base / "other-repositories"
        standalone = sibling_root / "one"
        standalone.mkdir(parents=True)
        self.bind("notes", standalone)
        with self.assertRaisesRegex(ValueError, "notes"):
            self.bind(directory=sibling_root, replace=True)
        with self.assertRaisesRegex(ValueError, "--replace"):
            self.bind(directory=self.deep)
        self.bind(directory=self.deep, replace=True)
        self.assertIsNone(locations.location_owner(self.root, self.repo))
        self.assertEqual(locations.location_owner(self.root, self.deep), "tickets")

    def test_protected_roots_and_invalid_paths_do_not_change_state(self):
        original = self.state_file.read_bytes()
        for bad in (self.root, self.project_dir, self.base, self.base.anchor, self.file, self.base / "不存在"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.bind(directory=bad)
        self.assertEqual(self.state_file.read_bytes(), original)

    def test_offline_location_is_still_listed_and_can_be_cleared(self):
        self.bind()
        relocated = self.base / "迁走的工程"
        self.repo.rename(relocated)
        with patch.object(Path, "lstat", autospec=True, side_effect=Path.lstat) as reads:
            self.assertEqual(locations.read_locations(self.root), {"tickets": self.repo})
            self.assertIsNone(locations.location_owner(self.root, self.base / "unrelated"))
            self.assertFalse(any(call.args[0].is_relative_to(self.repo) for call in reads.call_args_list))
        self.assertIn("找不到", locations.location_issue(self.repo))
        with workspace_lock(self.root):
            self.assertEqual(locations.unbind_location(self.root, "tickets"), self.repo)
            self.assertIsNone(locations.unbind_location(self.root, "tickets"))
        self.assertTrue((relocated / "src/commands/原有资料.md").is_file())
        self.assertNotIn("locations", json.loads(self.state_file.read_bytes()))

    def test_malformed_configuration_is_rejected_before_lookup(self):
        for rows in (None, [], {"notes": "../repo"}, {"notes": str(self.root)},
                     {"../broken": str(self.repo)}, {"notes": str(self.repo), "tickets": str(self.deep)}):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                locations.read_locations(self.root, {"locations": rows})

    def test_concurrent_manual_workspace_edit_is_preserved(self):
        def edit_before_save(path, text, *, expected_bytes):
            updated = json.loads(expected_bytes)
            updated["manual"] = "保留编辑"
            path.write_text(json.dumps(updated), encoding="utf-8")
            atomic_text(path, text, expected_bytes=expected_bytes)

        with patch.object(locations, "atomic_text", side_effect=edit_before_save):
            with self.assertRaisesRegex(ValueError, "已被编辑"):
                self.bind()
        self.assertEqual(json.loads(self.state_file.read_bytes())["manual"], "保留编辑")
        self.assertFalse(locations.read_locations(self.root))

    def test_links_and_redirected_registrations_are_rejected(self):
        self.bind()
        moved = self.base / "其他目录"
        self.repo.rename(moved)
        if os.name == "nt":
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(self.repo), str(moved)],
                                    capture_output=True)
            if result.returncode:
                self.skipTest("测试目录不能创建 junction")
            self.addCleanup(self.repo.rmdir)
        else:
            self.repo.symlink_to(moved, target_is_directory=True)
            self.addCleanup(self.repo.unlink)
        self.assertIn("链接", locations.location_issue(self.repo))
        with self.assertRaisesRegex(ValueError, "链接"):
            locations.location_owner(self.root, self.deep)
        with self.assertRaisesRegex(ValueError, "链接"):
            self.bind(directory=self.repo / ".." / moved.name, replace=True)
        self.assertEqual(locations.read_locations(self.root)["tickets"], self.repo)


if __name__ == "__main__":
    unittest.main()
