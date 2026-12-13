import contextlib
import hashlib
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import ws
from workspace_bootstrap import init_workspace


class VerifyHistoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-verify-history-")
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name).resolve()
        self.root = self.base / "归档原件"
        init_workspace(ws.ENGINE, self.root)
        self.cli("new", "edits", "--workflow", "brief")
        project = self.root / "projects/edits"
        for number in (1, 2, 3):
            name = f"v{number}"
            source = f"materials/第{number}期.txt"
            draft = f"work/第{number}期.md"
            (project / source).write_text("A\n" * number, encoding="utf-8")
            (project / draft).write_text(f"收到 {number} 份", encoding="utf-8")
            self.cli("register", "--input", source)
            self.cli("checkpoint", "--done", f"核对第{number}期", "--checked", "逐项核对",
                     "--decision-key", "统计批次", "--decision", f"采用第{number}期", "--next", "保存结果")
            self.cli("publish", name, "--file", draft, "--source", source, "--note", name, "--check", "已手工复核")
        # Corruption and clock edits in the tests are confined to this disposable copy.
        self.original = self.root
        self.root = self.base / "供复核的副本"
        shutil.copytree(self.original, self.root)
        self.project = self.root / "projects/edits"
        self.releases = self.project / "deliverables"

    def cli(self, *args, code=0):
        output = StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            result = ws.main(["--root", str(self.root), *args])
        self.assertEqual(result, code, output.getvalue())
        return output.getvalue()

    @staticmethod
    def contents(folder):
        return {p.relative_to(folder): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in folder.rglob("*") if p.is_file()}

    def test_corrupt_output_and_drifted_basis_keep_the_other_version_and_its_scope(self):
        self.assertIn("均通过的版本　v3、v2、v1", self.cli("verify", "--history"))
        source = self.project / "materials/第2期.txt"
        source.write_text("重新交稿", encoding="utf-8")
        drift = self.cli("verify", "--history", code=3)
        self.assertIn("均通过的版本　v3、v1", drift)
        self.assertIn("所列依据已变化或未能核验", drift)
        self.assertIn("当前依据已变化：materials/第2期.txt", drift)
        (self.releases / "v3/第3期.md").write_text("受损副本", encoding="utf-8")
        before = self.contents(self.project)
        original = self.contents(self.original)
        history = self.cli("verify", "--history", code=2)
        self.assertIn("均通过的版本　v1", history)
        reports = history.split("交付凭据　deliverables/")
        self.assertTrue(reports[1].startswith("v3/"))
        self.assertIn("交付成果内容已变化：第3期.md", reports[1])
        self.assertTrue(reports[2].startswith("v2/"))
        self.assertIn("当前依据已变化：materials/第2期.txt", reports[2])
        self.assertTrue(reports[3].startswith("v1/"))
        self.assertIn("未列入 v1 凭据的登记材料", reports[3])
        self.assertIn("采用第1期", reports[3])
        self.assertIn("采用第3期", reports[3])
        self.assertIn("交付成果内容已变化：第3期.md", self.cli("verify", code=2))
        self.assertEqual(self.contents(self.project), before)
        self.assertEqual(self.contents(self.original), original)

    def test_unreadable_receipt_and_tied_times_do_not_hide_others(self):
        first = self.releases / "v1/manifest.json"
        first.write_bytes(b"{")
        for name, stamp in [("v2", "2026-11-25T23:10:01+08:00"), ("v3", "2026-11-25T23:10:01.986154+08:00")]:
            path = self.releases / name / "manifest.json"
            data = json.loads(path.read_bytes())
            data["created_at"] = stamp
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        report = self.cli("verify", "--history", code=2)
        self.assertIn("deliverables/v1", report)
        self.assertIn("不是完整有效", report)
        self.assertIn("暂不能确定最近正式版本", report)
        self.assertIn("交付时间记录重叠", report)
        self.assertIn("均通过的版本　v3、v2", report)
        self.assertIn("deliverables/v2/manifest.json", report)
        self.assertIn("deliverables/v3/manifest.json", report)

    def test_concurrent_decision_change_never_mixes_two_current_rules_in_one_report(self):
        import workspace_delivery

        def record(rule):
            self.cli("checkpoint", "--done", "收到编辑决定", "--checked", "签章核对",
                     "--next", "按新规汇总", "--decision-key", "统计批次", "--decision", rule)

        record("上午口径")
        check = workspace_delivery.check_version_details
        def check_then_edit(project, name, **kwargs):
            result = check(project, name, **kwargs)
            if name == "v3":
                record("下午口径")
            return result

        with (patch.object(workspace_delivery, "check_version_details", check_then_edit),
              patch.object(workspace_delivery, "read_decision_snapshot",
                           wraps=workspace_delivery.read_decision_snapshot) as reader):
            report = self.cli("verify", "--history")
        self.assertEqual(reader.call_count, 1)
        self.assertEqual(report.count("当前　上午口径"), 3)
        self.assertNotIn("下午口径", report)
        self.assertIn("核验期间项目登记或交接文件已更新", report)
        self.assertIn("指纹通过且登记材料与具名约定相符的版本　待重新核对", report)
        latest = self.cli("verify", "--history")
        self.assertEqual(latest.count("当前　下午口径"), 3)
        self.assertNotIn("核验期间项目登记或交接文件已更新", latest)

    def test_unusable_project_config_keeps_exact_target_checks_and_refuses_unverified_title(self):
        config = self.project / "project.json"
        original = json.loads(config.read_bytes())
        invalid = dict(original, title="专题编辑室", schema=99)
        for raw in (None, b"{", json.dumps(invalid, ensure_ascii=False).encode()):
            with self.subTest(raw=raw):
                if raw is None:
                    config.unlink()
                else:
                    config.write_bytes(raw)
                for target in ((), ("--project", "edits")):
                    history = self.cli("verify", "--history", *target, code=2)
                    summary = history.split("交付凭据　deliverables/", 1)[0]
                    self.assertIn("项目配置无法读取", summary)
                    self.assertEqual(summary.count("成果与所列依据指纹通过　登记材料待核"), 3)
                    self.assertIn("指纹通过且登记材料与具名约定相符的版本　无", summary)
                    self.assertIn(str(self.releases / "v1/第1期.md"), history)
                self.assertNotIn("各版本的核验结果", self.cli("verify", "--history", "--project", "专题编辑室", code=2))
                self.assertNotIn("已核验的正式成果文件", self.cli("verify", "v1", "--project", "edits", code=2))

    def test_history_uses_verified_receipt_for_summary_and_details(self):
        import workspace_delivery

        self.cli("publish", "v4", "--file", "work/第3期.md", "--registered", "--check", "全量点收", "--note", "全量汇总")
        read = workspace_delivery.read_receipt
        seen = {}
        def track(stream, filename):
            data = read(stream, filename)
            name = data["version"]
            seen[name] = seen.get(name, 0) + 1
            # First read discovers the recorded date. The second is the receipt verified.
            if name == "v4" and seen[name] == 2:
                data.pop("decision_snapshot")
            return data

        with patch.object(workspace_delivery, "read_receipt", track):
            result = self.cli("verify", "--history")
        self.assertEqual(seen, {k: 2 for k in ("v1", "v2", "v3", "v4")})
        summary, details = result.split("交付凭据　deliverables/", 1)
        row = next(line for line in summary.splitlines() if line.startswith("  v4　"))
        self.assertIn("登记材料相符，交付时具名约定待核", row)
        self.assertIn("v4 未记录交付时的具名约定", details)
        self.assertIn("指纹通过且登记材料与具名约定相符的版本　无", summary)

    def test_receipt_time_changed_between_discovery_and_check_cannot_supply_an_old_order(self):
        scan = ws.scan_versions
        def scan_then_retime(project):
            versions = scan(project)
            receipt = self.releases / "v3/manifest.json"
            data = json.loads(receipt.read_bytes())
            data["created_at"] = "2024-10-01T01:00:00+08:00"
            receipt.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            return versions

        with patch.object(ws, "scan_versions", scan_then_retime):
            result = self.cli("verify", "--history", code=2)
        self.assertIn("核验期间交付凭据或交付日期已更换", result)
        self.assertIn("均通过的版本　v2、v1", result)

    def test_linked_config_is_not_evidence_for_alias_or_registration(self):
        config = self.project / "project.json"
        external = self.base / "另一本项目登记.json"
        data = json.loads(config.read_bytes())
        data["title"] = "有歧义的编辑室"
        external.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        config.unlink()
        try:
            os.link(external, config)
        except OSError as exc:
            self.skipTest(f"cannot create a hard link here: {exc}")
        exact = self.cli("verify", "--history", "--project", "edits", code=2)
        self.assertIn("登记材料待核", exact)
        self.assertIn("成果与所列依据均通过的版本　v3、v2、v1", exact)
        self.assertNotIn("各版本的核验结果", self.cli("verify", "--history", "--project", data["title"], code=2))

    def test_invalid_dated_manifest_and_changed_work_copy_keep_separate_status(self):
        path = self.releases / "v2/manifest.json"
        data = json.loads(path.read_bytes())
        data["sources"] = []
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (self.project / "work/第1期.md").write_text("后续修改草稿", encoding="utf-8")
        result = self.cli("verify", "--history", code=2)
        self.assertIn("成果或凭据无法核验", result)
        self.assertIn("均通过的版本　v3、v1", result)
        self.assertIn("当前工作稿已变化：work/第1期.md", result)

    def test_explicit_version_and_method_copy_stay_single_version_options(self):
        for args in (("v1",), ("--method-copy", "history/方法.py")):
            with self.subTest(args=args):
                result = self.cli("verify", "--history", *args, code=2)
                self.assertIn("请单独使用 verify --history", result)
                self.assertIn("--method-copy", result)
        self.cli("new", "empty")
        self.assertIn("尚无正式版本", self.cli("verify", "--history", code=2))


if __name__ == "__main__":
    unittest.main()
