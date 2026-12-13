"""Exercise project capability selection and handoff through a fresh CLI process."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ProjectProfileTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-profile-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "独立 workspace"
        self.cli("init", self.root, engine=ROOT, cwd=self.base)
        self.catalog_path = self.root / "capabilities.json"
        self.example_catalog = self.root / "capabilities.example.json"

    def cli(self, *args, engine=None, cwd=None, success=True):
        engine = engine or self.root
        command = ([str(engine / "ws.cmd")] if os.name == "nt" else
                   [sys.executable, "-X", "utf8", "-B", str(engine / "ws.py")])
        result = subprocess.run(
            [*command, *map(str, args)], cwd=cwd or self.root,
            env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", timeout=30,
        )
        if success:
            self.assertEqual(result.returncode, 0, result.stdout)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        return result.stdout

    def test_catalog_on_fresh_install_then_resume_project_from_work_directory(self):
        listed = self.cli("profile", "--list")
        for identifier in ("assignment-paper-quality", "evidence-reviewer", "preserve-approved"):
            self.assertIn(identifier, listed)
        self.cli("new", "paper", "--workflow", "analysis")
        self.cli("profile", "paper", "--skill", "assignment-paper-quality", "--role",
                 "evidence-reviewer", "--setting", "preserve-approved")
        self.cli("new", "minutes", "--workflow", "brief")
        paper = self.root / "projects/paper"
        selected = self.cli("profile", cwd=paper / "work")
        resumed = self.cli("resume", cwd=paper / "work")
        other = self.cli("resume")
        for identifier in ("assignment-paper-quality", "evidence-reviewer", "preserve-approved"):
            self.assertIn(identifier, selected)
            self.assertIn(identifier, resumed)
            self.assertNotIn(identifier, other)
        self.cli("doctor", "paper")

    def test_override_clear_and_inherit_track_later_default_edits(self):
        catalog = json.loads(self.example_catalog.read_bytes())
        catalog["settings"]["compact"] = "先写三行交接，再附依据。"
        catalog["settings"]["expanded"] = "按文件列明交付依据。"
        catalog["defaults"] = {"settings": ["compact"]}
        self.catalog_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        self.cli("new", "paper")
        self.assertIn(catalog["settings"]["compact"], self.cli("resume"))
        self.cli("profile", "paper", "--role", "evidence-reviewer", "--setting", "preserve-approved")
        self.assertNotIn(catalog["settings"]["compact"], self.cli("resume"))
        self.cli("profile", "paper", "--clear", "settings")
        catalog["defaults"]["settings"] = ["expanded"]
        self.catalog_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        self.assertNotIn(catalog["settings"]["expanded"], self.cli("resume"))
        self.cli("profile", "paper", "--inherit", "settings")
        resumed = self.cli("resume")
        self.assertIn(catalog["settings"]["expanded"], resumed)
        self.assertIn("evidence-reviewer", resumed)
        self.assertNotIn("preserve-approved", resumed)

    def test_invalid_selection_preserves_project_and_doctor_finds_missing_instructions(self):
        name = "recheck-figures"
        catalog = json.loads(self.example_catalog.read_bytes())
        path = "workflows/recheck-figures.md"
        (self.root / path).write_text("ONLY-FETCH-WHEN-NEEDED", encoding="utf-8")
        catalog["skills"][name] = {"description": "核对图中标注与数据。", "path": path}
        self.catalog_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        self.cli("new", "plots")
        config = self.root / "projects/plots/project.json"
        project_data = json.loads(config.read_bytes())
        project_data["user_note"] = {"figure": "保留已批准的图 1"}
        config.write_text(json.dumps(project_data, ensure_ascii=False), encoding="utf-8")
        self.cli("profile", "--skill", name, "--skill", "assignment-paper-quality")
        resumed = self.cli("resume")
        for expected in (name, "assignment-paper-quality", path, "核对图中标注与数据。"):
            self.assertIn(expected, resumed.replace("\\", "/"))
        self.assertNotIn("ONLY-FETCH-WHEN-NEEDED", resumed)
        self.assertEqual(json.loads(config.read_bytes())["user_note"], project_data["user_note"])
        original = config.read_bytes()
        self.cli("profile", "--skill", "assignment-paper-quality", "--role", "unknown-role", success=False)
        self.assertEqual(config.read_bytes(), original)
        self.cli("new", "other", "--goal", "找回另一项目的阅读笔记")
        (self.root / path).unlink()
        report = self.cli("doctor", "plots", success=False)
        self.assertIn("recheck-figures", report)
        self.assertIn("找回另一项目的阅读笔记", self.cli("resume", "other"))
        self.assertEqual(config.read_bytes(), original)

    def test_unchanged_legacy_project_resumes_when_catalog_is_absent(self):
        self.cli("new", "legacy", "--goal", "保留既有交接")
        self.catalog_path.unlink(missing_ok=True)
        self.example_catalog.unlink()
        config = self.root / "projects/legacy/project.json"
        original = config.read_bytes()
        self.assertIn("保留既有交接", self.cli("resume"))
        self.assertFalse(self.catalog_path.exists())
        self.assertEqual(config.read_bytes(), original)

    def test_move_of_one_instruction_keeps_valid_choices_visible_and_editable(self):
        catalog = json.loads(self.example_catalog.read_bytes())
        catalog["skills"]["weekly"] = {"description": "整理复盘", "path": "workflows/weekly.md"}
        catalog["settings"]["short"] = "用短段落。"
        self.catalog_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        skill = self.root / "workflows/weekly.md"
        skill.write_text("自写技能", encoding="utf-8")
        self.cli("new", "weekly")
        self.cli("profile", "--skill", "weekly", "--skill", "analysis-review", "--role", "evidence-reviewer",
                 "--setting", "short")
        skill.rename(self.base / "已移位.md")
        self.cli("new", "elsewhere")
        self.cli("profile", "elsewhere", "--setting", "concise-handoff")
        for args in (("resume", "weekly"), ("profile", "weekly"), ("profile", "--list")):
            report = self.cli(*args)
            for expected in ("analysis-review", "evidence-reviewer", "用短段落。", "workflows/weekly.md"):
                self.assertIn(expected, report)
        elsewhere = self.cli("resume", "elsewhere")
        self.assertIn("concise-handoff", elsewhere)
        self.assertNotIn("workflows/weekly.md", elsewhere)
        self.cli("doctor", "elsewhere")
        config = self.root / "projects/weekly/project.json"
        old = config.read_bytes()
        self.cli("profile", "weekly", "--setting", "preserve-approved", "--skill", "weekly", success=False)
        self.assertEqual(config.read_bytes(), old)
        changed = self.cli("profile", "weekly", "--setting", "preserve-approved")
        self.assertIn("workflows/weekly.md", changed)
        self.assertEqual(json.loads(config.read_bytes())["profile"]["skills"], ["weekly", "analysis-review"])
        self.cli("profile", "weekly", "--skill", "analysis-review")
        self.cli("doctor", "weekly")
        del catalog["roles"]["evidence-reviewer"]
        self.catalog_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        report = self.cli("profile", "weekly", "--setting", "short")
        self.assertIn("用短段落。", report)
        self.assertIn("未登记的 evidence-reviewer", report)
        self.assertEqual(json.loads(config.read_bytes())["profile"]["roles"], ["evidence-reviewer"])
        self.cli("profile", "weekly", "--clear", "roles")
        self.cli("doctor", "weekly")

    def test_doctor_lists_independent_defects_and_defaults_resolve_per_member(self):
        catalog = json.loads(self.example_catalog.read_bytes())
        catalog["skills"]["misplaced"] = {"description": "越界路径", "path": "../outside.md"}
        catalog["roles"]["empty-role"] = ""
        catalog["settings"]["empty-setting"] = 13
        catalog["defaults"]["settings"] = ["typo", "concise-handoff"]
        self.catalog_path.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")
        self.cli("new", "first")
        for command in (("profile", "--list"), ("doctor",)):
            output = self.cli(*command, success=command[0] != "doctor")
            for item in ("misplaced", "empty-role", "empty-setting", "typo"):
                self.assertIn(item, output)
        report = self.cli("resume")
        self.assertIn("concise-handoff", report)
        self.assertIn("typo", report)
        self.assertNotIn("misplaced", report)
        self.cli("profile", "--setting", "preserve-approved")
        self.cli("doctor", "first")
        config = self.root / "projects/first/project.json"
        before = config.read_bytes()
        self.cli("profile", "--inherit", "settings", success=False)
        self.assertEqual(config.read_bytes(), before)

    def test_unreadable_json_or_invalid_top_level_preserves_existing_profile(self):
        self.cli("new", "first", "--goal", "保留本周任务")
        self.cli("profile", "--setting", "preserve-approved")
        config = self.root / "projects/first/project.json"
        before = config.read_bytes()
        for broken in ("{", '{"schema": 1, "roles": []}', '{"schema": 1, "defaults": 2}'):
            self.catalog_path.write_text(broken, encoding="utf-8")
            self.assertIn("capabilities.json", self.cli("profile", "--list", success=False))
            self.assertIn("保留本周任务", self.cli("resume"))
            self.cli("profile", "--clear", "skills", success=False)
            self.assertEqual(config.read_bytes(), before)

    def test_single_item_edits_inherit_until_a_choice_actually_changes(self):
        catalog = json.loads(self.example_catalog.read_bytes())
        catalog["defaults"] = {"settings": ["preserve-approved"], "roles": ["evidence-reviewer"]}
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        self.cli("new", "reading")
        config = self.root / "projects/reading/project.json"
        before = config.read_bytes()
        self.cli("profile", "--add", "settings", "preserve-approved", "--remove", "settings", "concise-handoff")
        self.assertEqual(config.read_bytes(), before)
        catalog["settings"]["dated"] = "注明资料日期。"
        catalog["defaults"]["settings"].append("dated")
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        result = self.cli("profile", "reading", "--add", "settings", "concise-handoff",
                          "--add", "settings", "concise-handoff", "--remove", "roles", "evidence-reviewer")
        self.assertIn("--inherit settings", result)
        self.assertIn("--inherit roles", result)
        profile = json.loads(config.read_bytes())["profile"]
        self.assertEqual(profile, {"settings": ["preserve-approved", "dated", "concise-handoff"], "roles": []})
        catalog["defaults"]["settings"] = ["dated"]
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        current = config.read_bytes()
        self.cli("profile", "--remove", "roles", "evidence-reviewer")
        self.assertEqual(config.read_bytes(), current)
        self.assertIn("preserve-approved", self.cli("resume"))
        restored = self.cli("profile", "--inherit", "settings", "--inherit", "roles")
        self.assertIn("evidence-reviewer", restored)
        self.assertNotIn("preserve-approved", restored)

    def test_remove_stale_member_and_add_peer_without_losing_other_broken_references(self):
        self.cli("new", "review")
        catalog = json.loads(self.example_catalog.read_bytes())
        catalog["skills"]["moved"] = {"description": "复盘", "path": "workflows/missing-file.md"}
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        config = self.root / "projects/review/project.json"
        record = json.loads(config.read_bytes())
        record["profile"] = {"skills": ["retired", "moved", "analysis-review"], "roles": ["missing-role"]}
        config.write_text(json.dumps(record, indent=4), encoding="utf-8")
        before = config.read_bytes()
        for bad in ("new-unknown", "moved-again"):
            if bad == "moved-again":
                catalog["skills"][bad] = catalog["skills"]["moved"]
                self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
            self.cli("profile", "--remove", "skills", "retired", "--add", "skills", bad, success=False)
            self.assertEqual(config.read_bytes(), before)
        result = self.cli("profile", "--remove", "skills", "retired",
                          "--add", "skills", "assignment-paper-quality")
        self.assertIn("workflows/missing-file.md", result)
        self.assertEqual(json.loads(config.read_bytes())["profile"], {
            "skills": ["moved", "analysis-review", "assignment-paper-quality"], "roles": ["missing-role"]})
        self.cli("profile", "--remove", "skills", "moved", "--remove", "roles", "missing-role")
        self.cli("doctor", "review")

    def test_conflicting_changes_are_atomic_and_separate_categories_can_be_combined(self):
        self.cli("new", "notes")
        config = self.root / "projects/notes/project.json"
        before = config.read_bytes()
        for args in (("--clear", "settings"), ("--inherit", "settings"),
                     ("--setting", "preserve-approved"), ("--remove", "settings", "concise-handoff")):
            with self.subTest(args=args):
                self.assertIn("settings", self.cli("profile", "--add", "settings", "concise-handoff",
                                                   *args, success=False))
                self.assertEqual(config.read_bytes(), before)
        self.assertIn("settings", self.cli("profile", "--add", "setting", "concise-handoff", success=False))
        self.assertEqual(config.read_bytes(), before)
        self.cli("profile", "--role", "evidence-reviewer", "--add", "settings", "concise-handoff")
        self.assertIn("evidence-reviewer", self.cli("resume"))
        self.assertIn("concise-handoff", self.cli("resume"))
