import contextlib
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import ws
from workspace_bootstrap import init_workspace


class RepoEvidenceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-repo-evidence-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "工作区"
        self.repo = self.base / "原仓库"
        self.source = self.repo / "内容" / "期刊`、`终校 [第二期] '书目'.md"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("不需读入的原文", encoding="utf-8")
        self.ref = self.source.relative_to(self.repo).as_posix()
        init_workspace(ws.ENGINE, self.root)
        self.cli("new", "default", "--title", "另一个项目")
        self.cli("link", "editor", self.repo)
        self.record = self.root / "projects/editor"
        self.handoff = self.record / "HANDOFF.md"

    def cli(self, *args, cwd=None, code=0):
        output = StringIO()
        with contextlib.chdir(cwd or self.root), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = ws.main(["--root", str(self.root), *map(str, args)])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def checkpoint(self, *args, code=0):
        return self.cli("checkpoint", "--project", "editor", "--done", "整理书目", "--checked", "核对终校",
                        "--next", "排版书目", *args, cwd=self.source.parent, code=code)

    def test_file_references_survive_punctuation_multiple_roots_and_a_move(self):
        (self.record / "work/摘要.txt").write_text("已核验", encoding="utf-8")
        untouched = (self.root / "projects/default/HANDOFF.md").read_bytes()
        source_bytes = self.source.read_bytes()
        original_open = Path.open
        def guard(path, *args, **kwargs):
            if path.is_relative_to(self.repo):
                self.fail("opened an external file for reading or writing")
            return original_open(path, *args, **kwargs)

        with patch.object(Path, "open", guard):
            self.checkpoint("--evidence", "work/摘要.txt", "--repo-evidence", self.ref,
                            "--repo-evidence", "./"+self.ref)
            resume = self.cli("resume", cwd=self.source.parent)
        self.assertIn("已定位　" + str(self.source), resume)
        self.assertIn("work/摘要.txt", resume)
        saved = self.handoff.read_bytes()
        fields = [line for line in saved.decode("utf-8").splitlines() if line.startswith("原目录依据　")]
        self.assertEqual(len(fields), 1)
        self.assertEqual(json.loads(fields[0].split("　", 1)[1]), [self.ref])
        self.assertNotIn(str(self.repo).encode("utf-8"), saved)
        self.assertEqual((self.root / "projects/default/HANDOFF.md").read_bytes(), untouched)
        self.assertEqual(self.source.read_bytes(), source_bytes)

        new = self.base / "迁移后"
        self.repo.rename(new)
        offline = self.cli("resume", "editor")
        self.assertIn("待定位　" + self.ref, offline)
        self.assertIn("找不到", offline)
        self.cli("link", "editor", new, "--replace")
        self.assertIn("已定位　" + str(new / self.ref), self.cli("resume", "editor"))
        (new / self.ref).rename(new / "终稿.md")
        self.assertIn("待核对　" + self.ref, self.cli("resume", "editor"))
        self.cli("unlink", "editor")
        unbound = self.cli("resume", "editor")
        self.assertIn("本机尚未关联原目录", unbound)
        self.assertIn("待定位　" + self.ref, unbound)
        self.assertEqual(self.handoff.read_bytes(), saved)

    def test_a_failure_in_any_selected_file_does_not_save_a_partial_handoff(self):
        original = self.handoff.read_bytes()
        other = self.base / "其他项目.txt"
        other.write_text("另一项目", encoding="utf-8")
        alias = self.repo / "linked.txt"
        os.link(other, alias)
        for bad in ("../其他项目.txt", str(other), "missing.py", "内容", "linked.txt"):
            with self.subTest(bad=bad):
                self.checkpoint("--repo-evidence", self.ref, "--repo-evidence", bad, code=2)
                self.assertEqual(self.handoff.read_bytes(), original)
        self.cli("unlink", "editor")
        self.assertIn("尚未关联", self.checkpoint("--repo-evidence", self.ref, code=2))
        self.assertEqual(self.handoff.read_bytes(), original)

    def test_only_current_real_fields_are_resolved(self):
        historical = self.repo / "曾用.txt"
        historical.write_text("旧", encoding="utf-8")
        self.checkpoint("--repo-evidence", historical.name)
        self.checkpoint("--repo-evidence", self.ref)
        historical.unlink()
        with self.handoff.open("a", encoding="utf-8") as out:
            out.write('\n```md\n## 接续记录 · 假标题\n原目录依据　["示例.txt"]\n```\n')
            out.write('\n## 其他材料\n原目录依据　["附录.txt"]\n')
        resumed = self.cli("resume", "editor")
        self.assertIn("已定位　" + str(self.source), resumed)
        for old in ("曾用.txt", "示例.txt", "附录.txt"):
            self.assertNotIn(old, resumed)
        self.checkpoint()
        self.assertNotIn("最新交接的原目录依据", self.cli("resume", "editor"))

    def test_external_deliverable_is_distinct_from_internal_version(self):
        ext = self.repo / "deliverables/v1/说明.txt"
        ext.parent.mkdir(parents=True)
        ext.write_text("原项目发布说明", encoding="utf-8")
        self.checkpoint("--repo-evidence", "deliverables/v1/说明.txt")
        (self.record / "work/摘要.txt").write_text("摘要", encoding="utf-8")
        (self.record / "materials/原文.txt").write_text("原文", encoding="utf-8")
        self.cli("publish", "v1", "--project", "editor", "--file", "work/摘要.txt",
                 "--source", "materials/原文.txt", "--check", "已复核版本", "--note", "独立摘要")
        self.assertIn("交接之后已有新的正式版本", self.cli("resume", "editor"))

    def test_redirected_file_parent_is_not_followed(self):
        redirect = self.repo / "别名"
        if os.name == "nt":
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(redirect), str(self.source.parent)],
                                    capture_output=True)
            if result.returncode:
                self.skipTest("不能在测试目录创建 junction")
            self.addCleanup(redirect.rmdir)
        else:
            redirect.symlink_to(self.source.parent, target_is_directory=True)
            self.addCleanup(redirect.unlink)
        error = self.checkpoint("--repo-evidence", "别名/" + self.source.name, code=2)
        self.assertIn("链接", error)

    def test_manually_broken_field_has_a_diagnostic(self):
        self.checkpoint()
        with self.handoff.open("a", encoding="utf-8") as out:
            out.write('\n原目录依据　["../一个不在此目录内的文件"]\n')
        report = self.cli("resume", "editor")
        self.assertIn("原目录依据字段有误", report)
        self.assertNotIn("已定位　", report)

    def test_unicode_line_separator_in_filename_stays_in_one_checkpoint_field(self):
        unusual = self.repo / "编校\u2028终审.md"
        unusual.write_text("终审", encoding="utf-8")
        self.checkpoint("--repo-evidence", unusual.name)
        line = next(row for row in self.handoff.read_text(encoding="utf-8").splitlines()
                    if row.startswith("原目录依据　"))
        self.assertEqual(json.loads(line.split("　", 1)[1]), [unusual.name])
        self.assertIn("已定位　" + str(unusual), self.cli("resume", "editor"))


if __name__ == "__main__":
    unittest.main()
