"""Exercise fresh Git checkouts before the first project or first material exists."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from workspace_bootstrap import init_workspace


ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which("git"), "requires local Git")
class EmptyCheckoutTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-empty-checkout-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.original = self.base / "独立工作区"
        self.clone = self.base / "干净检出"
        self.env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1",
                        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0")
        init_workspace(ROOT, self.original)

    def git(self, cwd, *args):
        subprocess.run(["git", "-c", "user.name=Workspace Test", "-c", "user.email=test@example.invalid",
                        "-c", "core.autocrlf=true", *map(str, args)], cwd=cwd, env=self.env,
                       capture_output=True, timeout=20, check=True)

    def checkout(self):
        self.git(self.original, "init", "--quiet")
        self.git(self.original, "add", "--all")
        self.git(self.original, "commit", "--quiet", "-m", "Isolated checkout test")
        self.git(self.base, "clone", "--no-local", "--quiet", "--", self.original, self.clone)

    def cli(self, root, *args, expected=0):
        result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(root / "ws.py"), *map(str, args)],
                                cwd=root, env=self.env, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def test_empty_workspace_can_start_a_project_after_clone(self):
        self.checkout()
        self.assertTrue((self.clone / "projects").is_dir())
        self.cli(self.clone, "list")
        self.cli(self.clone, "new", "journal")
        self.cli(self.clone, "doctor", "journal")

    def test_empty_project_can_receive_and_deliver_after_clone(self):
        self.cli(self.original, "new", "journal")
        self.checkout()
        self.cli(self.clone, "doctor", "journal")
        before = self.cli(self.clone, "resume")
        self.assertNotIn(".gitkeep", before)
        self.assertNotIn("最近工作文件", before)
        project = self.clone / "projects/journal"
        source = self.base / "合成样本.txt"
        original = b"20 + 21\r\n"
        source.write_bytes(original)
        self.cli(self.clone, "import", source)
        draft = project / "work/result.txt"
        draft.write_text("41\n", encoding="utf-8")
        self.cli(self.clone, "publish", "v1", "--file", "work/result.txt", "--registered",
                 "--check", "20+21=41", "--note", "首次交付")
        self.cli(self.clone, "verify", "v1")
        archive = project / "deliverables/v1"
        receipt = json.loads((archive / "manifest.json").read_bytes())
        self.assertEqual([s["path"] for s in receipt["sources"]], ["materials/合成样本.txt"])
        self.assertEqual(receipt["sources"][0]["sha256"], hashlib.sha256(original).hexdigest())
        self.assertEqual({p.name for p in archive.iterdir()}, {"manifest.json", "result.txt"})
        self.assertEqual((archive / "result.txt").read_bytes(), draft.read_bytes())
        self.assertEqual((project / "materials/合成样本.txt").read_bytes(), source.read_bytes())
        register = json.loads((project / "project.json").read_bytes())
        self.assertEqual(register["inputs"], ["materials/合成样本.txt"])
        self.assertEqual(register["methods"], [])
        self.cli(self.clone, "register", "--input", "materials/.gitkeep", expected=2)
        self.cli(self.clone, "publish", "v2", "--file", "work/.gitkeep", "--registered",
                 "--check", "不应交付目录占位", "--note", "占位", expected=2)
        self.assertFalse((project / "deliverables/v2").exists())
        self.cli(self.clone, "verify", "v1")


if __name__ == "__main__":
    unittest.main()
