"""Register existing project folders through the same CLI used in a new chat."""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest


ENGINE = Path(__file__).resolve().parents[1]


class LinkedProjectTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-link-test-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "workspace"
        self.repo = self.base / "Mary's 现有项目"
        self.deep = self.repo / "src" / "inner"
        self.deep.mkdir(parents=True)
        (self.deep / "run.py").write_bytes(b"print(42)\n")
        self.cli("init", self.root, cwd=self.base, engine=ENGINE)
        self.cli("new", "other")

    def cli(self, *args, cwd=None, engine=None, code=0):
        result = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", str((engine or self.root) / "ws.py"), *map(str, args)],
            cwd=cwd or self.root, capture_output=True, encoding="utf-8", timeout=30,
        )
        report = result.stdout + result.stderr
        self.assertEqual(result.returncode, code, report)
        return report

    def test_register_and_continue_from_inside_existing_folder(self):
        other = self.root / "projects/other/HANDOFF.md"
        previous = other.read_bytes()
        before = sorted((p.relative_to(self.repo), p.read_bytes()) for p in self.repo.rglob("*") if p.is_file())
        self.cli("link", "sample", self.repo)
        self.cli("link", "sample", self.repo)
        state = json.loads((self.root / "workspace.json").read_bytes())
        self.assertEqual(state["active"], "other")
        self.assertIn(str(self.repo), self.cli("list"))
        self.assertIn(str(self.repo), self.cli("resume", "sample"))
        self.assertIn(str(self.repo), self.cli("resume", cwd=self.deep))
        self.assertNotIn(str(self.repo), self.cli("resume", "other", cwd=self.deep))
        self.cli("checkpoint", "--done", "已核对源码", "--checked", "运行返回 42",
                 "--next", "在原目录检查入口", cwd=self.deep)
        self.assertIn("运行返回 42", self.cli("resume", "sample"))
        self.assertEqual(other.read_bytes(), previous)
        self.assertEqual(before, sorted((p.relative_to(self.repo), p.read_bytes())
                                       for p in self.repo.rglob("*") if p.is_file()))
        self.cli("doctor", "sample")

    def test_named_resume_at_root_explains_and_preserves_the_default(self):
        self.cli("new", "周刊", "--title", "四月 编辑简报")
        self.cli("use", "other")
        state = self.root / "workspace.json"
        original = state.read_bytes()
        other = self.root / "projects/other/HANDOFF.md"
        other_note = other.read_bytes()
        preview = self.cli("resume", "四月 编辑简报")
        self.assertIn("会选中工作区默认项目 other", preview)
        self.assertIn("--project 周刊", preview)
        command = next(line.strip() for line in preview.splitlines() if line.endswith(" use 周刊"))
        self.assertEqual(state.read_bytes(), original)
        self.cli("checkpoint", "--project", "周刊", "--done", "已编辑原稿",
                 "--checked", "已核对标题", "--next", "明天校对正文")
        self.assertIn("明天校对正文", self.cli("resume", "周刊"))
        self.assertEqual(other.read_bytes(), other_note)
        self.assertEqual(state.read_bytes(), original)
        if os.name == "nt":
            result = subprocess.run(["powershell.exe", "-NoProfile", "-Command", command],
                                    cwd=self.root, capture_output=True, timeout=30)
        else:
            result = subprocess.run(command, shell=True, cwd=self.root, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(state.read_bytes())["active"], "周刊")
        self.assertNotIn("按名查看", self.cli("resume", "周刊"))
        self.assertNotIn("按名查看", self.cli("resume"))

    def test_named_resume_inside_another_project_explains_directory_priority(self):
        self.cli("link", "周刊", self.repo)
        same = self.root / "projects/other/work"
        for cwd in (self.deep, self.root / "projects/周刊/work"):
            preview = self.cli("resume", "other", cwd=cwd)
            self.assertIn("会选中目录所属项目 周刊", preview)
            self.assertIn("--project other", preview)
            self.assertNotIn(" use other", preview)
            self.assertNotIn("按名查看", self.cli("resume", "周刊", "--here", cwd=cwd))
        self.assertNotIn("按名查看", self.cli("resume", "other", cwd=same))
        self.assertIn("不一致", self.cli("resume", "other", "--here", cwd=self.deep, code=2))
        self.cli("checkpoint", "--done", "目录选择验证", "--checked", "从原目录执行",
                 "--next", "核对路由", cwd=self.deep)
        self.assertIn("目录选择验证", self.cli("resume", "周刊"))
        self.assertNotIn("目录选择验证", self.cli("resume", "other"))

    def test_named_resume_with_unusable_routing_keeps_the_named_records(self):
        self.cli("link", "周刊", self.repo)
        (self.deep / "核对.md").write_text("外部草稿", encoding="utf-8")
        self.cli("checkpoint", "--project", "周刊", "--done", "已留下可核对记录",
                 "--checked", "核对外部草稿", "--repo-evidence", "src/inner/核对.md", "--next", "继续审稿")
        state = self.root / "workspace.json"
        data = json.loads(state.read_bytes())
        for bad, code in (({"active": "已搬走"}, 0), ({"locations": []}, 2)):
            damaged = json.dumps({**data, **bad}, ensure_ascii=False).encode()
            state.write_bytes(damaged)
            preview = self.cli("resume", "周刊", code=code)
            self.assertIn("继续审稿", preview)
            self.assertIn("无法确认省略项目名时的目标", preview)
            self.assertIn("--project 周刊", preview)
            self.assertNotIn("会选中工作区默认项目", preview)
            if "locations" in bad:
                self.assertIn("待定位　src/inner/核对.md", preview)
                self.assertNotIn("本机尚未关联", preview)
            self.assertEqual(state.read_bytes(), damaged)

    def test_missing_source_folder_still_allows_reading_record_and_rebinding(self):
        self.cli("link", "saved", self.repo)
        moved = self.repo.with_name("新位置")
        self.repo.rename(moved)
        self.assertIn(str(self.repo), self.cli("resume", "saved"))
        self.assertIn(str(self.repo), self.cli("doctor", "saved", code=2))
        self.cli("link", "saved", moved, code=2)
        self.cli("link", "saved", moved, "--replace")
        self.assertIn(str(moved), self.cli("resume", cwd=moved))
        self.cli("doctor", "saved")
        self.cli("unlink", "saved")
        self.assertTrue((self.root / "projects/saved/HANDOFF.md").is_file())
        self.assertTrue((moved / "src/inner/run.py").is_file())
        self.assertNotIn(str(moved), self.cli("list"))
        self.assertIn(str(self.root / "projects/other"), self.cli("resume", cwd=moved))

    def test_invalid_binding_does_not_leave_a_project(self):
        self.cli("link", "alias", self.root / "projects/other", code=2)
        self.assertFalse((self.root / "projects/alias").exists())
        self.cli("link", "owner", self.repo)
        self.cli("link", "duplicate", self.deep, code=2)
        self.assertFalse((self.root / "projects/duplicate").exists())
        fresh = self.base / "fresh"
        self.cli("init", fresh)
        self.assertNotIn(str(self.repo), (fresh / "workspace.json").read_text(encoding="utf-8"))
        self.assertFalse((fresh / "projects/owner").exists())

    def test_existing_record_keeps_its_history_and_reminds_on_another_machine(self):
        self.cli("checkpoint", "--done", "已有三次审校", "--checked", "初稿已读", "--next", "核对附录")
        original = self.root / "projects/other"
        note = (original / "HANDOFF.md").read_bytes()
        self.cli("link", "other", self.repo)
        self.assertEqual((original / "HANDOFF.md").read_bytes(), note)
        config = (original / "project.json").read_bytes()
        self.assertNotIn(str(self.repo), config.decode())
        self.cli("link", "other", self.repo)
        self.assertEqual((original / "project.json").read_bytes(), config)
        fresh = self.base / "elsewhere"
        self.cli("init", fresh)
        shutil.copytree(original, fresh / "projects/other")
        resumed = self.cli("resume", "other", engine=fresh, cwd=fresh)
        self.assertIn("本机尚未关联原项目目录", resumed)
        self.assertIn("核对附录", resumed)

    def test_code_workflow_uses_the_original_repository_and_keeps_prior_notes(self):
        existing = self.root / "projects/other"
        handoff = (existing / "HANDOFF.md").read_bytes()
        self.cli("link", "other", self.repo, "--workflow", "code")
        self.assertEqual((existing / "HANDOFF.md").read_bytes(), handoff)
        self.assertEqual(json.loads((existing / "project.json").read_bytes())["workflow"], "code")
        self.assertIn(str(self.root / "workflows/code.md"), self.cli("resume", cwd=self.deep))
        self.cli("link", "other", self.repo)
        self.assertEqual(json.loads((existing / "project.json").read_bytes())["workflow"], "code")
        self.cli("new", "prototype", "--workflow", "code")
        self.assertIn("最小可运行示例", self.cli("resume", "prototype"))
        self.cli("doctor")

    def test_original_folder_guide_runs_from_deep_directory_and_checks_its_owner(self):
        instructions = self.repo / "AGENTS.md"
        instructions.write_text("# 原项目说明\n\n先运行单元测试。\n", encoding="utf-8")
        before = instructions.read_bytes()
        self.cli("link", "sample", self.repo)
        guide = self.cli("guide", "sample")
        command = guide.split("```", 2)[1].splitlines()[1]
        self.assertIn(str(self.root), command)
        self.assertIn("--root", command)
        self.assertIn("resume sample --here", command)
        args = (["powershell", "-NoProfile", "-NonInteractive", "-Command", command+"\nexit $LASTEXITCODE"]
                if os.name == "nt" else ["sh", "-c", command])
        result = subprocess.run(args, cwd=self.deep, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("sample", result.stdout.decode("utf-8", errors="replace"))
        misplaced = self.base / "另一份检出"
        misplaced.mkdir()
        self.assertIn("尚未对应", self.cli("resume", "sample", "--here", cwd=misplaced, code=2))
        self.cli("link", "other", misplaced)
        self.assertIn("不一致", self.cli("resume", "sample", "--here", cwd=misplaced, code=2))
        self.assertIn(str(self.repo), self.cli("resume", "--here", cwd=self.deep))
        self.assertEqual(instructions.read_bytes(), before)
