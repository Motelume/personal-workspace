import contextlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws
from workspace_bootstrap import init_workspace
from workspace_common import atomic_text
from workspace_sources import input_scope, registered_sources, replacement_chain


class InputReplacementTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-input-replacements-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "工作区"
        init_workspace(ws.ENGINE, self.root)
        self.cli("new", "roster", "--workflow", "brief")
        self.project = self.root / "projects/roster"
        self.path = self.project / "project.json"
        self.first = "materials/初稿/名单.txt"
        self.second = "materials/终校/名单.txt"
        self.third = "materials/二次终校/名单.txt"
        self.other = "materials/另组/名单.txt"
        self.method = "work/复核方法.txt"
        for rel in (self.first, self.second, self.third, self.other, self.method):
            file = self.project / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(rel + "\n", encoding="utf-8")
        self.cli("register", "--input", self.first, "--method", self.method)

    def cli(self, *args, code=0):
        out = StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            actual = ws.main(["--root", str(self.root), *args])
        self.assertEqual(actual, code, out.getvalue())
        return out.getvalue()

    def config(self):
        return json.loads(self.path.read_bytes())

    def replace(self, old, new, *, code=0):
        return self.cli("register", "--input", new, "--replaces", old, code=code)

    def test_existing_import_and_new_input_form_a_chain_without_removing_any_files(self):
        source = self.base / "终校名单.txt"
        source.write_bytes((self.project / self.second).read_bytes())
        self.cli("import", str(source), "--as", self.second.removeprefix("materials/"))
        before = {rel: (self.project / rel).read_bytes() for rel in (self.first, self.second, self.third)}
        self.replace(self.first, self.second)
        repeat = self.path.read_bytes()
        self.assertIn("已登记材料替换", self.replace(self.first, self.second))
        self.assertEqual(self.path.read_bytes(), repeat)
        self.replace(self.second, self.third)
        cfg = self.config()
        self.assertEqual(cfg["inputs"], [self.first, self.second, self.third])
        active, direct = input_scope(cfg)
        self.assertEqual(active, [self.third])
        self.assertEqual(direct, {self.first: self.second, self.second: self.third})
        self.assertEqual(replacement_chain(self.first.upper().replace("/", "\\"), direct),
                         [self.first, self.second, self.third])
        self.assertEqual(replacement_chain(self.third, direct), [])
        self.assertEqual(registered_sources(self.project), [self.third, self.method])
        self.assertEqual(before, {rel: (self.project / rel).read_bytes() for rel in before})

    def test_same_names_are_parallel_until_explicitly_replaced(self):
        self.cli("register", "--input", self.other)
        self.assertEqual(registered_sources(self.project), [self.first, self.other, self.method])
        self.replace(self.first, self.second)
        self.assertEqual(registered_sources(self.project), [self.other, self.second, self.method])
        self.replace(self.second, self.third)
        self.cli("register", "--undo-replacement", self.second)
        active, direct = input_scope(self.config())
        self.assertEqual(active, [self.other, self.second, self.third])
        self.assertEqual(direct, {self.first: self.second})
        saved = self.path.read_bytes()
        self.cli("register", "--undo-replacement", self.second)
        self.assertEqual(self.path.read_bytes(), saved)
        self.cli("register", "--undo-replacement", self.first)
        self.assertNotIn("input_replacements", self.config())
        self.assertEqual(registered_sources(self.project), [self.first, self.other, self.second, self.third, self.method])

    def test_invalid_edges_and_mixed_modes_do_not_even_register_a_new_file(self):
        self.replace(self.first, self.second)
        before = self.path.read_bytes()
        attempts = [
            ("--input", self.first, "--replaces", self.second),  # cycle
            ("--input", self.first, "--replaces", self.first),
            ("--input", self.third, "--replaces", self.first),   # conflicting outgoing edge
            ("--input", self.third, "--replaces", self.method),
            ("--input", self.third, "--replaces", "名单.txt"),
            ("--input", self.third, "--input", self.other, "--replaces", self.second),
            ("--method", self.method, "--input", self.third, "--replaces", self.second),
            ("--input", self.third, "--replaces", self.second, "--replaces", self.first),
            ("--input", self.third, "--undo-replacement", self.first),
            ("--input", "materials/不存在.txt", "--replaces", self.second),
            ("--undo-replacement", self.other),  # unregistered
        ]
        for args in attempts:
            with self.subTest(args=args):
                self.cli("register", *args, code=2)
                self.assertEqual(self.path.read_bytes(), before)

    def test_manual_metadata_edit_during_relation_update_is_preserved(self):
        def edit_then_save(path, text, *, expected_bytes):
            changed = json.loads(expected_bytes)
            changed["手工标签"] = "保留刚保存的内容"
            path.write_text(json.dumps(changed, ensure_ascii=False), encoding="utf-8")
            atomic_text(path, text, expected_bytes=expected_bytes)
        with patch("workspace_sources.atomic_text", side_effect=edit_then_save):
            self.assertIn("已被编辑", self.replace(self.first, self.second, code=2))
        self.assertEqual(self.config()["手工标签"], "保留刚保存的内容")
        self.assertEqual(self.config()["inputs"], [self.first])
        self.assertNotIn("input_replacements", self.config())

    def test_invalid_stored_edges_cannot_change_publication_scope_silently(self):
        self.cli("register", "--input", self.second)
        cfg = self.config()
        for bad in ([], {self.first: self.first}, {self.first: self.second, self.second: self.first},
                    {self.first: self.third}, {self.first: "../越界"}, {self.first: self.method}):
            with self.subTest(bad=bad):
                self.path.write_text(json.dumps({**cfg, "input_replacements": bad}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    registered_sources(self.project)


if __name__ == "__main__":
    unittest.main()
