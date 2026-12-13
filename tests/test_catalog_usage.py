"""Impact queries for a role, skill or setting in independently installed workspaces."""
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

import ws
from workspace_common import workspace_lock


class CatalogUsageTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="ws-catalog-usage-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "项目库"
        self.setup_command("init", str(self.root))
        self.personal = self.root / "capabilities.json"

    def setup_command(self, *args):
        out = StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = ws.main(["--root", str(self.root), *args])
        self.assertEqual(code, 0, out.getvalue())

    def usage(self, group, key, *options, code=0, cwd=None):
        launcher = ([str(self.root / "ws.cmd")] if os.name == "nt" else
                    [sys.executable, "-B", "-X", "utf8", str(self.root / "ws.py")])
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        proc = subprocess.run([*launcher, "catalog", "usage", group, key, *options], cwd=cwd or self.root,
                              env=env, encoding="utf-8", capture_output=True, timeout=30)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, code, output)
        return output

    def snapshot(self):
        return {p.relative_to(self.base): (p.stat().st_mtime_ns, sha256(p.read_bytes()).hexdigest())
                for p in self.base.rglob("*") if p.is_file()}

    def projects(self, *names):
        for slug in names:
            self.setup_command("new", slug, "--title", "同一个显示名")

    def test_default_explicit_disabled_and_other_projects_without_writing_on_cold_launch(self):
        guide = self.root / "终校办法.md"
        guide.write_text("人工对照编号。", encoding="utf-8")
        self.setup_command("catalog", "set", "roles", "终校", "--description", "按编号核对", "--path", guide.name)
        self.setup_command("catalog", "defaults", "roles", "终校")
        self.projects("uses-default", "selected", "off", "another")
        self.setup_command("profile", "selected", "--role", "终校")
        self.setup_command("profile", "off", "--clear", "roles")
        self.setup_command("profile", "another", "--role", "evidence-reviewer")
        origin = self.base / "原稿"
        origin.mkdir()
        (origin / "复核材料.txt").write_bytes(b"review")
        self.setup_command("link", "selected", str(origin))
        # The gate is already occupied; querying must not require a writer lock.
        before = self.snapshot()
        with workspace_lock(self.root):
            roles = self.usage("roles", "终校", cwd=origin)
        self.assertEqual(before, self.snapshot())
        for text in (str(guide), "工作区默认　已选用", "已配置引用此项的项目（2）",
                     "uses-default　继承工作区默认", "selected　项目明确选用", "未选用此项的项目（2）",
                     "off　项目已明确关闭此类", "another　项目选用其他项"):
            self.assertIn(text, roles)
        self.assertNotIn("同一个显示名", roles)
        self.assertFalse((self.root / "__pycache__").exists())

    def test_client_skill_and_example_setting_are_readable_without_creating_a_personal_catalog(self):
        self.projects("刊物", "索引")
        self.setup_command("profile", "刊物", "--skill", "assignment-paper-quality")
        before = self.snapshot()
        skills = self.usage("skills", "assignment-paper-quality")
        self.assertIn("客户端技能 assignment-paper-quality", skills)
        self.assertIn("刊物　项目明确选用", skills)
        self.assertIn("索引　继承的工作区默认未选用此项", skills)
        settings = self.usage("settings", "preserve-approved")
        self.assertIn("当前没有项目选用此项", settings)
        missing = self.usage("skills", "尚未登记", code=2)
        self.assertIn("未登记 尚未登记", missing)
        self.assertIn("profile --list", missing)
        self.assertFalse(self.personal.exists())
        self.assertEqual(before, self.snapshot())

    def test_default_lists_five_unused_but_keeps_all_affected_and_uncertain_in_a_large_report(self):
        key = "evidence-reviewer"
        self.setup_command("catalog", "defaults", "roles", key)
        self.setup_command("catalog", "set", "roles", "编目", "--description", "整理目录")
        chosen = [f"uses-{i}" for i in range(7)]
        broken = [f"check-{i}" for i in range(6)]
        unused = [f"off-{i}" for i in range(5)]
        self.projects(*chosen, *broken, *unused)
        for slug in chosen[::2]:
            self.setup_command("profile", slug, "--role", key)
        for slug in unused:
            self.setup_command("profile", slug, "--clear", "roles")
        for slug in broken:
            (self.root / "projects" / slug / "project.json").write_bytes(b"{")

        at_limit = self.usage("roles", key, code=2)
        self.assertIn("未选用此项的项目（5）", at_limit)
        for slug in unused:
            self.assertIn(f"  {slug}　项目已明确关闭此类", at_limit)
        self.assertNotIn("--all", at_limit)

        self.projects("other")
        self.setup_command("profile", "other", "--role", "编目")
        before = self.snapshot()
        compact = self.usage("roles", key, code=2)
        complete = self.usage("roles", key, "--all", code=2)
        self.assertEqual(before, self.snapshot())
        for report in (compact, complete):
            for i, slug in enumerate(chosen):
                reason = "继承工作区默认" if i % 2 else "项目明确选用"
                self.assertIn(f"  {slug}　{reason}", report)
            for slug in broken:
                self.assertIn(f"  {slug}　项目配置待核对", report)
            self.assertLess(report.index("选择待核对的项目（6）"), report.index("未选用此项的项目（6）"))
        self.assertIn("catalog usage roles evidence-reviewer --all", compact)
        self.assertNotIn("--all", complete)
        for slug in unused + ["other"]:
            self.assertNotIn(f"  {slug}　", compact)
            self.assertIn(f"  {slug}　", complete)
        self.assertIn("other　项目选用其他项　编目", complete)

    def test_malformed_project_and_defaults_keep_known_explicit_and_disabled_projects(self):
        self.setup_command("catalog", "defaults", "roles", "evidence-reviewer")
        self.projects("good", "broken", "off", "inherits")
        self.setup_command("profile", "good", "--role", "evidence-reviewer")
        self.setup_command("profile", "off", "--clear", "roles")
        (self.root / "projects/broken/project.json").write_bytes(b"{")
        config = json.loads(self.personal.read_bytes())
        config["defaults"]["roles"] = "evidence-reviewer"
        self.personal.write_text(json.dumps(config), encoding="utf-8")
        before = self.snapshot()
        report = self.usage("roles", "evidence-reviewer", code=2)
        for text in ("工作区默认　待核对", "good　项目明确选用", "off　项目已明确关闭此类",
                     "broken　项目配置待核对", "inherits　继承工作区默认，默认选择待核对", "ID 列表"):
            self.assertIn(text, report)
        self.assertEqual(before, self.snapshot())

    def test_unreadable_catalog_or_missing_guide_preserves_possible_references(self):
        guide = self.root / "审稿办法.md"
        guide.write_text("核对编号。", encoding="utf-8")
        self.setup_command("catalog", "set", "roles", "审稿", "--description", "审阅", "--path", guide.name)
        self.projects("selected", "inherits")
        self.setup_command("profile", "selected", "--role", "审稿")
        guide.unlink()
        before = self.snapshot()
        unavailable = self.usage("roles", "审稿", code=2)
        self.assertIn("该项指引待修复", unavailable)
        self.assertIn(guide.name, unavailable)
        self.assertIn("selected　项目明确选用", unavailable)
        self.assertEqual(before, self.snapshot())
        self.personal.write_bytes(b"{")
        before = self.snapshot()
        broken = self.usage("roles", "审稿", code=2)
        self.assertIn("无法读取工作区能力库", broken)
        self.assertIn("selected　项目明确选用", broken)
        self.assertIn("inherits　继承工作区默认，默认选择待核对", broken)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
