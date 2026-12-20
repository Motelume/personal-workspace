"""Damage and edit races are created only in the disposable installation."""
import json
from test_ws2_runtime import Sandbox
from workspace_runtime import data_file, edit
from workspace_work import INBOX, TASKS, TODOS


class PrivateDiagnostics(Sandbox):
    def test_never_replace_manual_creation_during_first_transaction(self):
        target = data_file(self.root, TASKS, True)
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.assertRaisesRegex(ValueError, "编辑|创建"):
            with edit(self.root, TASKS) as rows:
                rows["local"] = {}
                target.write_bytes(b'{"manual":{}}')
        self.assertEqual(target.read_bytes(), b'{"manual":{}}')
        self.assertFalse(list(target.parent.glob(".writing-*")))

    def test_corrupt_private_files_are_reported_together_without_exposing_contents(self):
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")
        names = [TASKS, TODOS, INBOX, "backups/connections/report.json", "cache/dialogs-report.json"]
        bad = [b'{"PRIVATE_TASK":{}}', b'["PRIVATE"]', b'{"PRIVATE_INBOX":',
               b'{"clients":42}', b'{"u": false}']
        for name, content in zip(names, bad):
            target = data_file(self.root, name, True)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        output = self.cli("health", code=2)
        for name, content in zip(names, bad):
            self.assertIn(name, output)
            self.assertEqual(content, (self.data / name).read_bytes())
        self.assertNotIn("PRIVATE", output)
        self.assertNotIn("Traceback", output)
        self.cli("records", "start", "不能写入已损账本", code=2)
        self.cli("records", "list", code=2)
        self.assertEqual(bad[0], (self.data / TASKS).read_bytes())

    def test_invalid_history_and_dangling_dependency_block_writes(self):
        key = self.cli("records", "start", "起草").split()[0]
        target = self.data / TASKS
        original = json.loads(target.read_text(encoding="utf8"))
        for field, value in [("history", [None]), ("after", ["task-123456789abc"]), ("id", "task-123456789abc")]:
            row = dict(original[key], **{field: value})
            blob = json.dumps({key:row}).encode()
            target.write_bytes(blob)
            self.assertIn(TASKS, self.cli("health", code=2))
            self.assertIn(TASKS, self.cli("records", "start", "追加", code=2))
            self.assertEqual(target.read_bytes(), blob)

    def test_hook_snapshot_checks_content_not_size_or_timestamp(self):
        import os
        from unittest.mock import patch
        import workspace_runtime as runtime
        key = self.cli("records", "start", "case-AAA").split()[0]
        file = self.data / TASKS
        original = file.stat()
        raw = file.read_bytes()
        with patch.object(runtime, "read_json", wraps=runtime.read_json) as reader:
            def reads():
                return sum(call.args[0] == file for call in reader.call_args_list)
            with runtime.event_reads():
                for _ in range(3):
                    self.assertEqual("case-AAA", runtime.load(self.root, TASKS)[key]["title"])
                self.assertEqual(1, reads())
                file.write_bytes(raw.replace(b"case-AAA", b"case-BBB"))
                os.utime(file, ns=(original.st_atime_ns, original.st_mtime_ns))
                self.assertEqual("case-BBB", runtime.load(self.root, TASKS)[key]["title"])
                self.assertEqual(2, reads())
                with edit(self.root, TASKS) as rows:
                    rows[key]["title"] = "case-CCC"
                self.assertEqual("case-CCC", runtime.load(self.root, TASKS)[key]["title"])
                self.assertEqual(4, reads())
            with runtime.event_reads():
                self.assertEqual("case-CCC", runtime.load(self.root, TASKS)[key]["title"])
                self.assertEqual(5, reads())
                file.write_bytes(b"{")
                with self.assertRaises(ValueError):
                    runtime.load(self.root, TASKS)

    def test_cycles_duplicate_owners_and_closure_disagreement_never_advance(self):
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")
        a, b, c = [self.cli("records", "start", "PRIVATE" + sid, "--agent", "codex", "--session", sid,
                            "--path", f"work/{sid}").split()[0] for sid in ("a", "b", "c")]
        file = self.data / TASKS
        saved = file.read_bytes()
        for label in ("循环", "会话重复", "末条", "文件范围"):
            with self.subTest(label=label):
                rows = json.loads(saved)
                if label == "循环":
                    rows[a]["after"], rows[b]["after"], rows[c]["after"] = [b], [c], [a]
                elif label == "会话重复":
                    rows[b]["session"] = rows[a]["session"]
                elif label == "末条":
                    rows[a]["state"] = "done"
                else:
                    rows[c]["planned"] = "work/malformed"
                blob = json.dumps(rows).encode()
                file.write_bytes(blob)
                status = self.cli("health", code=2)
                self.assertIn(label, status)
                self.assertNotIn("PRIVATE", status)
                self.assertNotIn("Traceback", self.cli("sync", code=2))
                self.cli("records", "resume", b, code=2)
                self.assertIn("deny", self.event(client="codex"))
                self.assertEqual(blob, file.read_bytes())
        file.write_bytes(saved)
        self.cli("health")

    def test_long_dependency_chains_are_checked_without_recursion(self):
        import workspace_runtime as runtime
        from workspace_work import add
        rows, previous = {}, None
        for _ in range(1350):
            task = add(rows, "report", "chain", after=[previous] if previous else [])
            previous = task["id"]
        runtime.check_store(TASKS, rows, deep=True)
        rows[next(iter(rows))]["after"] = [previous]
        with self.assertRaisesRegex(ValueError, "循环"):
            runtime.check_store(TASKS, rows, deep=True)
