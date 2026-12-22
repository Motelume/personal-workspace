import json
from test_ws2_runtime import Sandbox
from workspace_runtime import load
from workspace_work import INBOX


class Dispatch(Sandbox):
    def test_scope_focus_and_no_delegation(self):
        def plan(title, *paths):
            args = [value for path in paths for value in ("--path", path)]
            return json.loads(self.cli("agent", "plan", title, *args, "--json"))
        pair = ["work/src/app.py", "work/tests/test_app.py"]
        data = plan("核对更改", *pair)
        self.assertEqual(set(data["roles"]), {"tester", "reviewer"})
        self.assertEqual(data["focus"]["tester"], [pair[1]])
        self.assertEqual(data["focus"]["reviewer"], [pair[0]])
        for hint in ("不用子Agent", "请勿安排助手", "不要使用子 Agent", "no sub-agents"):
            self.assertEqual([], plan(hint + "，核对测试和隐私", *pair)["roles"])
        solo = json.loads(self.cli("agent", "plan", "代码与测试", "--limit", "0", "--json"))
        self.assertEqual("独立完成", solo["complexity"])
        self.assertIn("privacy", plan("核对实现", "work/privacy.py")["roles"])
        self.assertFalse(load(self.root, "records/tasks.json"))
        out = self.cli("records", "start", "迁移接口", "--agent", "codex", "--session", "lead",
                       "--path", pair[0], "--path", pair[1])
        self.assertIn("tester", out)
        self.assertIn("reviewer", out)
        key = self.cli("records", "start", "核对更改", "--agent", "codex", "--session", "b").split()[0]
        update = self.cli("records", "plan", key, "--text", "补充范围", "--path", "work/new.py",
                          "--path", "work/tests/new.py", "--agent", "codex", "--session", "b")
        self.assertIn("tester", update)
        self.assertIn("reviewer", update)

    def test_candidate_patterns_are_local_until_confirmed(self):
        for i in range(3):
            args = ("--requirement", "本次临时安排") if i == 2 else ()
            key = self.cli("records", "start", f"复核{i}", *args).split()[0]
            self.cli("records", "check", key, "--text", "合并前先核对原始编号")
            msg = self.cli("records", "finish", key)
            self.assertEqual(i == 1, "knowledge patterns" in msg)
        results = json.loads(self.cli("knowledge", "patterns", "--project", "report", "--json"))
        self.assertEqual([2], [r["count"] for r in results])
        self.assertEqual(len(load(self.root, INBOX)), 2)
        self.cli("checkpoint", "--done", "调整", "--checked", "核对", "--next", "复算",
                 "--decision", "按新规则重新核对", "--decision-key", "口径")
        self.assertEqual([], json.loads(self.cli("knowledge", "patterns", "--project", "report", "--json")))
        self.cli("new", "other")
        self.assertEqual([], json.loads(self.cli("knowledge", "patterns", "--project", "other", "--json")))
        self.assertNotIn("原始编号", self.cli("knowledge", "recall", "原始编号", "--project", "other"))

    def test_specific_match_precedes_broad_and_respects_new_private_terms(self):
        def share(text, when):
            key = self.cli("knowledge", "suggest", text, "--source", "TASK.md", "--when", when).strip()
            self.cli("knowledge", "approve", key, "--text", text, "--when", when, "--confirm")
        share("请先做列映射", "数据导入")
        share("重新核实来源", "数据")
        share("检查版本", "git")
        self.cli("new", "other")
        out = json.loads(self.cli("knowledge", "recall", "请核对数据导入 digital", "--project", "other", "--json"))
        self.assertEqual(["请先做列映射", "重新核实来源"], [r["text"] for r in out])
        (self.data / "privacy").mkdir(exist_ok=True)
        (self.data / "privacy/terms.json").write_text(json.dumps(["列映射"]))
        self.assertNotIn("列映射", self.cli("knowledge", "recall", "数据导入", "--project", "other"))
        (self.data / "privacy/projects").mkdir()
        (self.data / "privacy/projects/report.json").write_text(json.dumps(dict(terms=["重新核实"])))
        self.assertNotIn("重新核实", self.cli("knowledge", "recall", "数据导入", "--project", "other"))
