"""Contention, ownership and stale user decisions, in isolated installations."""
from concurrent.futures import ThreadPoolExecutor
import os
from unittest.mock import patch

from test_ws2_runtime import Sandbox
from workspace_runtime import identity, load
from workspace_work import TASKS


class ConcurrentCheckpoints(Sandbox):
    def claim(self, title):
        return self.cli("records", "start", title, "--agent", "codex", "--session", title).split()[0]

    def note(self, name, *options):
        return ("checkpoint", "--done", name, "--checked", "核实-" + name, "--next", "下一步-" + name, *options)

    def test_parallel_append_and_exact_replay(self):
        with ThreadPoolExecutor(max_workers=4) as workers:
            def save(n):
                return self.cli(*self.note("核对第" + str(n) + "项"))
            list(workers.map(save, [1, 2, 3, 4, 1, 2, 4, 3]))
        handoff = (self.p / "HANDOFF.md").read_text(encoding="utf8")
        for n in range(1, 5):
            self.assertEqual(1, handoff.count("已完成　核对第" + str(n) + "项"))
        self.assertNotIn("无法", self.cli("decisions", "report"))

    def test_concurrent_owners_all_receive_their_own_checkpoint_receipts(self):
        owners = [self.claim("第" + str(n) + "位") for n in range(3)]
        def save(entry):
            key, i = entry
            return self.cli(*self.note(key + "-" + str(i), "--record", key, "--decision-key", key,
                                       "--decision", "已核对第" + str(i) + "次"))
        with ThreadPoolExecutor(max_workers=3) as pool:
            for i in range(3):
                for reply in pool.map(save, [(key, i) for key in owners]):
                    self.assertNotIn("待核对", reply)
        rows = load(self.root, TASKS)
        note = (self.p / "HANDOFF.md").read_text(encoding="utf8")
        seen = set()
        for key in owners:
            entries = [e for e in rows[key]["history"] if e["event"] == "checkpoint"]
            self.assertEqual(3, len(entries))
            for i, entry in enumerate(entries):
                self.assertIn(key + "-" + str(i), entry["text"])
                self.assertIn(entry["receipt"], note)
                seen.add(entry["receipt"])
        self.assertEqual(9, len(seen))
        from workspace_work import INBOX
        self.assertEqual(9, len(load(self.root, INBOX)))

    def test_stale_decision_writer_rechecks_first(self):
        a, b = self.claim("A"), self.claim("B")
        base = ("--decision-key", "Count", "--decision")
        self.cli(*self.note("复核", *base, "按编号", "--record", a))
        before = (self.p / "HANDOFF.md").read_bytes()
        opts = self.note("另一份统计", *base, "按姓名", "--record", b)
        self.assertIn("约定", self.cli(*opts, code=2))
        self.assertEqual(before, (self.p / "HANDOFF.md").read_bytes())
        self.cli("records", "progress", b, "--text", "已核对人数口径变更", "--next", "重新登记")
        self.cli(*opts)
        self.assertIn("按姓名", self.cli("decisions", "report"))

    def test_implicit_session_only_attributes_current_threads_own_work(self):
        human = self.cli("records", "start", "手工梳理").split()[0]
        with patch.dict(os.environ, CODEX_THREAD_ID="first"):
            key = self.cli("records", "start", "当前任务", "--agent", "codex").split()[0]
            self.cli(*self.note("本会话成果"))
        with patch.dict(os.environ, CODEX_THREAD_ID="second"):
            self.cli(*self.note("另一路工作"))
        rows = load(self.root, TASKS)
        self.assertEqual(identity(identity("first")[:24]), rows[key]["session"])
        self.assertEqual("下一步-本会话成果", rows[key]["step"])
        self.assertEqual(1, len(rows[human]["history"]))
        self.assertNotIn("first", str(rows))
        self.assertNotIn("另一路工作", str(rows))

    def test_replay_distinguishes_task_receipt_from_unbound_checkpoint(self):
        key = self.claim("reader")
        first = self.note("结果")
        self.cli(*first)
        orphan = self.cli(*first, "--record", key)
        self.assertIn("未同步", orphan)
        self.assertIn("records progress", orphan)
        self.assertEqual(1, len(load(self.root, TASKS)[key]["history"]))
        self.cli(*first, "--record", key, "--repeat")
        handoff = self.p / "HANDOFF.md"
        saved = handoff.read_bytes()
        tasks = (self.data / TASKS).read_bytes()
        replay = self.cli(*first, "--record", key)
        self.assertNotIn("未同步", replay)
        self.assertEqual(saved, handoff.read_bytes())
        self.assertEqual(tasks, (self.data / TASKS).read_bytes())

    def test_stopped_dialog_must_review_before_an_implicit_decision_write(self):
        import json
        self.cli("connect", "report", "--client", "codex", "--skip-sessions", "--apply")
        with patch.dict(os.environ, CODEX_THREAD_ID="first"):
            key = self.cli("records", "start", "签到", "--agent", "codex").split()[0]
            self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(
                dict(cwd=str(self.p), hook_event_name="Stop", session_id="first")))
        self.assertEqual("review", load(self.root, TASKS)[key]["state"])
        with patch.dict(os.environ, CODEX_THREAD_ID="second"):
            self.cli(*self.note("确认", "--decision-key", "Count", "--decision", "仅计一次"))
        old = self.note("旧计划", "--decision-key", "Count", "--decision", "全计")
        with patch.dict(os.environ, CODEX_THREAD_ID="first"):
            before = (self.p / "HANDOFF.md").read_bytes()
            self.assertIn("records resume", self.cli(*old, code=2))
            self.cli("records", "resume", key)
            self.assertIn("约定", self.cli(*old, code=2))
            self.assertEqual(before, (self.p / "HANDOFF.md").read_bytes())
            self.cli("records", "progress", key, "--text", "已核对新约定", "--next", "修订")
            self.cli(*old)
            self.assertIn("全计", self.cli("decisions", "report"))
            self.cli("records", "pause", key)
            self.assertIn("records resume", self.cli(*self.note("暂停后"), code=2))
