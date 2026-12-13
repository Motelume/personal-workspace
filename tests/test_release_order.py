"""Check publication and handoff order with a deterministic clock and temporary projects."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import ws


class ReleaseOrderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-release-order-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "workspace"
        self.cli("init", str(self.root))
        self.cli("new", "reading", "--workflow", "brief")
        self.project = self.root / "projects/reading"
        self.handoff = self.project / "HANDOFF.md"
        (self.project / "materials/votes.txt").write_text("A 3", encoding="utf-8")
        (self.project / "work/result.txt").write_text("A", encoding="utf-8")
        clock = patch("workspace_common.datetime")
        self.now = clock.start().now
        self.addCleanup(clock.stop)

    def cli(self, *args, code=0):
        output = StringIO()
        with redirect_stdout(output), redirect_stderr(output):
            actual = ws.main(["--root", str(self.root), *args])
        self.assertEqual(actual, code, output.getvalue())
        return output.getvalue()

    def at(self, stamp):
        self.now.return_value = datetime.fromisoformat("2026-11-25T23:01:" + stamp + "+08:00")

    def checkpoint(self, *args):
        self.cli("checkpoint", "--done", "票数已核对", "--checked", "确认三票",
                 "--next", "准备讨论题", *args)

    def publish(self, name="v1"):
        self.cli("publish", name, "--file", "work/result.txt", "--source", "materials/votes.txt",
                 "--check", "已核票", "--note", "保存结果")

    def views(self):
        return self.cli("resume"), self.cli("status", "--refresh")

    def test_checkpoint_after_publication_within_the_same_second(self):
        self.at("36.000000")
        self.publish()
        self.at("36.000001")
        self.checkpoint()
        self.assertIn("36.000001+08:00", self.handoff.read_text(encoding="utf-8"))
        for view in self.views():
            self.assertIn("准备讨论题", view)
            self.assertNotIn("先核验已保存的 v1", view)
            self.assertNotIn("无法判断先后", view)

    def test_publication_after_checkpoint_within_the_same_second(self):
        self.at("36.100001")
        self.checkpoint()
        self.at("36.100002")
        self.publish()
        for view in self.views():
            self.assertIn("先核验已保存的 v1", view)
            self.assertNotIn("无法判断先后", view)

    def test_planned_output_path_does_not_acknowledge_a_later_release(self):
        self.at("36.100001")
        self.cli("checkpoint", "--done", "已核票", "--checked", "三票",
                 "--next", "生成 deliverables/v1/result.txt，再记录实际核验")
        self.at("36.100002")
        self.publish()
        for view in self.views():
            self.assertIn("先核验已保存的 v1", view)

    def test_equal_precise_times_and_coarse_legacy_handoff_preserve_next_action(self):
        self.at("36.718934")
        self.publish()
        self.checkpoint()
        original = self.handoff.read_text(encoding="utf-8")
        for note in (original, original.replace("36.718934+", "36+")):
            with self.subTest(note=note):
                self.handoff.write_text(note, encoding="utf-8")
                for view in self.views():
                    self.assertIn("准备讨论题", view)
                    self.assertIn("无法判断先后", view)
                    self.assertNotIn("先核验已保存的 v1", view)
        self.checkpoint("--evidence", "deliverables/v1/result.txt")
        for view in self.views():
            self.assertIn("准备讨论题", view)
            self.assertNotIn("无法判断先后", view)

    def test_legacy_receipt_precision_is_used_for_handoff_and_latest_release(self):
        self.at("36.500000")
        self.checkpoint()
        self.at("36.718934")
        self.publish("archive")
        receipt = self.project / "deliverables/archive/manifest.json"
        old = json.loads(receipt.read_text(encoding="utf-8"))
        old["created_at"] = "2026-11-25T15:01:36+00:00"
        receipt.write_text(json.dumps(old), encoding="utf-8")
        for view in self.views():
            self.assertIn("准备讨论题", view)
            self.assertIn("无法判断先后", view)
        self.at("36.800000")
        self.publish("new")
        message = self.cli("verify", code=2)
        self.assertIn("archive", message)
        self.assertIn("new", message)
        self.cli("verify", "new")
        self.cli("verify", "archive")
        self.at("37.000000")
        self.publish("latest")
        self.assertIn("latest 有 1 份文件", self.cli("verify"))

    def test_hour_or_minute_only_receipt_cannot_displace_or_be_displaced_by_a_guess(self):
        self.at("10.100000")
        self.publish("archive")
        self.at("36.800000")
        self.publish("other")
        self.checkpoint()
        receipt = self.project / "deliverables/archive/manifest.json"
        data = json.loads(receipt.read_bytes())
        for coarse in ("2026-11-25T23:01+08:00", "20261125T2301+0800", "2026-11-25T15Z"):
            with self.subTest(coarse=coarse):
                data["created_at"] = coarse
                receipt.write_text(json.dumps(data), encoding="utf-8")
                message = self.cli("verify", code=2)
                self.assertIn("archive", message)
                self.assertIn("other", message)
                self.assertIn("准备讨论题", self.cli("resume"))
