"""Count authoritative reads, avoid clock-dependent performance assertions."""
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch

from test_ws2_runtime import Sandbox
import workspace_runtime as runtime
from workspace_memory import end_hash, recall
from workspace_resume import collect
from workspace_work import TASKS, INBOX, add, record, agenda


class ReadBudget(Sandbox):
    def setUp(self):
        super().setUp()
        ledger, inbox = {}, {}
        for n in range(100):
            task = add(ledger, "report", "会议 " + str(n))
            record(task, "check", "已验")
            record(task, "finish", "完成", "done")
            inbox[f"idea-{n:012x}"] = dict(project="report", state="local", topic="会议", text=str(n),
                kind="preference" if n == 0 else "method", time=task["updated"],
                source=task["id"], task=task["id"], hash=end_hash(task))
        self.ledger = ledger
        runtime.save(runtime.data_file(self.root, TASKS, True), ledger)
        runtime.save(runtime.data_file(self.root, INBOX, True), inbox)

    def count(self, operation):
        original = runtime.read_json
        reads = []
        def read(path, *args, **kwargs):
            if path.name == "tasks.json":
                reads.append(path)
            return original(path, *args, **kwargs)
        with patch.object(runtime, "read_json", read):
            value = operation()
        self.assertEqual(1, len(reads))
        return value

    def test_one_ledger_read_for_recall_or_resume_and_filter_before_limit(self):
        self.assertEqual(6, len(self.count(lambda: collect(self.root, self.p))["memories"]))
        self.assertEqual(6, len(self.count(lambda: recall(self.root, self.p, "会议"))))
        self.assertEqual(1, len(self.count(lambda: recall(self.root, self.p, only_kind="preference"))))
        for task in self.ledger.values():
            task["title"] += " changed"
        runtime.save(self.data / TASKS, self.ledger)
        self.assertFalse(self.count(lambda: recall(self.root, self.p)))

    def test_agenda_shares_reads_but_refuses_a_concurrent_mutation(self):
        self.cli("new", "second")
        with redirect_stdout(StringIO()):
            self.count(lambda: agenda(self.root))
        def change(*args, **kwargs):
            result = collect(*args, **kwargs)
            runtime.save(self.data / TASKS, {})
            return result
        with patch("workspace_resume.collect", side_effect=change):
            with self.assertRaisesRegex(ValueError, "任务记录已变化"):
                agenda(self.root)
