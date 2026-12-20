"""Exercise the full memory lifecycle in installed, disposable workspaces."""
import json
import os

from test_ws2_runtime import Sandbox
from workspace_runtime import load, save
from workspace_work import INBOX, TASKS


class Memory(Sandbox):
    def suggest(self, text="按主题分列", *extra):
        return self.cli("knowledge", "suggest", text, "--source", "TASK.md", *extra).strip()

    def recall(self, *extra):
        return json.loads(self.cli("knowledge", "recall", *extra, "--json"))

    def review(self, op, key, *args, code=0):
        return self.cli("knowledge", op, key, "--confirm", *args, code=code)

    def test_private_local_and_public_scopes(self):
        key = self.suggest("仅本项目口径", "--kind", "preference", "--topic", "私有名称", "--checked", "私有核验")
        self.assertEqual([], self.recall())
        self.cli("knowledge", "keep", key, code=2)
        self.review("keep", key)
        self.assertIn("仅本项目口径", self.cli("resume", "--smart"))
        self.assertIn("仅本项目口径", self.cli("context", "--task", "拟定通知"))
        self.cli("new", "second", "--workflow", "code")
        self.assertEqual([], self.recall("--project", "second"))
        self.review("approve", key, "--project", "second", "--text", "不允许", code=2)
        self.review("approve", key, code=2)
        self.review("approve", key, "--text", "联系 test@example.org", code=2)
        self.review("approve", key, "--text", "表格优先", "--topic", r"\\nas\个人资料\名单.xlsx", code=2)
        self.review("approve", key, "--text", "表格优先")
        result = self.recall("--project", "second")
        self.assertEqual("表格优先", result[0]["text"])
        public = (self.root / "knowledge" / (key + ".json")).read_text(encoding="utf8")
        for secret in ("仅本项目口径", "私有名称", "私有核验", "TASK.md", "report"):
            self.assertNotIn(secret, public + str(result))
        self.review("retire", key)
        self.assertEqual([], self.recall("--project", "second"))
        self.assertNotIn("表格优先", (self.root / "knowledge" / (key + ".json")).read_text(encoding="utf8"))

    def test_same_size_source_change_replaces_rejected_or_retired_candidates(self):
        key = self.suggest()
        self.assertEqual(key, self.suggest())
        self.cli("knowledge", "reject", key)
        current = self.suggest()
        self.assertNotEqual(key, current)
        self.review("keep", current)
        new = self.suggest("按时间分列")
        self.review("keep", new, "--replaces", current)
        self.assertEqual([new], [r["id"] for r in self.recall()])
        self.assertNotEqual(current, self.suggest())
        p = self.p / "TASK.md"
        stat = p.stat()
        p.write_bytes(b"x" * stat.st_size)
        os.utime(p, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        self.assertFalse(self.recall())
        self.assertIn("依据已变化", self.cli("knowledge", "audit"))
        self.review("approve", new, "--text", "改写不能复活", code=2)

    def test_review_filters_and_failed_publish_leave_no_public_copy(self):
        key = self.suggest()
        path = self.root / "knowledge" / (key + ".json")
        for option, arg in (("--until", "2001-01-01"), ("--checked", "   "), ("--until", "2031W011")):
            self.review("approve", key, "--text", "公开方法", option, arg, code=2)
            self.assertFalse(path.exists())
        self.review("keep", key, "--when", "汇总,统计", "--until", "2099-01-01")
        self.assertFalse(self.recall())
        self.assertTrue(self.recall("汇总报表"))
        self.review("approve", key, "--text", "公开方法", code=2)
        self.review("approve", key, "--text", "公开方法", "--when", "验证", "--workflow", "code")
        self.assertFalse(self.recall("验证"))
        self.assertIn("共享适用 验证", self.cli("knowledge", "show", key))
        self.cli("new", "second", "--workflow", "code")
        self.assertTrue(self.recall("独立验证"))
        self.assertFalse(self.recall("汇总"))
        items = load(self.root, INBOX)
        items[key]["until"] = "2001-01-01"
        save(self.data / INBOX, items)
        self.assertFalse(self.recall("验证"))
        self.assertIn("有效期已过", self.cli("knowledge", "audit"))

    def test_shared_copy_tamper_or_legacy_without_anchor_never_recalled(self):
        key = self.suggest()
        self.review("approve", key, "--text", "公开方法")
        path = self.root / "knowledge" / (key + ".json")
        original = load(self.root, INBOX)
        legacy = load(self.root, INBOX)
        del legacy[key]["published"]
        save(self.data / INBOX, legacy)
        self.assertFalse(self.recall())
        save(self.data / INBOX, original)
        path.write_text('{"state":"approved","text":"错误方法","topic":"例"}', encoding="utf8")
        self.assertFalse(self.recall())
        self.assertNotIn("错误方法", self.cli("knowledge", "list"))
        self.review("retire", key)
        self.assertIn("错误方法", path.read_text(encoding="utf8"))

    def test_named_decision_survives_unrelated_append_only(self):
        def checkpoint(*extra):
            self.cli("checkpoint", "--done", "完成", "--checked", "按原表重算", "--next", "检查数据", *extra)
        checkpoint("--decision-key", "人数", "--decision", "按行计数")
        key = self.cli("knowledge", "inbox").split()[0]
        self.review("keep", key)
        checkpoint()
        self.assertEqual("按行计数", self.recall()[0]["text"])
        checkpoint("--decision-key", "人数", "--decision", "去重计数")
        self.assertFalse(self.recall())
        self.assertIn("已替换", self.cli("knowledge", "audit"))
        self.assertNotIn("按行计数", self.cli("resume", "--smart"))
        self.assertIn("去重计数", self.cli("knowledge", "inbox"))

    def test_automatic_method_and_failure_provenance_survives_archive(self):
        key = self.cli("records", "start", "复查名单").split()[0]
        self.cli("records", "check", key, "--text", "人工复算")
        self.cli("records", "finish", key, "--lesson", "先去重", "--failure", "忽略了跨行重复")
        self.assertFalse(self.recall())
        for kind in ("method", "failure"):
            output = self.cli("knowledge", "inbox", "--kind", kind)
            self.assertIn(key, output)
            self.assertIn("人工复算", output)
            self.review("keep", output.split()[0])
        self.cli("records", "archive", key)
        self.assertEqual(2, len(self.recall()))
        records = load(self.root, TASKS)
        records[key]["title"] = "另一个任务"
        save(self.data / TASKS, records)
        self.assertFalse(self.recall())

    def test_project_facts_drop_after_file_edit_while_methods_still_apply(self):
        file = self.p / "work/amount"
        file.write_text("39")
        key = self.cli("records", "start", "人数", "--agent", "codex", "--session", "reader",
                       "--path", "work/amount").split()[0]
        self.cli("records", "check", key, "--text", "当前共 39 人")
        self.cli("records", "finish", key)
        item = self.cli("knowledge", "inbox", "--kind", "project").split()[0]
        self.review("keep", item)
        self.assertEqual("当前共 39 人", self.recall()[0]["text"])
        file.write_text("42")
        self.assertEqual([], self.recall())

    def test_interrupted_approval_only_retries_identical_sanitized_copy(self):
        key = self.suggest()
        path = self.root / "knowledge" / (key + ".json")
        save(path, dict(state="approved", topic="通用", time="2026-01-01", text="公开内容"))
        self.assertFalse(self.recall())
        self.review("approve", key, "--text", "修改过的内容", code=2)
        self.review("approve", key, "--text", "公开内容")
        self.assertEqual("公开内容", self.recall()[0]["text"])

    def test_private_backup_recovers_scope_and_provenance(self):
        import re
        key = self.suggest("个人排版偏好", "--kind", "preference")
        self.review("keep", key)
        second = self.suggest("适用说明")
        self.review("approve", second, "--text", "共享说明")
        backup = self.cli("maintenance", "backup", "--apply")
        dest = self.base / "restored"
        self.cli("maintenance", "restore", re.search("backup-[a-f0-9]{12}", backup)[0], "--dest", dest, "--apply")
        self.root = dest
        self.assertEqual({key, second}, {r["id"] for r in self.recall()})
        self.assertIn("TASK.md", self.cli("knowledge", "show", key))

    def test_project_cwd_can_only_see_approved_shared_text(self):
        token = self.suggest("PRIVATE_TEXT", "--topic", "PRIVATE_TOPIC", "--checked", "PRIVATE_CHECK")
        self.review("approve", token, "--text", "通用步骤", "--topic", "方法")
        pending = self.suggest("PRIVATE_PENDING")
        task = self.cli("records", "start", "PRIVATE_TASK").split()[0]
        self.cli("new", "second")
        repo = self.base / "代码 2"
        repo.mkdir()
        self.cli("link", "second", repo)
        for cwd in (repo, self.root / "projects/second"):
            shown = self.cli("knowledge", "show", token, cwd=cwd)
            self.assertIn("通用步骤", shown)
            for text in (shown, self.cli("knowledge", "inbox", cwd=cwd), self.cli("knowledge", "audit", cwd=cwd),
                         self.cli("records", "list", cwd=cwd)):
                self.assertNotIn("PRIVATE_", text)
            self.cli("records", "show", task, cwd=cwd, code=2)
            self.cli("knowledge", "retire", token, "--confirm", cwd=cwd, code=2)
            self.cli("knowledge", "reject", pending, cwd=cwd, code=2)
        self.assertIn("PRIVATE_TEXT", self.cli("knowledge", "show", token))
        self.assertIn("PRIVATE_PENDING", self.cli("knowledge", "inbox"))

    def test_task_fact_cannot_revive_a_replaced_decision(self):
        key = self.cli("records", "start", "签到结论").split()[0]
        note = ("checkpoint", "--done", "按行汇总为 39 人", "--checked", "核算", "--next", "确认")
        self.cli(*note, "--decision-key", "人数", "--decision", "按行", "--record", key)
        self.cli("records", "finish", key)
        item = next(k for k, v in load(self.root, INBOX).items() if v.get("task") == key)
        self.review("keep", item)
        self.cli("checkpoint", "--done", "编辑文案", "--checked", "已看", "--next", "通知")
        self.assertIn("39 人", str(self.recall()))
        self.cli(*note, "--decision-key", "人数", "--decision", "按编号去重")
        self.assertEqual([], self.recall())

    def test_no_stale_task_fact_if_input_changes_between_check_and_finish(self):
        source = self.p / "materials/n"
        source.write_text("39")
        self.cli("register", "--input", "materials/n")
        key = self.cli("records", "start", "签到结论").split()[0]
        self.cli("records", "check", key, "--text", "39 人")
        source.write_text("22")
        self.cli("records", "finish", key)
        item = next(k for k, v in load(self.root, INBOX).items() if v.get("task") == key)
        self.review("keep", item, code=2)
        self.assertNotIn("39 人", str(self.recall()))

    def test_task_fact_requires_checkpoint_evidence_and_verifiable_receipt(self):
        for linked in (False, True):
            with self.subTest(linked=linked):
                if linked:
                    repo = self.base / "原资料"
                    repo.mkdir()
                    self.cli("link", "report", repo)
                else:
                    repo = self.p
                (repo / "work").mkdir(exist_ok=True)
                source = repo / "work/count.txt"
                source.write_bytes(b"39")
                key = self.cli("records", "start", "依据" + str(linked)).split()[0]
                claim = "结果39_" + str(linked)
                self.cli("checkpoint", "--done", claim, "--checked", "按表", "--next", "发送",
                         "--repo-evidence" if linked else "--evidence", "work/count.txt",
                         "--fingerprint", "--record", key)
                self.cli("records", "finish", key)
                item = next(k for k, v in load(self.root, INBOX).items() if v.get("task") == key)
                self.review("keep", item)
                self.assertIn(claim, str(self.recall()))
                source.write_bytes(b"29")
                self.cli("verify", "--handoff", code=3)
                self.cli("checkpoint", "--done", "排版" + str(linked), "--checked", "已看", "--next", "复核")
                self.assertNotIn(claim, str(self.recall()))
                source.write_bytes(b"39")
                self.assertIn(claim, str(self.recall()))
                handoff = self.p / "HANDOFF.md"
                raw = handoff.read_bytes()
                handoff.write_bytes(raw.replace(claim.encode(), b"withdrawn"))
                self.assertNotIn(claim, str(self.recall()))
                handoff.write_bytes(raw)

    def test_scoped_non_session_tasks_check_files_on_finish_and_recall(self):
        for op in ("check", "checkpoint"):
            source = self.p / ("work/count-" + op)
            source.write_bytes(b"39")
            key = self.cli("records", "start", "统计" + op, "--agent", "codex", "--path", "work/" + source.name).split()[0]
            def confirm():
                if op == "check":
                    self.cli("records", "check", key, "--text", "当前共 39 人")
                else:
                    self.cli("checkpoint", "--record", key, "--done", "当前共 39 人", "--checked", "已验证",
                             "--next", "确认" + op)
            confirm()
            source.write_bytes(b"22")
            self.cli("records", "finish", key, code=2)
            source.write_bytes(b"39")
            self.cli("records", "finish", key)
            item = next(k for k, v in load(self.root, INBOX).items() if v.get("task") == key)
            self.review("keep", item)
            self.assertIn("39 人", str(self.recall()))
            source.write_bytes(b"22")
            self.assertNotIn("39 人", str(self.recall()))

    def test_codex_cannot_close_or_deliver_using_obsolete_check(self):
        key = self.cli("records", "start", "签到数据", "--agent", "codex", "--session", "reader").split()[0]
        source = self.p / "materials/source.txt"
        source.write_bytes(b"39")
        (self.p / "work/result.txt").write_bytes(b"39")
        self.cli("register", "--input", "materials/source.txt")
        self.cli("records", "check", key, "--text", "得 39")
        source.write_bytes(b"22")
        self.cli("records", "finish", key, code=2)
        self.cli("publish", "old", "--record", key, "--registered", "--file", "work/result.txt",
                 "--check", "见任务", "--note", "签到", code=2)
        self.assertFalse((self.p / "deliverables/old").exists())
        (self.p / "work/result.txt").write_bytes(b"22")
        self.cli("checkpoint", "--record", key, "--done", "更新人数", "--checked", "复算 22",
                 "--next", "交付", "--evidence", "work/result.txt", "--fingerprint")
        (self.p / "work/result.txt").write_bytes(b"23")
        self.cli("records", "finish", key, code=2)
        self.cli("records", "check", key, "--text", "核实编号并更正")
        self.cli("records", "finish", key)

    def test_explicit_verify_attaches_exact_handoff_without_confusing_completion(self):
        file = self.p / "work/test"
        file.write_bytes(b"one")
        key = self.cli("records", "start", "核对", "--agent", "codex", "--session", "A").split()[0]
        opts = ("checkpoint", "--done", "列出数字", "--checked", "已看", "--next", "读表",
                "--evidence", "work/test", "--fingerprint")
        self.cli(*opts)
        verify = ("verify", "--handoff", "--record", key)
        self.cli(*verify)
        self.assertIn("未同步", self.cli(*opts, "--record", key))
        file.write_bytes(b"two")
        self.cli("records", "finish", key, code=2)
        self.cli(*opts, "--repeat")
        self.cli(*verify)
        self.cli("records", "finish", key)
        item = next(k for k, v in load(self.root, INBOX).items() if v.get("task") == key)
        self.review("keep", item)
        self.assertTrue(self.recall())
        file.write_bytes(b"xyz")
        self.assertFalse(self.recall())

    def test_damaged_stamped_conclusion_does_not_pass_verify_handoff(self):
        (self.p / "work/test").write_bytes(b"one")
        self.cli("checkpoint", "--done", "先别发送", "--checked", "已看", "--next", "核对",
                 "--evidence", "work/test", "--fingerprint")
        note = self.p / "HANDOFF.md"
        note.write_bytes(note.read_bytes().replace("先别发送".encode(), "直接发送".encode()))
        text = self.cli("verify", "--handoff", code=2)
        self.assertNotIn("指纹相符", text)
        self.assertIn("交接", text)
