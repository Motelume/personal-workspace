import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import workspace_delivery as delivery


ROOT = Path(__file__).resolve().parents[1]


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="workspace-delivery-test-")
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.project = self.temp / "project"
        self.files = ["work/报告.md", "work/charts/峰值.txt"]
        self.sources = ["materials/样本.csv", "method.py"]
        for name, text in zip(self.files + self.sources, [
            "基于合成样本的报告", "两组汇总", "a,b\n1,2", "raise AssertionError('project code was executed')"
        ]):
            path = self.project / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.check = "人工对照两组汇总与样本，数字相符。"

    def publish(self, name="v1", **kwargs):
        params = dict(files=self.files, sources=self.sources, check=self.check, note="首轮合成试验")
        return delivery.publish(self.project, name, **(params | kwargs))

    def hashes(self, entries):
        return {p: hashlib.sha256((self.project / p).read_bytes()).hexdigest() for p in entries}

    def test_publishes_nested_files_with_reproducible_paths_and_history(self):
        before = self.hashes(self.files + self.sources)
        out = self.publish()
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["check"], self.check)
        self.assertEqual(manifest["created_at"][-6:], "+08:00")
        self.assertEqual([r["role"] for r in manifest["sources"]], ["material", "method"])
        for row in manifest["outputs"]:
            self.assertEqual(row["sha256"], before[row["work_path"]])
            self.assertEqual((out / row["path"]).read_bytes(), (self.project / row["work_path"]).read_bytes())
        report = "\n".join(delivery.verify(self.project, "v1"))
        self.assertIn(self.check, report)
        self.assertIn("已核验的正式成果文件", report)
        self.assertIn(str(out / "charts/峰值.txt"), report)
        self.assertIn("当前依据与交付时相符：2/2", report)
        self.assertEqual(self.hashes(self.files + self.sources), before)

    def test_verified_locations_are_bounded_and_require_all_sealed_outputs(self):
        extras = [f"work/charts/图表{index}.txt" for index in range(5)]
        for name in extras:
            (self.project / name).write_text(name, encoding="utf-8")
        out = self.publish(files=self.files + extras)
        report = "\n".join(delivery.verify(self.project, "v1"))
        self.assertIn(str(out / "charts/图表2.txt"), report)
        self.assertNotIn(str(out / "charts/图表3.txt"), report)
        self.assertIn(f"共 7 份，完整路径清单见 {out / 'manifest.json'}", report)
        (out / "charts/图表4.txt").write_text("变动", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "交付成果内容已变化") as exc:
            delivery.verify(self.project, "v1")
        self.assertNotIn("已核验的正式成果文件", str(exc.exception))

    def test_repeat_and_existing_empty_version_never_overwritten(self):
        out = self.publish()
        old = (out / "manifest.json").read_bytes()
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.publish()
        self.assertEqual((out / "manifest.json").read_bytes(), old)
        empty = out.parent / "empty"
        empty.mkdir()
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.publish("empty")
        self.assertEqual(list(empty.iterdir()), [])

    def test_missing_or_ambiguous_input_lists_new_version_and_remedy(self):
        with self.assertRaisesRegex(ValueError, "materials/缺失.csv"):
            self.publish(sources=["materials/缺失.csv"])
        for options in ({"files": []}, {"sources": []}, {"check": " "}, {"files": self.files + self.files},
                        {"files": ["materials/样本.csv"]}, {"sources": ["deliverables/v1/报告.md"]},
                        {"files": ["work/manifest.json"]}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.publish(**options)
        self.assertFalse((self.project / "deliverables/v1").exists())

    @unittest.skipUnless(os.name == "nt", "Windows filename case")
    def test_multiple_spellings_of_shared_windows_directory_round_trip(self):
        (self.project / "work/charts/Extra.TXT").write_text("more",encoding="utf-8")
        self.publish(files=["work/CHARTS/峰值.txt","WORK/charts/extra.txt"])
        self.assertIn("成果指纹通过",delivery.verify(self.project,"V1")[0])

    def test_invalid_relative_paths_refused(self):
        for name in ("../v1", ".pending-other", "a/b", "nul", "v1.", "x:y", "C:\\outside", "/outside"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.publish(name)
        for path in ("work/../method.py", "work//report", "work/test. ", "work/report:stream", "X:/work/file"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.publish(files=[path])
        self.assertFalse((self.project / "deliverables/v1").exists())

    def test_current_material_and_work_changes_do_not_rewrite_historical_proof(self):
        out = self.publish()
        old = (out / "manifest.json").read_bytes()
        (self.project / self.sources[0]).write_text("a,b\n3,4", encoding="utf-8")
        (self.project / self.files[0]).unlink()
        result = "\n".join(delivery.verify(self.project, "v1"))
        self.assertIn("成果指纹通过", result)
        self.assertIn("当前依据已变化", result)
        self.assertIn("当前工作稿未核验", result)
        self.assertIn(self.check, result)
        self.assertEqual((out / "manifest.json").read_bytes(), old)

    def test_structured_status_tracks_materials_and_methods_independently_of_drafts(self):
        self.publish()
        (self.project / self.files[0]).unlink()
        report, matched = delivery.check_version(self.project, "v1")
        self.assertTrue(matched)
        self.assertEqual(report, delivery.verify(self.project, "v1"))
        original = (self.project / self.sources[0]).read_bytes()
        (self.project / self.sources[0]).unlink()
        self.assertFalse(delivery.check_version(self.project, "v1")[1])
        (self.project / self.sources[0]).write_bytes(original)
        (self.project / self.sources[1]).write_text("updated method", encoding="utf-8")
        self.assertFalse(delivery.check_version(self.project, "v1")[1])
        (self.project / "deliverables/v1/报告.md").write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "成果内容已变化"):
            delivery.check_version(self.project, "v1")

    def test_explicit_historical_method_never_substitutes_for_changed_material(self):
        out = self.publish()
        receipt = (out/"manifest.json").read_bytes()
        method = self.project/self.sources[1]
        history = self.project/"history/原方法.py.txt"
        history.parent.mkdir()
        history.write_bytes(method.read_bytes())
        method.write_bytes(b"new revision")
        self.assertFalse(delivery.check_version(self.project,"v1")[1])
        report, matched = delivery.check_version(self.project,"v1",["history/原方法.py.txt"])
        self.assertTrue(matched)
        self.assertIn("采用所选历史方法后的依据核验：2/2。",report)
        with self.assertRaisesRegex(ValueError,"方法指纹不符"):
            delivery.check_version(self.project,"v1",[self.sources[0]])
        (self.project/self.sources[0]).write_bytes(b"material revised")
        self.assertFalse(delivery.check_version(self.project,"v1",["history/原方法.py.txt"])[1])
        self.assertEqual((out/"manifest.json").read_bytes(),receipt)

    def test_modified_missing_and_extra_archived_files_are_failures(self):
        out = self.publish()
        report = out / "报告.md"
        old = report.read_bytes()
        report.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "成果内容已变化"):
            delivery.verify(self.project, "v1")
        report.unlink()
        with self.assertRaisesRegex(ValueError, "缺少"):
            delivery.verify(self.project, "v1")
        report.write_bytes(old)
        (out / "unlisted").write_bytes(b"extra")
        with self.assertRaisesRegex(ValueError, "未登记"):
            delivery.verify(self.project, "v1")

    def test_malformed_and_untrusted_manifest_paths(self):
        out = self.publish()
        file = out / "manifest.json"
        data = json.loads(file.read_text(encoding="utf-8"))
        file.write_bytes(b"{")
        with self.assertRaisesRegex(ValueError, "JSON"):
            delivery.verify(self.project, "v1")
        for field, value in (("path", "../outside"), ("work_path", "../outside"), ("sha256", "not-a-hash")):
            changed = json.loads(json.dumps(data))
            changed["outputs"][0][field] = value
            file.write_text(json.dumps(changed), encoding="utf-8")
            with self.subTest(field=field), self.assertRaises(ValueError):
                delivery.verify(self.project, "v1")
        for timestamp in ("broken", "2026-11-19T01:00:00"):
            data["created_at"] = timestamp
            file.write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "日期或时区"):
                delivery.verify(self.project, "v1")

    def test_rejects_hardlinks_for_input_and_archive(self):
        external = self.temp / "unrelated.txt"
        external.write_text("other project", encoding="utf-8")
        hard = self.project / "work/linked.md"
        os.link(external, hard)
        with self.assertRaisesRegex(ValueError, "链接"):
            self.publish(files=["work/linked.md"])
        hard.unlink()
        out = self.publish()
        (out / "报告.md").unlink()
        os.link(external, out / "报告.md")
        with self.assertRaisesRegex(ValueError, "链接"):
            delivery.verify(self.project, "v1")
        self.assertEqual(external.read_text(encoding="utf-8"), "other project")

    @unittest.skipUnless(os.name == "nt", "Windows directory junction")
    def test_junction_cannot_redirect_version_or_input(self):
        external = self.temp / "outside"
        external.mkdir()
        for path in (self.project / "deliverables", self.project / "materials/alias"):
            env = {**os.environ, "WS_LINK_PATH": str(path), "WS_LINK_TARGET": str(external)}
            subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                            "New-Item -ItemType Junction -Path $env:WS_LINK_PATH -Target $env:WS_LINK_TARGET -ErrorAction Stop | Out-Null"],
                           check=True, capture_output=True, timeout=15, env=env)
            try:
                with self.assertRaisesRegex(ValueError, "链接"):
                    self.publish(sources=["materials/alias/unknown"] if path.name == "alias" else self.sources)
                self.assertEqual(list(external.iterdir()), [])
            finally:
                path.rmdir()

    def test_copy_error_leaves_no_published_or_partial_version(self):
        old = self.hashes(self.files + self.sources)
        with patch("workspace_delivery.commit_version", side_effect=OSError("simulated disk write failure")), self.assertRaises(OSError):
            self.publish()
        self.assertEqual(list((self.project / "deliverables").iterdir()), [])
        self.assertEqual(self.hashes(self.files + self.sources), old)
        self.assertTrue(self.publish().is_dir())

    def test_concurrent_publication_commits_exactly_one_complete_version(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(2)
        original = delivery.commit_version
        def commit(stage, destination):
            barrier.wait(timeout=10)
            original(stage, destination)
        def submit():
            try:
                self.publish()
                return "published"
            except ValueError as exc:
                self.assertIn("已存在", str(exc))
                return "preserved"
        with patch("workspace_delivery.commit_version", commit), ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = [workers.submit(submit) for _ in range(2)]
            self.assertCountEqual([f.result() for f in outcomes], ["published", "preserved"])
        self.assertIn("成果指纹通过", delivery.verify(self.project, "v1")[0])
        self.assertEqual([p.name for p in (self.project / "deliverables").iterdir()], ["v1"])

    @unittest.skipUnless(os.name == "nt", "Windows sharing checks")
    def test_files_and_parent_stay_pinned_until_final_commit(self):
        original = delivery.commit_version
        def try_edit(stage, destination):
            for name in self.sources + self.files:
                with self.assertRaises(PermissionError):
                    (self.project / name).write_bytes(b"changed mid-copy")
            with self.assertRaises(PermissionError):
                destination.parent.rename(self.project / "unexpected")
            original(stage, destination)
        with patch("workspace_delivery.commit_version", try_edit):
            self.publish()
        self.assertIn("当前依据与交付时相符：2/2", "\n".join(delivery.verify(self.project, "v1")))

    def test_analysis_receipt_is_checked_without_running_its_program(self):
        out = self.project / "deliverables/v1"
        out.mkdir(parents=True)
        (out / "report.md").write_text("result", encoding="utf-8")
        hashes = self.hashes([*self.sources, "deliverables/v1/report.md"])
        manifest = {"schema": 1, "created_at": "2026-11-19T01:00:00+08:00",
                    "inputs": [{"path": self.sources[0], "sha256": hashes[self.sources[0]]}],
                    "program": {"path": self.sources[1], "sha256": hashes[self.sources[1]]},
                    "outputs": {"report.md": hashes["deliverables/v1/report.md"]},
                    "method": "按行计数", "checks": {"rows": 2}}
        (out / "receipt.json").write_text(json.dumps(manifest), encoding="utf-8")
        result = "\n".join(delivery.verify(self.project, "v1"))
        self.assertIn("按行计数", result)
        self.assertIn("当前依据与交付时相符：2/2", result)

    def test_process_exit_before_commit_leaves_version_name_reusable(self):
        child = """
import json,os,sys
from pathlib import Path
import workspace_delivery as d
d.commit_version=lambda *args:os._exit(51)
d.publish(Path(sys.argv[1]), 'v1', json.loads(sys.argv[2]), json.loads(sys.argv[3]), 'manual check', '')
"""
        args = [sys.executable, "-X", "utf8", "-c", child, str(self.project), json.dumps(self.files), json.dumps(self.sources)]
        self.assertEqual(subprocess.run(args, cwd=ROOT, capture_output=True, timeout=15).returncode, 51)
        self.assertFalse((self.project / "deliverables/v1").exists())
        self.publish()
        self.assertIn("成果指纹通过", delivery.verify(self.project, "v1")[0])
