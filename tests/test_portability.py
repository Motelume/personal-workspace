"""Keep the active tool and the selected data root when continuing an older workspace."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from workspace_bootstrap import init_workspace


ROOT = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")


def fingerprints(folder):
    return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).digest()
            for p in folder.rglob("*") if p.is_file()}


class PortabilityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-portability-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.engine = self.base / "新版 '工具'"
        self.old = self.base / "O'Brien 的旧工作区"
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")
        init_workspace(ROOT, self.engine)
        init_workspace(ROOT, self.old)
        self.assertEqual(self.cli(self.old, "new", "alpha", "--goal", "核对合成计数").returncode, 0)
        self.project = self.old / "projects/alpha"
        (self.project / "materials/input.txt").write_text("20 21\n", encoding="utf-8")
        (self.project / "work/result.txt").write_text("41\n", encoding="utf-8")
        result = self.cli(self.old, "publish", "v1", "--file", "work/result.txt",
                          "--source", "materials/input.txt", "--check", "20+21=41", "--note", "合成周报")
        self.assertEqual(result.returncode, 0, result.stdout)
        with (self.project / "TASK.md").open("a", encoding="utf-8") as task:
            task.write("\n手写约定：保留两个分项。\n")
        # Older installs can lack newer engine modules. Make its launcher distinguishable.
        (self.old / "workspace_status.py").unlink()
        (self.old / "ws.cmd").write_bytes(b"@exit /b 73\r\n")

    def cli(self, engine, *arguments):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(engine / "ws.py"), *arguments],
                              cwd=self.base, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf-8", timeout=20)

    def powershell(self, script, cwd, **environment):
        return subprocess.run([POWERSHELL, "-NoProfile", "-NonInteractive", "-Command",
                               "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n" + script],
                              cwd=cwd, env={**self.env, **environment}, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, encoding="utf-8", timeout=30)

    def test_init_suggests_migration_and_preserves_every_old_file(self):
        before = fingerprints(self.old)
        result = self.cli(self.engine, "init", str(self.old))
        self.assertEqual(result.returncode, 2, result.stdout)
        self.assertIn("迁移已有工作区", result.stdout)
        self.assertIn("较早版本", result.stdout)
        self.assertEqual(before, fingerprints(self.old))

    def test_printed_command_runs_with_the_current_tool_and_bound_root(self):
        before = fingerprints(self.old)
        result = self.cli(self.engine, "--root", str(self.old), "resume")
        self.assertEqual(result.returncode, 0, result.stdout)
        command = next(line.split("核验命令", 1)[1].strip() for line in result.stdout.splitlines()
                       if line.startswith("核验命令"))
        self.assertIn("--root", command)
        if os.name == "nt":
            if not POWERSHELL:
                self.skipTest("PowerShell is required to paste the Windows command")
            checked = self.powershell(command + "\nexit $LASTEXITCODE", self.base)
        else:
            checked = subprocess.run(["sh", "-c", command], cwd=self.base, env=self.env,
                                     capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(checked.returncode, 0, checked.stdout)
        self.assertIn("成果指纹通过", checked.stdout)
        self.assertEqual(before, fingerprints(self.old))

    def test_doctor_checks_legacy_project_with_current_engine_and_its_own_catalog(self):
        for name in ("workspace_locations.py", "workspace_profile.py", "capabilities.example.json"):
            (self.old / name).unlink()
        before = fingerprints(self.old)
        for args in (("doctor",), ("doctor", "alpha"), ("resume", "alpha")):
            result = self.cli(self.engine, "--root", str(self.old), *args)
            self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("核对合成计数", result.stdout)
        self.assertEqual(fingerprints(self.old), before)
        config = self.project / "project.json"
        record = json.loads(config.read_bytes())
        record["profile"] = {"settings": ["legacy-only"]}
        config.write_text(json.dumps(record), encoding="utf-8")
        result = self.cli(self.engine, "--root", str(self.old), "doctor", "alpha")
        self.assertEqual(result.returncode, 2)
        self.assertIn("未登记的 legacy-only", result.stdout)
        catalog = self.old / "capabilities.json"
        catalog.write_text(json.dumps({"schema": 1, "settings": {"legacy-only": "保留字数限制。"}}), encoding="utf-8")
        result = self.cli(self.engine, "--root", str(self.old), "doctor", "alpha")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("迁移已有工作区", result.stdout)
        catalog.write_text("{", encoding="utf-8")
        result = self.cli(self.engine, "--root", str(self.old), "doctor", "alpha")
        self.assertEqual(result.returncode, 2)
        self.assertIn("无法读取 capabilities.json", result.stdout)

    def test_new_engine_reports_its_own_missing_files_even_if_target_has_a_copy(self):
        self.assertTrue((self.old / "workspace_intake.py").is_file())
        (self.engine / "workspace_intake.py").unlink()
        (self.engine / "capabilities.example.json").unlink()
        for args in (("doctor",), ("--root", str(self.old), "doctor", "alpha")):
            result = self.cli(self.engine, *args)
            self.assertEqual(result.returncode, 2, result.stdout)
            for name in ("workspace_intake.py", "capabilities.example.json"):
                self.assertIn(f"{self.engine} 缺少 {name}", result.stdout)

    @unittest.skipUnless(os.name == "nt" and POWERSHELL, "README uses Windows PowerShell")
    def test_first_result_readme_runs_only_in_the_new_literal_directory(self):
        example = (ROOT / "README.md").read_text(encoding="utf-8").split("## 从空目录做出第一份结果", 1)[1]
        block = re.search(r"```powershell\n(.*?)\n```", example, re.S)[1]
        # Open a shell already in the distribution directory, as instructed in the README.
        command = "Set-Location -LiteralPath $env:DEMO_SOURCE -ErrorAction Stop\n" + block
        parent = self.base / "中文 [资料组]"
        parent.mkdir()
        source = parent / "合成 示例"
        init_workspace(ROOT, source, with_example=True)
        before = fingerprints(source)
        result = self.powershell(command, source, DEMO_SOURCE=str(source))
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(fingerprints(source), before)
        target = parent / "我的练习工作区"
        self.assertEqual(json.loads((target / "workspace.json").read_bytes())["active"], "study-rooms")
        self.assertTrue((target / "projects/study-rooms/deliverables/v1/report.md").is_file())
        self.assertIn("[座位口径]", self.cli(target, "resume", "座位占用练习").stdout)
        preview = self.cli(target, "release", "preview")
        self.assertEqual(preview.returncode, 0, preview.stdout)
        saved = fingerprints(target)
        repeated = self.powershell(command, source, DEMO_SOURCE=str(source))
        self.assertNotEqual(repeated.returncode, 0, repeated.stdout)
        self.assertIn("练习目录已存在", repeated.stdout)
        self.assertEqual(fingerprints(target), saved)
        self.assertEqual(fingerprints(source), before)

        # A basic distribution lacks the example. No later command may write to that distribution.
        basic_before = fingerprints(self.engine)
        failed = self.powershell(command, self.engine, DEMO_SOURCE=str(self.engine))
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertEqual(fingerprints(self.engine), basic_before)
        self.assertFalse((self.base / "我的练习工作区").exists())

    @unittest.skipUnless(os.name == "nt" and POWERSHELL, "README uses Windows PowerShell")
    def test_readme_migrates_one_complete_project_and_refuses_an_existing_target(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        instructions = readme.split("## 迁移已有工作区", 1)[1].split("\n## ", 1)[0]
        read_old, create_new, copy_project = re.findall(r"```powershell\n(.*?)\n```", instructions, re.S)
        old_bytes = fingerprints(self.old)
        simulated_answers = (
            "$ErrorActionPreference = 'Stop'\n"
            "function Read-Host ($prompt) { if ($prompt -like '*路径*') { $env:OLD_SPACE } else { 'alpha' } }\n"
        )
        script = simulated_answers + "\n".join((read_old, create_new, copy_project, "exit $LASTEXITCODE"))
        migrated = self.powershell(script, self.engine, OLD_SPACE=str(self.old))
        self.assertEqual(migrated.returncode, 0, migrated.stdout)
        destination = self.base / "我的工作区-新版"
        self.assertEqual(fingerprints(destination / "projects/alpha"), fingerprints(self.project))
        checked = self.cli(destination, "verify", "v1")
        self.assertEqual(checked.returncode, 0, checked.stdout)
        self.assertEqual(old_bytes, fingerprints(self.old))
        copied_bytes = fingerprints(destination)
        repeated = self.powershell(simulated_answers + "$old = $env:OLD_SPACE\n" + copy_project,
                                   destination, OLD_SPACE=str(self.old))
        self.assertNotEqual(repeated.returncode, 0, repeated.stdout)
        self.assertIn("已存在同名项目", repeated.stdout)
        # Pasting the same migration step in a different workspace still targets the named destination.
        unrelated_before = fingerprints(self.engine)
        wrong_cwd = self.powershell(simulated_answers + "$old = $env:OLD_SPACE\n" + copy_project,
                                    self.engine, OLD_SPACE=str(self.old))
        self.assertNotEqual(wrong_cwd.returncode, 0, wrong_cwd.stdout)
        self.assertIn(str(destination / "projects/alpha"), wrong_cwd.stdout)
        self.assertEqual(fingerprints(self.engine), unrelated_before)
        repeated_root = self.powershell(simulated_answers + "$old = $env:OLD_SPACE\n" + create_new,
                                        self.engine, OLD_SPACE=str(self.old))
        self.assertNotEqual(repeated_root.returncode, 0, repeated_root.stdout)
        self.assertIn("目标已存在", repeated_root.stdout)
        self.assertEqual(copied_bytes, fingerprints(destination))
        self.assertEqual(old_bytes, fingerprints(self.old))


if __name__ == "__main__":
    unittest.main()
