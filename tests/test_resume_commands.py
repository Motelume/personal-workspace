"""Replay commands copied from resume after entering a separate workspace with the same project ID."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ENGINE = Path(__file__).resolve().parents[1]
PROJECT = "记账工具"


@unittest.skipUnless(os.name == "nt", "exercises the PowerShell commands emitted by the Windows launcher")
class ResumeCommandTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-resume-commands-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.target = self.base / "个人 工作区 [甲]"
        # The linked project happens to contain a second, functioning launcher and a same-named project.
        self.original = self.base / "原有 源码 [乙]"
        self.env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
        for root, label in ((self.target, "目标"), (self.original, "另一处")):
            self.cli(ENGINE, "init", root, cwd=self.base)
            self.cli(root, "new", PROJECT, "--workflow", "code")
            record = root / "projects" / PROJECT
            draft = record / "work/小计.md"
            source = f"materials/{label}账本.txt"
            (record / source).write_text(label + "的两笔账", encoding="utf-8")
            for version in ("v1", "v2"):
                draft.write_text(f"{label}的{version}小计", encoding="utf-8")
                self.cli(root, "publish", version, "--file", "work/小计.md", "--source", source,
                         "--check", f"{label}的{version}核对说明", "--note", "汇总")
            self.cli(root, "checkpoint", "--done", "核过本期账目", "--checked", "逐条比对",
                     "--evidence", source, "--fingerprint", "--next", "补充科目")
            self.cli(root, "new", label + "默认")
        self.cli(self.target, "link", PROJECT, self.original)

    def cli(self, tool, *args, cwd=None, code=0):
        run = subprocess.run([str(tool / "ws.cmd"), *map(str, args)], cwd=cwd or tool, env=self.env,
                             capture_output=True, encoding="utf-8", timeout=30)
        output = run.stdout + run.stderr
        self.assertEqual(run.returncode, code, output)
        return output

    def paste(self, entry, command, *, code=0):
        start = str(self.target).replace("'", "''")
        script = ("[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)\n"
                  "$OutputEncoding = [Console]::OutputEncoding\n$ErrorActionPreference = 'Stop'\n"
                  f"Set-Location -LiteralPath '{start}'\n{entry}\n{command}\nexit $LASTEXITCODE")
        run = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                             cwd=self.base, env=self.env, capture_output=True, encoding="utf-8", timeout=30)
        output = run.stdout + run.stderr
        self.assertEqual(run.returncode, code, output)
        return output

    def copied(self, report, suffix):
        commands = [line[line.index("& "):] for line in report.splitlines()
                    if "& " in line and line.endswith(suffix)]
        self.assertEqual(len(commands), 1, report)
        return commands[0]

    def entry(self, report):
        lines = [line.removeprefix("进入原目录　") for line in report.splitlines() if line.startswith("进入原目录　")]
        self.assertEqual(len(lines), 1, report)
        return lines[0]

    def test_pasted_verify_history_handoff_and_use_reach_the_named_workspace(self):
        summary = self.cli(self.target, "resume", PROJECT)
        entry = self.entry(summary)
        for suffix, proof in ((f"verify v2 --project {PROJECT}", "目标的v2核对说明"),
                              (f"verify --history --project {PROJECT}", "目标的v1核对说明"),
                              (f"verify --handoff --project {PROJECT}", "materials/目标账本.txt")):
            with self.subTest(suffix=suffix):
                self.assertIn(proof, self.paste(entry, self.copied(summary, suffix)))

        def active(root):
            return json.loads((root / "workspace.json").read_bytes())["active"]

        self.assertEqual((active(self.target), active(self.original)), ("目标默认", "另一处默认"))
        self.paste(entry, self.copied(summary, f"use {PROJECT}"))
        self.assertEqual((active(self.target), active(self.original)), (PROJECT, "另一处默认"))

    def test_readable_version_suggestion_survives_damaged_sibling_and_directory_change(self):
        damaged = self.target / "projects" / PROJECT / "deliverables/v1/manifest.json"
        damaged.write_bytes(b"{")
        summary = self.cli(self.target, "resume", PROJECT)
        entry = self.entry(summary)
        refused = self.cli(self.target, "verify", "--project", PROJECT, code=2)
        for source, report in (("resume", summary), ("verify", refused)):
            with self.subTest(source=source):
                command = self.copied(report, f"verify v2 --project {PROJECT}")
                self.assertIn("目标的v2核对说明", self.paste(entry, command))
        self.assertEqual(damaged.read_bytes(), b"{")


if __name__ == "__main__":
    unittest.main()
