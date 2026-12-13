"""Exercise published decision scope with the public CLI in isolated workspaces."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class DecisionScopeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="ws-decision-scope-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.root = base / "workspace"
        self.cli("init", self.root, engine=ROOT, cwd=base)

    def cli(self, *args, engine=None, cwd=None, expected_code=0):
        engine = engine or self.root
        if os.name == "nt":
            command = [str(engine / "ws.cmd")]
        else:
            command = [sys.executable, "-X", "utf8", "-B", str(engine / "ws.py")]
        result = subprocess.run(
            [*command, *map(str, args)], cwd=cwd or self.root,
            env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"),
            capture_output=True, encoding="utf-8", timeout=30,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected_code, output)
        return output

    def project_with_input(self, name, workflow, material, draft):
        self.cli("new", name, "--workflow", workflow)
        project = self.root / "projects" / name
        (project / "materials/input.txt").write_text(material, encoding="utf-8")
        (project / "work/result.txt").write_text(draft, encoding="utf-8")
        return project

    def checkpoint(self, *decision):
        self.cli("checkpoint", "--done", "核对本次约定", "--checked", "已对照原件",
                 "--next", "按当前口径复核工作稿", *decision)

    def publish(self, version, *basis):
        self.cli("publish", version, "--file", "work/result.txt", *basis,
                 "--check", "结果已对照原件", "--note", "保存本次汇总")

    def test_replaced_counting_rule_with_identical_registered_input(self):
        project = self.project_with_input("tickets", "analysis", "A\nA\nB\n", "3\n")
        self.cli("register", "--input", "materials/input.txt")
        first = "每一行各计一单"
        revised = "同一编号只计一单"
        self.checkpoint("--decision-key", "计数", "--decision", first)
        self.publish("v1", "--registered")
        archive = project / "deliverables/v1"
        sealed = {p.name: p.read_bytes() for p in archive.iterdir()}
        self.checkpoint("--decision-key", "计数", "--decision", revised)
        for action in [("verify", "v1"), ("resume",)]:
            with self.subTest(action=action):
                report = self.cli(*action)
                self.assertIn(first, report)
                self.assertIn(revised, report)
        self.assertEqual(json.loads(sealed["manifest.json"])["decision_snapshot"], {"计数": first})
        records = (project / "materials/input.txt").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(set(records)), 2)
        (project / "work/result.txt").write_text("2\n", encoding="utf-8")
        self.publish("v2", "--registered")
        self.assertNotIn(first, self.cli("verify", "v2"))
        self.assertIn(first, self.cli("verify", "v1"))
        self.assertEqual({p.name: p.read_bytes() for p in archive.iterdir()}, sealed)

    def test_new_and_retired_editorial_rules_without_registered_materials(self):
        project = self.project_with_input("book-club", "brief", "散文\n随笔\n", "散文\n")
        self.publish("v1", "--source", "materials/input.txt")
        empty = (project / "deliverables/v1/manifest.json").read_bytes()
        self.assertEqual(json.loads(empty)["decision_snapshot"], {})
        old = "每期只选一种体裁"
        new = "按报名人数选择篇目"
        self.checkpoint("--decision-key", "体裁", "--decision", old)
        self.assertIn(old, self.cli("verify", "v1"))
        self.publish("v2", "--source", "materials/input.txt")
        self.checkpoint("--retire-decision", "体裁", "--decision", "本季改版")
        self.checkpoint("--decision-key", "选题", "--decision", new)
        for action in [("verify", "v2"), ("resume",)]:
            with self.subTest(action=action):
                report = self.cli(*action)
                self.assertIn(old, report)
                self.assertIn(new, report)
        self.assertEqual((project / "deliverables/v1/manifest.json").read_bytes(), empty)

    def test_legacy_manifest_does_not_infer_a_decision_from_later_handoffs(self):
        project = self.project_with_input("archive", "brief", "初校\n", "提要\n")
        old = "先采用编校意见"
        new = "采用作者签字意见"
        self.checkpoint("--decision-key", "定稿", "--decision", old)
        self.publish("v1", "--source", "materials/input.txt")
        path = project / "deliverables/v1/manifest.json"
        legacy = json.loads(path.read_bytes())
        legacy.pop("decision_snapshot", None)
        path.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
        saved = path.read_bytes()
        self.checkpoint("--decision-key", "定稿", "--decision", new)
        for action in [("verify", "v1"), ("resume",)]:
            with self.subTest(action=action):
                report = self.cli(*action)
                self.assertIn("未记录交付时的具名约定", report)
                self.assertNotIn(old, report)
        self.assertEqual(path.read_bytes(), saved)

    def test_unreadable_decision_field_still_verifies_files(self):
        project = self.project_with_input("count", "analysis", "A\n", "1\n")
        self.checkpoint("--decision-key", "计数", "--decision", "逐行核计")
        self.publish("v1", "--source", "materials/input.txt")
        handoff = project / "HANDOFF.md"
        with handoff.open("a", encoding="utf-8") as out:
            out.write("\n具名约定 [计数] 缺少约定所用的全角分隔符\n")
        report = self.cli("verify", "v1")
        self.assertIn("无法确定当前具名约定", report)
        self.assertIn("成果指纹通过", report)
        self.assertIn("当前依据与交付时相符：1/1", report)
        self.assertIn("无法确定当前具名约定", self.cli("resume"))

    def test_invalid_decision_snapshot_is_not_a_legacy_receipt(self):
        project = self.project_with_input("editions", "brief", "草样\n", "选篇\n")
        self.publish("v1", "--source", "materials/input.txt")
        path = project / "deliverables/v1/manifest.json"
        bad = json.loads(path.read_bytes())
        bad["decision_snapshot"] = ["无效约定正文"]
        path.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
        self.assertIn("具名约定格式无效", self.cli("verify", "v1", expected_code=2))
        resumed = self.cli("resume")
        self.assertIn("v1 的凭据无法用于比较", resumed)
        self.assertNotIn("未记录交付时的具名约定", resumed)
        self.assertNotIn("无效约定正文", resumed)


if __name__ == "__main__":
    unittest.main()
