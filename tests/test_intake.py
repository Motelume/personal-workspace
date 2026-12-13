import base64
import hashlib
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from workspace_common import workspace_lock
from workspace_intake import import_material


class IntakeTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory(prefix="ws-intake-")
        self.addCleanup(box.cleanup)
        self.box = Path(box.name).resolve()
        self.root = self.box / "工作区"
        self.project = self.root / "projects" / "简报"
        self.materials = self.project / "materials"
        self.materials.mkdir(parents=True)
        (self.root / "workspace.json").write_text('{"schema":1,"active":null}', encoding="utf-8")
        self.config = self.project / "project.json"
        self.config.write_text(json.dumps({"schema": 1, "title": "简报", "workflow": "brief",
                                          "inputs": [], "methods": [], "keep": 3}), encoding="utf-8")
        self.source = self.box / "会务安排.md"
        self.source.write_bytes("合成初稿\r\n第一天".encode("utf-8-sig"))
        self.sha = hashlib.sha256(self.source.read_bytes()).hexdigest()

    def receive(self, source=None, name=None):
        return import_material(self.root, self.project, source or self.source, name)

    def test_copy_register_and_repeat_are_byte_stable(self):
        expected = self.source.read_bytes()
        stamp = self.source.stat().st_mtime_ns
        result = self.receive()
        relative = "materials/会务安排.md"
        self.assertEqual(result, {"path": relative, "sha256": self.sha, "copied": True, "registered": True})
        destination = self.project / relative
        self.assertEqual((self.source.read_bytes(), destination.read_bytes()), (expected, expected))
        self.assertEqual(self.source.stat().st_mtime_ns, stamp)
        metadata = json.loads(self.config.read_text(encoding="utf-8"))
        self.assertEqual((metadata["inputs"], metadata["keep"]), ([relative], 3))
        after = (self.config.read_bytes(), self.config.stat().st_mtime_ns, destination.stat().st_mtime_ns)
        self.assertEqual(self.receive(), {**result, "copied": False, "registered": False})
        self.assertEqual(after, (self.config.read_bytes(), self.config.stat().st_mtime_ns, destination.stat().st_mtime_ns))

    def test_conflict_keeps_both_and_use_date_subfolder(self):
        self.receive()
        other = self.box / "第二天" / self.source.name
        other.parent.mkdir()
        other.write_bytes("合成来函：改期。".encode())
        config = self.config.read_bytes()
        target = self.materials / self.source.name
        with self.assertRaisesRegex(ValueError, "--as"):
            self.receive(other)
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), self.sha)
        result = self.receive(other, "第二天/" + self.source.name)
        self.assertEqual((self.project / result["path"]).read_bytes(), other.read_bytes())
        self.assertEqual(len(json.loads(self.config.read_text(encoding="utf-8"))["inputs"]), 2)

    def test_preexisting_equal_file_and_source_already_in_materials(self):
        dest = self.materials / self.source.name
        dest.write_bytes(self.source.read_bytes())
        stamp = dest.stat().st_mtime_ns
        first = self.receive()
        self.assertEqual((first["copied"], first["registered"]), (False, True))
        repeat = self.receive(dest)
        self.assertEqual((repeat["copied"], repeat["registered"]), (False, False))
        self.assertEqual(dest.stat().st_mtime_ns, stamp)

    def test_failed_copy_exposes_no_material_or_partial(self):
        def fail_read(stream, copy_to=None):
            if copy_to is not None:
                copy_to.write(b"prefix")
            raise OSError("simulated full disk")
        config = self.config.read_bytes()
        with patch("workspace_intake.fingerprint", side_effect=fail_read), self.assertRaisesRegex(OSError, "full disk"):
            self.receive()
        self.assertEqual(list(self.materials.iterdir()), [])
        self.assertEqual(list((self.root / ".local").glob("intake-*.part")), [])
        self.assertEqual(self.config.read_bytes(), config)
        self.assertEqual(self.receive()["sha256"], self.sha)

    def test_abrupt_process_exit_cleans_windows_partial_and_retry_succeeds(self):
        local = self.root / ".local"
        local.mkdir()
        handwritten = local / "intake-自写笔记.part"
        handwritten.write_bytes(b"manually written before the import")
        child = """
import os, sys
from pathlib import Path
import workspace_intake as intake
def stop(stream, copy_to=None):
    copy_to.write(b'prefix')
    copy_to.flush()
    os._exit(23)
intake.fingerprint = stop
intake.import_material(*(Path(p) for p in sys.argv[1:]))
"""
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", child,
                                 str(self.root), str(self.project), str(self.source)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 23, result.stderr)
        self.assertEqual(list(self.materials.iterdir()), [])
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["inputs"], [])
        scratch = [p for p in local.glob("intake-*.part") if p != handwritten]
        self.assertEqual([p.read_bytes() for p in scratch], [] if os.name == "nt" else [b"prefix"])
        self.assertEqual(self.receive()["sha256"], self.sha)
        self.assertEqual(handwritten.read_bytes(), b"manually written before the import")

    @unittest.skipUnless(os.name == "nt", "Windows 按系统句柄退出时自动清理")
    def test_exit_immediately_after_link_preserves_complete_unregistered_copy(self):
        local = self.root / ".local"
        local.mkdir()
        handwritten = local / "intake-自写笔记.part"
        handwritten.write_bytes(b"manually written before publication")
        child = """
import os, sys
from pathlib import Path
import workspace_intake as intake
link = os.link
def stop(*args):
    link(*args)
    os._exit(25)
intake.os.link = stop
intake.import_material(*(Path(p) for p in sys.argv[1:]))
"""
        result = subprocess.run([sys.executable, "-X", "utf8", "-c", child,
                                 str(self.root), str(self.project), str(self.source)],
                                cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 25, result.stderr)
        target = self.materials / self.source.name
        self.assertEqual((hashlib.sha256(target.read_bytes()).hexdigest(), target.stat().st_nlink), (self.sha, 1))
        self.assertEqual(list(local.glob("intake-*.part")), [handwritten])
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["inputs"], [])
        self.assertEqual(self.receive(), {"path": "materials/" + self.source.name,
                                          "sha256": self.sha, "copied": False, "registered": True})
        self.assertEqual(handwritten.read_bytes(), b"manually written before publication")

    @unittest.skipUnless(os.name == "nt", "模拟不支持硬链接的 Windows 卷")
    def test_no_hardlinks_falls_back_to_non_overwriting_publication(self):
        with patch("workspace_intake.os.link", side_effect=OSError(errno.ENOTSUP, "unsupported")):
            result = self.receive()
        self.assertTrue(result["copied"])
        self.assertEqual((self.project / result["path"]).read_bytes(), self.source.read_bytes())
        self.assertEqual(list((self.root / ".local").glob("intake-*.part")), [])

    def test_linked_same_name_is_never_adopted(self):
        target = self.materials / self.source.name
        try:
            os.link(self.source, target)
        except OSError:
            self.skipTest("测试文件系统缺少硬链接支持。")
        separate = self.box / "独立来件"
        separate.write_bytes(self.source.read_bytes())
        with self.assertRaisesRegex(ValueError, "链接"):
            self.receive(separate, self.source.name)
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), self.sha)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["inputs"], [])

    def test_registration_failure_leaves_verified_material_and_retry_finishes(self):
        with patch("workspace_intake.register_sources", side_effect=OSError("simulated busy metadata")):
            with self.assertRaisesRegex(ValueError, "材料已保存在.*登记尚未完成.*register"):
                self.receive()
        dest = self.materials / self.source.name
        self.assertEqual(hashlib.sha256(dest.read_bytes()).hexdigest(), self.sha)
        retry = self.receive()
        self.assertEqual((retry["copied"], retry["registered"]), (False, True))

    def test_simultaneous_external_destination_is_preserved(self):
        other = b"separately written file"
        def race(scratch, destination):
            destination.write_bytes(other)
            raise FileExistsError("simulated second writer")
        publish_operation = "workspace_intake.os.link" if os.name == "nt" else "workspace_intake.commit_version"
        with patch(publish_operation, side_effect=race), self.assertRaisesRegex(ValueError, "--as"):
            self.receive()
        self.assertEqual((self.materials / self.source.name).read_bytes(), other)
        self.assertEqual(json.loads(self.config.read_text(encoding="utf-8"))["inputs"], [])
        self.assertEqual(list((self.root / ".local").glob("intake-*.part")), [])

    def test_active_workspace_writer_and_invalid_target_do_not_modify_data(self):
        with workspace_lock(self.root), self.assertRaisesRegex(ValueError, "另一条命令"):
            self.receive()
        for name in ("../越界.md", "AUX.txt", "C:/外部.md", ".git/change", ""):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.receive(name=name)
        with self.assertRaises(ValueError):
            import_material(self.root, self.box, self.source)
        with self.assertRaises(ValueError):
            self.receive(self.source.parent)
        self.assertEqual(list(self.materials.iterdir()), [])

    def test_source_on_second_volume(self):
        if os.name != "nt" or Path.cwd().drive.casefold() == self.root.drive.casefold():
            self.skipTest("测试源目录和系统临时目录没有分别位于两个 Windows 卷。")
        with tempfile.TemporaryDirectory(prefix="ws-cross-volume-", dir=Path.cwd()) as other:
            source = Path(other) / self.source.name
            source.write_bytes(self.source.read_bytes())
            result = self.receive(source)
            self.assertEqual(result["sha256"], self.sha)
            self.assertEqual((self.project / result["path"]).read_bytes(), source.read_bytes())


