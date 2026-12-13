"""Reopen checkpoint evidence through the installed workspace CLI in a fresh process."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ENGINE = Path(__file__).resolve().parents[1]
FIELD = "依据指纹　"

# On Windows the digest reader opens a native handle and wraps its descriptor.
# Observe both named opens and wrapped descriptors, while allowing metadata lookups.
WATCH_OPENS = """
import json, os, runpy, sys
from pathlib import Path
files = [Path(path) for path in json.loads(sys.argv[1])]
identities = {(info.st_dev, info.st_ino) for info in (path.stat() for path in files)}
def observe(event, args):
    if event == 'open':
        handle = args[0]
        if isinstance(handle, int):
            info = os.fstat(handle)
            forbidden = (info.st_dev, info.st_ino) in identities
        else:
            forbidden = isinstance(handle, (str, bytes)) and Path(os.fsdecode(handle)).absolute() in files
        if forbidden:
            raise AssertionError('resume opened a checkpoint evidence file')
sys.addaudithook(observe)
sys.argv = sys.argv[2:]
sys.path.insert(0, str(Path(sys.argv[0]).parent))
runpy.run_path(sys.argv[0], run_name='__main__')
"""


class EvidenceFingerprintsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-handoff-hash-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "我的 工作区"
        self.repo = base / "原文 仓库"
        self.repo.mkdir()
        self.cli("init", self.root, engine=ENGINE, cwd=base)
        self.cli("new", "便签")
        self.cli("link", "编辑", self.repo)
        self.project = self.root / "projects/编辑"
        self.note = self.project / "HANDOFF.md"
        self.ref = "work/周报 [初稿].txt"
        self.local = self.project / self.ref
        self.external = self.repo / self.ref
        self.external.parent.mkdir()
        self.local.write_bytes(b"local A")
        self.external.write_bytes(b"draft A")

    def cli(self, *args, code=0, cwd=None, engine=None, observe=()):
        command = [sys.executable, "-B", "-X", "utf8"]
        if observe:
            command.extend(["-c", WATCH_OPENS, json.dumps(list(map(str, observe)))])
        command.extend([str((engine or self.root) / "ws.py"), *map(str, args)])
        result = subprocess.run(command, cwd=cwd or self.root, capture_output=True, encoding="utf-8", timeout=30)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, code, output)
        return output

    def checkpoint(self, *args, done="复核周报", code=0):
        return self.cli("checkpoint", "--project", "编辑", "--done", done, "--checked", "已对照原件",
                        "--next", "准备定稿", *args, code=code)

    def verify(self, code=0):
        return self.cli("verify", "--handoff", "--project", "编辑", code=code)

    def test_same_path_in_both_scopes_and_same_size_and_mtime_edit(self):
        more = "work/第二 项.txt"
        for directory in (self.project, self.repo):
            (directory / more).write_bytes(b"also checked")
        self.checkpoint("--fingerprint", "--evidence", self.ref, "--evidence", more,
                        "--repo-evidence", self.ref, "--repo-evidence", more)
        saved = self.note.read_bytes()
        self.assertIn("4/4", self.cli("verify", "--handoff", cwd=self.repo))
        prior = self.external.stat()
        self.external.write_bytes(b"draft B")
        os.utime(self.external, ns=(prior.st_atime_ns, prior.st_mtime_ns))
        self.assertEqual((self.external.stat().st_size, self.external.stat().st_mtime_ns),
                         (prior.st_size, prior.st_mtime_ns))
        refs = [self.local, self.external, self.project / more, self.repo / more]
        resume = self.cli("resume", "编辑", observe=refs)
        self.assertIn("verify --handoff --project 编辑", resume)
        self.assertNotIn("内容已变化", resume)
        self.assertNotIn(FIELD + "{", resume)
        changed = self.verify(code=3)
        self.assertIn("内容已变化　原项目目录　" + self.ref, changed)
        self.assertIn("指纹相符　工作区记录　" + self.ref, changed)
        self.assertIn("3/4", changed)
        self.assertEqual(self.note.read_bytes(), saved)

    def test_offline_original_directory_can_be_rebound_without_updating_the_snapshot(self):
        self.checkpoint("--repo-evidence", self.ref, "--fingerprint")
        saved = self.note.read_bytes()
        moved = self.repo.with_name("搬迁 原文")
        self.repo.rename(moved)
        offline = self.verify(code=3)
        self.assertIn(self.ref, offline)
        self.assertIn("0/1", offline)
        self.cli("link", "编辑", moved, "--replace")
        self.assertIn("1/1", self.verify())
        self.assertEqual(self.note.read_bytes(), saved)

    def test_unfingerprinted_newest_record_never_borrows_older_fingerprints(self):
        self.checkpoint("--evidence", self.ref)
        self.assertNotIn("verify --handoff", self.cli("resume", "编辑"))
        self.assertIn("没有保存依据指纹", self.verify(code=2))
        self.checkpoint("--evidence", self.ref, "--fingerprint")
        self.assertIn("1/1", self.verify())
        self.checkpoint("--evidence", self.ref, done="本次只记原件位置")
        self.assertIn("没有保存依据指纹", self.verify(code=2))
        self.assertNotIn("verify --handoff", self.cli("resume", "编辑"))

    def test_incomplete_or_malformed_fingerprints_fail_before_any_success_is_reported(self):
        self.checkpoint("--fingerprint", "--repo-evidence", self.ref, "--evidence", self.ref)
        original = self.note.read_bytes()
        body = original.decode("utf-8")
        line = next(row for row in body.splitlines() if row.startswith(FIELD))
        good = json.loads(line[len(FIELD):])
        self.assertEqual(good["project"][self.ref], hashlib.sha256(self.local.read_bytes()).hexdigest())
        self.assertEqual(good["repo"][self.ref], hashlib.sha256(self.external.read_bytes()).hexdigest())
        corrupt = {
            "truncated": "{",
            "missing_scope": json.dumps({"project": good["project"]}),
            "undeclared_path": json.dumps({**good, "project": {"work/other.txt": "1" * 64}}),
            "bad_digest": json.dumps({**good, "repo": {self.ref: "1234"}}),
            "duplicate_line": line[len(FIELD):] + "\n" + line,
        }
        for issue, replacement in corrupt.items():
            with self.subTest(issue=issue):
                self.note.write_bytes(body.replace(line, FIELD + replacement).encode("utf-8"))
                self.assertNotIn("指纹相符", self.verify(code=2))
        self.note.write_bytes(original)
        self.assertIn("2/2", self.verify())

    def test_empty_or_missing_selected_file_does_not_append_a_partial_snapshot(self):
        original = self.note.read_bytes()
        for args in ((), ("--evidence", self.ref, "--evidence", "work/不存在.md")):
            with self.subTest(args=args):
                self.checkpoint("--fingerprint", *args, code=2)
                self.assertEqual(self.note.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
