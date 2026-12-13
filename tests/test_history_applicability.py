"""Check what a fresh CLI session may infer from a historical receipt."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ENGINE = Path(__file__).resolve().parents[1]
FINGERPRINTS = "成果与所列依据均通过的版本　"
MATCHING_SCOPE = "指纹通过且登记材料与具名约定相符的版本　"


class HistoryApplicabilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-history-scope-")
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "工作区"
        self.cli("init", self.root, engine=ENGINE, cwd=base)
        self.cli("new", "征稿", "--workflow", "brief")
        self.project = self.root / "projects/征稿"
        self.draft = self.project / "work/本期名单.md"
        self.draft.write_text("按初稿与备选材料报送。", encoding="utf-8")

    def cli(self, *args, engine=None, cwd=None, expected=0):
        engine = engine or self.root
        command = [str(engine / "ws.cmd")] if os.name == "nt" else [sys.executable, str(engine / "ws.py")]
        result = subprocess.run([*command, *map(str, args)], cwd=cwd or self.root,
                                env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"),
                                capture_output=True, encoding="utf-8", timeout=30)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def publish(self, name, *sources):
        self.cli("publish", name, "--file", "work/本期名单.md", *sources, "--check", "逐页比对了原件", "--note", "本期征稿")

    def material(self, name):
        relative = "materials/" + name
        (self.project / relative).write_text(name, encoding="utf-8")
        return relative

    def matching(self, output):
        header = output.split("\n交付凭据　", 1)[0].splitlines()
        rows = [line.removeprefix(MATCHING_SCOPE) for line in header if line.startswith(MATCHING_SCOPE)]
        self.assertEqual(len(rows), 1, "\n".join(header))
        return set() if rows == ["无"] else set(rows[0].split("、"))

    def version_row(self, output, name):
        rows = [line for line in output.split("\n交付凭据　", 1)[0].splitlines() if line.startswith(f"  {name}　")]
        self.assertEqual(len(rows), 1, output)
        return rows[0]

    def test_no_registered_inputs_or_only_a_method_never_establish_material_coverage(self):
        ballot = self.material("实际收到的征稿.txt")
        (self.project / "筛选说明.md").write_text("由编辑挑选", encoding="utf-8")
        self.publish("未登记版", "--source", ballot)
        before_registration = self.cli("verify", "--history")
        self.cli("register", "--method", "筛选说明.md")
        self.publish("仅方法版", "--registered")
        after_registration = self.cli("verify", "--history")

        self.assertIn(FINGERPRINTS + "未登记版", before_registration)
        self.assertIn(FINGERPRINTS + "仅方法版、未登记版", after_registration)
        self.assertEqual(self.matching(before_registration), set())
        self.assertEqual(self.matching(after_registration), set())
        self.assertIn("另引未登记材料", self.version_row(after_registration, "未登记版"))
        self.assertIn("暂无登记材料", self.version_row(after_registration, "仅方法版"))

    def test_formally_valid_subset_and_old_new_pair_stay_distinct_from_a_revised_working_copy(self):
        old, alternative, revision = [self.material(name) for name in ("初稿.txt", "备选采访.txt", "修订稿.txt")]
        self.cli("register", "--input", old, "--input", alternative)
        self.publish("专题版", "--source", old)
        focused = self.cli("verify", "--history")
        self.cli("register", "--input", revision, "--replaces", old)
        self.publish("含历史初稿", "--source", old, "--source", revision, "--source", alternative)
        self.publish("当期版", "--registered")
        archived = self.project / "deliverables/当期版/本期名单.md"
        original = archived.read_bytes()
        self.draft.write_text("下一期另行审稿", encoding="utf-8")
        later = self.cli("verify", "--history")

        self.assertIn(FINGERPRINTS + "专题版", focused)
        self.assertIn("未列入部分现行登记材料", self.version_row(focused, "专题版"))
        self.assertIn("是否影响本次任务", focused)
        self.assertEqual(self.matching(focused), set())
        self.assertEqual(self.matching(later), {"当期版"})
        self.assertIn("引用已替换材料", self.version_row(later, "含历史初稿"))
        self.assertIn("当前工作稿已变化：work/本期名单.md", later)
        self.assertEqual(archived.read_bytes(), original)

    def test_unknown_decisions_and_a_receipt_with_only_a_date_cannot_become_matching_versions(self):
        ballot = self.material("终校名单.txt")
        self.cli("register", "--input", ballot)
        self.cli("checkpoint", "--done", "定下规则", "--checked", "已核对", "--decision-key", "征稿",
                 "--decision", "仅采用校方签字稿", "--next", "交付本期名单")
        self.publish("旧版", "--registered")
        self.publish("新版", "--registered")
        releases = self.project / "deliverables"
        receipt = releases / "旧版/manifest.json"
        data = json.loads(receipt.read_bytes())
        del data["decision_snapshot"]
        receipt.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        folder = releases / "仅日期"
        folder.mkdir()
        (folder / "manifest.json").write_text('{"created_at":"2099-01-01T00:00:00+08:00"}', encoding="utf-8")
        old_snapshot_missing = self.cli("verify", "--history", expected=2)
        (self.project / "HANDOFF.md").write_bytes(b"\xff\xff")
        unreadable = self.cli("verify", "--history", expected=2)

        self.assertEqual(self.matching(old_snapshot_missing), {"新版"})
        self.assertIn("交付时具名约定待核", self.version_row(old_snapshot_missing, "旧版"))
        self.assertEqual(self.matching(unreadable), set())
        self.assertIn("当前具名约定待核", self.version_row(unreadable, "新版"))
        self.assertIn("成果或凭据无法核验", self.version_row(unreadable, "仅日期"))
        self.assertIn(FINGERPRINTS + "新版、旧版", unreadable)


if __name__ == "__main__":
    unittest.main()