@unittest.skipUnless(os.name == "nt", "使用真实 Windows PowerShell 和分发出的 ws.cmd")
class InstalledIntakeTests(unittest.TestCase):
    def test_two_days_in_newly_installed_workspace(self):
        engine = Path(__file__).resolve().parents[1]
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        with tempfile.TemporaryDirectory(prefix="ws-installed-intake-") as folder:
            box = Path(folder).resolve()
            dest = box / "独立 工作区"
            first = box / "第一天" / "安排.md"
            second = box / "第二天" / first.name
            first.parent.mkdir()
            second.parent.mkdir()
            first.write_bytes("第一天合成材料：15点开放。".encode("utf-8-sig"))
            second.write_bytes("第二天合成材料：调整到16点。".encode())
            env = {**os.environ, "INTAKE_WORK": str(dest), "INTAKE_FIRST": str(first), "INTAKE_SECOND": str(second)}

            def shell(cwd, lines, expected=0):
                # A fresh PowerShell process uses only the installed ws.cmd and
                # persisted workspace state. Preserve the exit code of each call.
                script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)\n"
                script += "\n".join(line + "; if ($LASTEXITCODE -ne 0) {exit $LASTEXITCODE}" for line in lines)
                script += "\nexit 0"
                encoded = base64.b64encode(script.encode("utf-16le")).decode("ascii")
                process = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                                         cwd=cwd, env=env, capture_output=True, timeout=30)
                log = (process.stdout + process.stderr).decode("utf-8", errors="replace")
                self.assertEqual(process.returncode, expected, log)
                return log

            shell(engine, [r".\ws.cmd init $env:INTAKE_WORK"])
            readme = (dest / "README.md").read_text(encoding="utf-8")
            self.assertIn(r".\ws.cmd import", readme)
            self.assertIn("--registered", readme)
            self.assertEqual((dest / "workspace_intake.py").read_bytes(), (engine / "workspace_intake.py").read_bytes())
            shell(dest, [r'.\ws.cmd new 会务 --workflow brief --goal "核对两份活动通知"',
                         r".\ws.cmd import $env:INTAKE_FIRST"])
            project = dest / "projects/会务"
            (project / "work/口径.md").write_text("按通知日期核对。", encoding="utf-8")
            draft = project / "work/结果.md"
            draft.write_text("预计15点开放。", encoding="utf-8")
            shell(dest, [r".\ws.cmd register --input materials/安排.md --method work/口径.md",
                         r'.\ws.cmd publish v1 --file work/结果.md --registered --check "已核对首份通知" --note "初稿"',
                         r".\ws.cmd verify v1"])
            manifest1 = project / "deliverables/v1/manifest.json"
            prior = {path.name: path.read_bytes() for path in manifest1.parent.iterdir()}
            before = (project / "project.json").read_bytes()
            self.assertIn("--as", shell(dest, [r".\ws.cmd import $env:INTAKE_SECOND"], expected=2))
            shell(dest, [r".\ws.cmd import $env:INTAKE_FIRST",
                         r".\ws.cmd register --input materials/安排.md --method work/口径.md"])
            self.assertEqual((project / "project.json").read_bytes(), before)
            self.assertEqual((project / "materials/安排.md").read_bytes(), first.read_bytes())

            draft.write_text("两份通知核对后，最新开放时间为16点。", encoding="utf-8")
            shell(dest, [r".\ws.cmd resume", r'.\ws.cmd import $env:INTAKE_SECOND --as "第二天/安排.md"',
                         r'.\ws.cmd publish v2 --file work/结果.md --registered --check "已核对两份通知" --note "改期"',
                         r".\ws.cmd verify v2"])
            self.assertEqual({p.name: p.read_bytes() for p in manifest1.parent.iterdir()}, prior)
            self.assertEqual((project / "materials/第二天/安排.md").read_bytes(), second.read_bytes())
            for name, roles in (("v1", ["material", "method"]), ("v2", ["material", "material", "method"])):
                receipt = project / "deliverables" / name / "manifest.json"
                records = json.loads(receipt.read_text(encoding="utf-8"))["sources"]
                self.assertEqual([row["role"] for row in records], roles)
                self.assertEqual([row["sha256"] for row in records],
                                 [hashlib.sha256((project / row["path"]).read_bytes()).hexdigest() for row in records])


if __name__ == "__main__":
    unittest.main()
