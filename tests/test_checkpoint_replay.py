import contextlib
from io import StringIO
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ws
from workspace_bootstrap import init_workspace


class CheckpointReplayTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-replay-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "个人工作区"
        init_workspace(ws.ENGINE, self.root)
        self.cli("new", "ledger", "--goal", "汇总有效报名")
        self.project = self.root / "projects/ledger"
        self.note = self.project / "HANDOFF.md"
        self.state = self.root / "STATUS.md"
        self.first = ["checkpoint", "--done", "按行核对报名", "--checked", "甲甲乙共三行",
                      "--decision-key", "计数", "--decision", "每行计一人次", "--next", "按行填三人次"]
        self.second = ["checkpoint", "--done", "主管确定口径", "--checked", "甲甲乙仅两人",
                       "--decision-key", "计数", "--decision", "按报名人去重", "--next", "在新版本发布两人"]

    def cli(self, *args, code=0):
        output = StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = ws.main(["--root", str(self.root), *args])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    def disconnected(self, *args):
        # The child CLI sees a real, disconnected stdout after the filesystem operation.
        read_fd, write_fd = os.pipe()
        os.close(read_fd)
        with os.fdopen(write_fd, "wb", buffering=0) as disconnected:
            result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(self.root / "ws.py"), *args],
                                    cwd=self.root, stdout=disconnected, stderr=subprocess.PIPE,
                                    encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stderr

    def state_bytes(self):
        return [path.read_bytes() for path in (self.note, self.state, self.root / "workspace.json",
                                                self.project / "project.json")]

    def test_lost_reply_and_delayed_replay_preserve_the_newer_decision_and_next_step(self):
        self.assertIn("已保存", self.disconnected(*self.first))
        self.assertIn("按行核对报名", self.state.read_text(encoding="utf-8"))
        before = self.state_bytes()
        first_retry = self.cli(*self.first)
        self.assertIn("相同交接已保存于", first_retry)
        self.assertIn("第 ", first_retry)
        self.assertEqual(self.state_bytes(), before)
        self.cli(*self.second)
        newer = self.state_bytes()
        self.assertEqual(first_retry, self.cli(*self.first))
        self.assertEqual(self.state_bytes(), newer)
        view = self.cli("resume")
        self.assertIn("[计数] 按报名人去重", view)
        self.assertIn("在新版本发布两人", view)
        self.assertNotIn("workspace-checkpoint", view)
        self.assertNotIn("workspace-checkpoint", self.cli("log"))
        self.cli(*self.first, "--repeat")
        self.assertEqual(self.note.read_text(encoding="utf-8").count("已完成　按行核对报名"), 2)
        self.assertIn("[计数] 每行计一人次", self.cli("resume"))
        self.assertNotEqual(first_retry, self.cli(*self.first))

    def test_replaying_a_retirement_does_not_retire_the_later_reactivated_decision(self):
        self.cli(*self.first)
        end = ["checkpoint", "--done", "停止填报这一期", "--checked", "已结项", "--retire-decision", "计数",
               "--decision", "统计期结束", "--next", "封存报表"]
        self.disconnected(*end)
        self.assertIn("相同交接已保存于", self.cli(*end))
        self.cli(*self.second)
        stable = self.state_bytes()
        self.assertIn("相同交接已保存于", self.cli(*end))
        self.assertEqual(self.state_bytes(), stable)
        self.assertIn("[计数] 按报名人去重", self.cli("decisions"))

    def test_different_evidence_domains_and_files_are_independent_requests(self):
        external = self.base / "原始工程"
        (external / "work").mkdir(parents=True)
        self.cli("link", "ledger", str(external))
        for path in (self.project / "work/a.txt", self.project / "work/b.txt", external / "work/b.txt"):
            path.write_text("内容相同", encoding="utf-8")
        for kind, name in [("--evidence", "work/a.txt"), ("--evidence", "work/b.txt"), ("--repo-evidence", "work/b.txt")]:
            self.assertIn("交接已保存到", self.cli(*self.first, kind, name))
        self.assertEqual(self.note.read_text(encoding="utf-8").count("已完成　按行核对报名"), 3)
        self.cli("unlink", "ledger")
        (self.project / "work/b.txt").unlink()
        self.assertIn("相同交接已保存于", self.cli(*self.first, "--evidence", "work/b.txt"))
        self.assertIn("相同交接已保存于", self.cli(*self.first, "--repo-evidence", "work/b.txt"))
        saved = self.note.read_bytes()
        self.cli(*self.first, "--evidence", "work/c.txt", code=2)
        self.assertEqual(self.note.read_bytes(), saved)
        (self.project / "work/c.txt").write_text("现已保存", encoding="utf-8")
        self.assertIn("交接已保存到", self.cli(*self.first, "--evidence", "work/c.txt"))

    def test_hand_edits_legacy_text_and_fenced_copies_cannot_block_a_new_checkpoint(self):
        self.cli(*self.first)
        generated = self.note.read_text(encoding="utf-8").split("## 接续记录 · ", 1)[1]
        record = "## 接续记录 · " + generated
        changed = record.replace("已核验　甲甲乙共三行", "已核验　后来手工改为四行")
        plain = "\r\n".join(line for line in record.splitlines() if not line.startswith("<!--"))
        fenced = "~~~text\n" + record + "\n~~~\n"
        for label, original in (("modified", changed), ("old unmarked", plain), ("fenced sample", fenced)):
            with self.subTest(mode=label):
                content = ("\ufeff# 手写交接\n" + original).encode("utf-8")
                self.note.write_bytes(content)
                self.assertIn("交接已保存到", self.cli(*self.first))
                self.assertTrue(self.note.read_bytes().startswith(content))
                self.assertIn("相同交接已保存于", self.cli(*self.first))

    def test_second_publish_suggests_verifying_the_existing_archive(self):
        (self.project / "materials/list").write_text("甲、乙", encoding="utf-8")
        (self.project / "work/report").write_text("两人", encoding="utf-8")
        publish = ["publish", "v1", "--file", "work/report", "--source", "materials/list",
                   "--check", "核过两人", "--note", "本期名单"]
        self.assertIn("本地正式交付", self.disconnected(*publish))
        archived = self.project / "deliverables/v1"
        before = {p.name: p.read_bytes() for p in archived.iterdir()}
        failure = self.cli(*publish, code=2)
        self.assertIn("verify v1 --project ledger", failure)
        self.assertIn("成果指纹通过", self.cli("verify", "v1", "--project", "ledger"))
        self.assertEqual({p.name: p.read_bytes() for p in archived.iterdir()}, before)


if __name__ == "__main__":
    unittest.main()
