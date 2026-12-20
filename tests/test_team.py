"""Real CLI transitions for host-led review in isolated applications."""
import json
import os
import re
from unittest.mock import patch

from test_ws2_runtime import Sandbox
from workspace_runtime import identity, load, save
from workspace_work import TASKS


class Team(Sandbox):
    def setUp(self):
        super().setUp()
        self.file = self.p / "work/a.txt"
        self.file.write_text("abc")
        (self.p / "work/b.txt").write_text("def")
        self.lead = identity("A")[:24]
        self.helper = identity("B")[:24]

    def task(self, *paths):
        result = self.cli("records", "start", "实现代码并测试", "--agent", "codex",
                          "--session", self.lead, "--path", "work/a.txt", *paths)
        self.assertIn("agent plan", result)
        self.key = result.split()[0]

    def agent(self, *args, code=0):
        output = self.cli("agent", *args, "--task", self.key, "--json", code=code)
        return json.loads(output) if code == 0 else output

    def plan(self, *extra, limit=1):
        return self.agent("plan", "--apply", "--limit", str(limit), *extra)["jobs"]

    def start(self, job, who=None, code=0):
        return self.agent("start", job["id"], "--session", who or self.helper, code=code)

    def report(self, job, who=None, result="pass", *extra, code=0):
        return self.agent("report", job["id"], "--session", who or self.helper, "--text", "检查记录",
                          "--result", result, *extra, code=code)

    def check(self):
        self.cli("records", "check", self.key, "--text", "独立复算")

    def accept(self, code=0):
        return self.agent("accept", "--text", "主验证完成", "--confirm", code=code)

    def test_preview_has_no_side_effects_and_budget_is_enforced(self):
        for goal, count in (("修复拼写", 0), ("核对材料", 1), ("核对材料并发布", 2)):
            result = json.loads(self.cli("agent", "plan", goal, "--json"))
            self.assertEqual(count, len(result["roles"]))
        self.assertFalse(load(self.root, TASKS))
        self.task()
        self.assertFalse(self.agent("plan", "--limit", "0", "--apply")["roles"])
        self.assertEqual(["privacy", "delivery"], self.agent("plan", "检查脱敏并交付")["roles"])
        self.agent("plan", "--apply", "--path", "../outside", code=2)
        self.agent("plan", "--apply", "--minutes", "0", code=2)
        self.cli("records", "start", "其他", "--agent", "codex", "--session", "other", "--path", "work/b.txt")
        self.agent("plan", "--apply", "--path", "work/b.txt", code=2)
        self.assertNotIn("team", load(self.root, TASKS)[self.key])

    def test_two_independent_reports_and_late_lead_check(self):
        self.task("--path", "work/b.txt")
        first, second = self.plan(limit=2)
        self.start(first, self.lead, code=2)
        self.start(first)
        self.start(second, code=2)
        self.start(second, "other")
        with patch.dict(os.environ, CODEX_THREAD_ID="B"):
            self.agent("progress", first["id"], "--session", self.helper, "--text", "已查第一项")
        self.assertIn("已查第一项", self.cli("sync", "report"))
        self.check()
        self.report(first, code=2)
        self.report(first, None, "pass", "--path", "work/x.txt", code=2)
        with patch.dict(os.environ, CODEX_THREAD_ID="A"):
            self.report(first, None, "pass", "--path", "work/a.txt", code=2)
            self.report(first, None, "pass", "--path", "work/a.txt", "--confirm")
        self.report(first, code=2)
        self.assertIn("复核中", self.cli("sync", "report"))
        self.report(second, "other", "pass", "--path", "work/b.txt")
        self.accept(code=2)
        self.check()
        self.cli("records", "finish", self.key, code=2)
        self.assertIn("验收", self.accept()["status"])
        self.cli("records", "finish", self.key)
        self.assertNotIn(self.helper, self.cli("agent", "board", "--task", self.key, "--json"))
        self.assertIn("主验证完成", self.cli("knowledge", "inbox"))

    def test_changed_scope_replan_and_prevent_helper_takeover(self):
        self.task()
        job, = self.plan()
        self.start(job)
        token = re.search(r"--seen (\w+)", self.cli("records", "show", self.key))[1]
        self.cli("records", "recover", self.key, "--agent", "codex", "--session", self.helper,
                 "--project", "report", "--confirm-stopped", "--text", "核实现场", "--seen", token, code=2)
        self.file.unlink()
        self.report(job, None, "pass", "--path", "work/a.txt", code=2)
        self.report(job, None, "blocked")
        self.agent("plan", "--apply", code=2)
        new, = self.plan("--confirm", "--text", "原助手已停止，文件改名", "--replace-paths", "--path", "work/b.txt")
        self.assertEqual(["work/b.txt"], self.agent("board")["paths"])
        self.cli("records", "start", "旧助手写入", "--session", self.helper, "--agent", "codex", code=2)
        self.start(new)
        self.report(new, None, "pass", "--path", "work/b.txt")
        self.check()
        self.accept()
        self.cli("records", "finish", self.key)
        self.assertIn("检查记录", self.cli("knowledge", "inbox", "--kind", "failure"))
        self.assertIn("原助手已停止", str(self.agent("board")["previous"]))

    def test_pause_timeout_and_content_change_invalidate_reports(self):
        self.task()
        job, = self.plan()
        self.start(job)
        self.cli("records", "pause", self.key)
        self.cli("records", "resume", self.key)
        self.report(job, None, "fail", code=2)
        args = ("--confirm", "--text", "旧轮停止")
        job, = self.plan(*args)
        self.start(job)
        rows = load(self.root, TASKS)
        rows[self.key]["team"]["expires"] = "2000-01-01"
        save(self.data / TASKS, rows)
        self.report(job, None, "pass", "--path", "work/a.txt", code=2)
        self.assertIn("超时", self.agent("board")["status"])
        job, = self.plan(*args)
        self.start(job)
        self.report(job, None, "pass", "--path", "work/a.txt")
        self.check()
        self.accept()
        self.file.write_text("xyz")
        self.cli("records", "finish", self.key, code=2)
        self.assertIn("需重新核对", self.agent("board")["status"])

    def test_publish_guard_cannot_be_evaded_by_different_task_or_case(self):
        (self.p / "materials/in").write_text("ok")
        self.cli("register", "--input", "materials/in")
        self.task()
        job, = self.plan()
        self.start(job)
        other = self.cli("records", "start", "其他任务").split()[0]
        def publish(file, key, code):
            return self.cli("publish", "v1", "--file", file, "--registered", "--check", "已核对",
                            "--note", "交付", "--record", key, code=code)
        publish("work/A.txt" if os.name == "nt" else "work/a.txt", other, 2)
        publish("work/a.txt", self.key, 2)
        self.report(job, None, "pass", "--path", "work/a.txt")
        self.check()
        self.accept()
        publish("work/b.txt", self.key, 2)
        publish("work/a.txt", self.key, 0)

    def test_delegate_and_team_do_not_mix(self):
        self.task()
        main = self.cli("agent", "lease", "codex", "--session", self.lead, "--task", self.key).split()[0]
        self.plan()
        self.cli("agent", "delegate", "codex", "--session", self.helper, "--task", self.key,
                 "--role", "reviewer", "--parent", main, code=2)

    def test_shell_test_is_allowed_before_verification_but_invalidates_a_prior_check(self):
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")
        self.task()
        job, = self.plan()
        self.start(job)
        self.report(job, None, "pass", "--path", "work/a.txt")
        def shell():
            payload = dict(session_id="A", cwd=str(self.p), hook_event_name="PreToolUse", tool_name="Bash",
                           tool_input={"command": "py -m unittest"})
            self.assertNotIn("deny", self.cli("hook", "codex", "report", stdin=json.dumps(payload)))
        shell()
        self.check()
        shell()
        self.accept(code=2)
        self.check()
        self.accept()
        shell()
        self.cli("records", "finish", self.key, code=2)

    def test_coverage_cannot_skip_a_file(self):
        self.task("--path", "work/b.txt")
        job, = self.plan()
        self.start(job)
        self.report(job, None, "pass", "--path", "work/a.txt")
        self.assertIn("未覆盖", self.cli("records", "check", self.key, "--text", "先核对", code=2))
        self.accept(code=2)

    def test_linked_project_cannot_publish_a_different_copy(self):
        repo = self.base / "repo"
        repo.mkdir()
        target = repo / "result.txt"
        target.write_text("approved")
        self.cli("link", "report", repo)
        (self.p / "materials/in").write_text("ok")
        self.cli("register", "--input", "materials/in", "--project", "report")
        self.key = self.cli("records", "start", "代码测试", "--agent", "codex", "--session", self.lead,
                            "--project", "report", "--path", "result.txt").split()[0]
        job, = self.plan()
        self.start(job)
        other = self.cli("records", "start", "另一任务", "--project", "report").split()[0]
        self.file.write_bytes(target.read_bytes())
        for extra in ((), ("--record", other)):
            msg = self.cli("publish", "v1", "--file", "work/a.txt", "--project", "report",
                           "--registered", "--note", "发布", "--check", "复核", *extra, code=2)
            self.assertIn("指定对应复核任务", msg)
        self.file.write_text("unreviewed")
        self.report(job, None, "pass", "--path", "result.txt")
        self.check()
        self.accept()
        args = ("publish", "v1", "--file", "work/a.txt", "--project", "report", "--registered",
                "--note", "发布", "--record", self.key, "--check", "复核")
        self.assertIn("内容不一致", self.cli(*args, code=2))
        self.file.write_bytes(target.read_bytes())
        self.cli(*args)

    def accepted_report(self):
        (self.p / "materials/raw").write_text("10")
        (self.p / "work/rules.py").write_text("round()")
        self.cli("register", "--input", "materials/raw", "--method", "work/rules.py")
        self.task()
        job, = self.plan()
        self.start(job)
        self.report(job, None, "pass", "--path", "work/a.txt")
        self.check()
        self.accept()

    def test_approved_output_not_relabelled_with_a_replacement_input(self):
        self.accepted_report()
        (self.p / "materials/revised").write_text("20")
        self.cli("register", "--input", "materials/revised", "--replaces", "materials/raw")
        self.cli("publish", "v1", "--file", "work/a.txt", "--registered", "--check", "复核",
                 "--note", "交付", "--record", self.key, code=2)
        self.assertFalse((self.p / "deliverables/v1").exists())
        self.assertIn("需重新核对", self.agent("board")["status"])

    def test_ordinary_handoff_ok_new_decision_or_changed_method_blocks_closure(self):
        self.accepted_report()
        note = ("checkpoint", "--done", "更新说明", "--checked", "核实", "--next", "交回")
        self.cli(*note)
        self.assertNotIn("需重新核对", self.agent("board")["status"])
        method = self.p / "work/rules.py"
        method.write_text("floor()")
        self.cli("records", "finish", self.key, code=2)
        method.write_text("round()")
        self.cli(*note, "--decision-key", "count", "--decision", "去除重复项")
        self.cli("records", "finish", self.key, code=2)

    def test_explicit_sources_must_match_reviewed_scope(self):
        self.accepted_report()
        (self.p / "materials/new").write_text("20")
        args = ("publish", "v1", "--file", "work/a.txt", "--check", "核实", "--note", "交付",
                "--record", self.key, "--source", "work/rules.py", "--source")
        self.cli(*args, "materials/new", code=2)
        self.cli(*args, "materials/raw")

    def test_ninth_target_is_reviewed_even_without_manual_paths(self):
        self.cli("connect", "report", "--client", "codex", "--skip-sessions", "--apply")
        self.task()
        files = ["work/a.txt"] + [f"work/卷{n}.txt" for n in range(1, 9)]
        payload = dict(cwd=str(self.p), session_id="A", hook_event_name="PreToolUse",
                       tool_name="apply_patch", tool_input={"command": "*** Begin Patch\n" +
                       "".join(f"*** Update File: {name}\n@@\n-x\n+y\n" for name in files) + "*** End Patch"})
        self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))
        for name in files:
            (self.p / name).write_bytes(b"y")
        self.assertIn(files[-1], load(self.root, TASKS)[self.key]["extra_files"])
        job, = self.plan()
        self.assertCountEqual(files, self.agent("board")["paths"])
        self.start(job)
        opts = [word for name in files[:-1] for word in ("--path", name)]
        self.report(job, None, "pass", *opts)
        self.assertIn("未覆盖", self.cli("records", "check", self.key, "--text", "主检查", code=2))
        self.accept(code=2)
        revised, = self.plan("--confirm", "--text", "已核实原助手结束，补最后一份")
        self.start(revised)
        self.report(revised, None, "pass", *opts, "--path", files[-1])
        self.check()
        self.assertIn("验收", self.accept()["status"])
