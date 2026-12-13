"""Exercise the standalone example as a user would, always in a temporary copy."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "examples" / "study-rooms"


def hashes(directory):
    return {p.relative_to(directory).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in directory.rglob("*") if p.is_file()}


class StudyRoomsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="workspace-study-rooms-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.project = self.base / "工作区" / "projects" / "测试项目"
        self.project.mkdir(parents=True)
        manifest = json.loads((ROOT / "demo-manifest.json").read_bytes())
        for relative in manifest["files"]:
            target = self.project / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(SOURCE / relative, target)

    def python(self, script, *args):
        return subprocess.run([sys.executable, "-B", "-X", "utf8", str(script), *map(str, args)],
                              cwd=self.base, capture_output=True, encoding="utf-8", timeout=30)

    def analyze(self, destination):
        return self.python(self.project / "analysis.py", "--output-dir", destination)

    def test_only_new_direct_siblings_under_this_project(self):
        versions = self.project / "deliverables"
        for name in ("v1", "v2"):
            self.assertEqual(self.analyze(versions / name).returncode, 0)
        before = hashes(versions)
        for target in (versions / "v1" / "nested", versions / "v2" / "nested",
                       versions / "unused" / "nested", self.project / "runs" / "batch" / "nested",
                       self.project / "materials" / "extra", self.project / "work" / "extra",
                       self.project.parent / "other" / "deliverables" / "v3", self.base / "outside"):
            with self.subTest(target=target):
                result = self.analyze(target)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertFalse(target.exists())
        self.assertEqual(hashes(versions), before)
        for target in (versions / "v3", self.project / "runs" / "中文 复跑"):
            self.assertEqual(self.analyze(target).returncode, 0)
            output = hashes(target)
            self.assertEqual(set(output), {"report.md", "metrics.json", "receipt.json"})
            self.assertEqual(self.analyze(target).returncode, 2)
            self.assertEqual(hashes(target), output)

    def test_linked_output_parent_stays_untouched(self):
        external = self.base / "other-project"
        external.mkdir()
        container = self.project / "runs"
        if os.name == "nt":
            # A local directory junction works without the Windows symlink privilege.
            import _winapi
            _winapi.CreateJunction(str(external), str(container))
        else:
            container.symlink_to(external, target_is_directory=True)
        self.assertEqual(self.analyze(container / "v1").returncode, 2)
        self.assertEqual(list(external.iterdir()), [])

    def test_two_processes_cannot_overwrite_the_same_version(self):
        destination = self.project / "deliverables" / "one"
        command = [sys.executable, "-B", "-I", "-S", str(self.project / "analysis.py"),
                   "--output-dir", str(destination)]
        processes = [subprocess.Popen(command, cwd=self.base, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                     for _ in range(2)]
        messages = [p.communicate(timeout=30) for p in processes]
        self.assertEqual(sorted(p.returncode for p in processes), [0, 2], messages)
        audit = self.python(self.project / "verify.py", "--result-dir", destination)
        self.assertEqual(audit.returncode, 0, audit.stderr)
        self.assertIn("当前程序 analysis.py", audit.stdout)

    def test_historical_bytes_are_identified_and_recomputed_with_sql(self):
        archive = self.project / "history" / "analysis-legacy.py.txt"
        archive.parent.mkdir()
        # Produce a sealed version from the public example alone. Pin this
        # generated baseline in the temporary verifier, then revise the method.
        method = self.project / "analysis.py"
        shutil.copyfile(method, archive)
        result_dir = self.project / "deliverables" / "v1"
        self.assertEqual(self.analyze(result_dir).returncode, 0)
        verifier = self.project / "verify.py"
        code = verifier.read_text(encoding="utf8")
        pin = next(line for line in code.splitlines() if line.startswith("LEGACY_PROGRAM_HASH = "))
        baseline = hashlib.sha256(archive.read_bytes()).hexdigest()
        verifier.write_text(code.replace(pin, f'LEGACY_PROGRAM_HASH = "{baseline}"'), encoding="utf8")
        method.write_bytes(method.read_bytes() + b"\n# Next revision\n")
        before = hashes(result_dir)
        checked = self.python(self.project / "verify.py")
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("历史程序 history/analysis-legacy.py.txt", checked.stdout)
        self.assertIn("16 组 SQL 重算", checked.stdout)
        self.assertIn("1104 / 可用 1494 = 73.9%", checked.stdout)
        archive.write_bytes(archive.read_bytes() + b"\n")
        mismatch = self.python(self.project / "verify.py")
        self.assertEqual(mismatch.returncode, 2)
        self.assertIn("均未匹配", mismatch.stderr)
        self.assertEqual(hashes(result_dir), before)

    def test_initialized_example_distributes_only_current_methods(self):
        workspace = self.base / "New Workspace"
        init = self.python(ROOT / "ws.py", "init", workspace, "--with-example")
        self.assertEqual(init.returncode, 0, init.stderr)
        created = self.python(workspace / "ws.py", "new", "ready", "--example")
        self.assertEqual(created.returncode, 0, created.stderr)
        project = workspace / "projects" / "ready"
        self.assertFalse((workspace / "examples" / "study-rooms" / "history").exists())
        self.assertFalse((project / "history").exists())
        for filename in ("analysis.py", "verify.py"):
            self.assertEqual((project / filename).read_bytes(), (SOURCE / filename).read_bytes())
        result = self.python(project / "analysis.py", "--output-dir", project / "deliverables/v1")
        self.assertEqual(result.returncode, 0, result.stderr)
        verified = self.python(project / "verify.py")
        self.assertEqual(verified.returncode, 0, verified.stderr)
        self.assertIn("当前程序 analysis.py", verified.stdout)


if __name__ == "__main__":
    unittest.main()
