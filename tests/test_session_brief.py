"""Codex SessionStart supplies a bounded, evidence-checked brief."""
from test_ws2_runtime import Sandbox
from workspace_runtime import identity
import json


class SessionBrief(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")
        self.file = self.p / "work/notice"
        self.file.write_text("draft")
        self.cli("checkpoint", "--done", "已定周五", "--checked", "核验日程", "--next", "通知到场者",
                 "--decision-key", "时间", "--decision", "周五晚", "--evidence", "work/notice", "--fingerprint")

    def boot(self, sid="reader", source="startup"):
        payload = dict(cwd=str(self.p), session_id=sid, source=source, hook_event_name="SessionStart")
        result = self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))
        return json.loads(result)["hookSpecificOutput"]["additionalContext"]

    def test_compact_and_resume_do_not_acknowledge_unseen_project_changes(self):
        self.boot()
        payload = dict(cwd=str(self.p), session_id="reader", hook_event_name="UserPromptSubmit")
        for source in ("compact", "resume"):
            self.cli("checkpoint", "--done", "新交接" + source, "--checked", "已核对", "--next", "重看新资料")
            self.assertRegex(self.boot(source=source), r"项目资料[^。\n]*已更新。勿沿用旧计划")
            result = self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))
            self.assertNotIn("已更新。勿沿用旧计划", str(json.loads(result)))

    def test_long_workspace_path_reserves_space_for_other_dialogs(self):
        import ws
        from workspace_bootstrap import init_workspace
        self.root = self.base.joinpath(*["个人空间" * 32] * 9, "workspace")
        self.root.parent.mkdir(parents=True)
        init_workspace(ws.ENGINE, self.root)
        # Windows limits the process working directory even when long file paths work.
        def invoke(*args, stdin=""):
            return self.cli("--root", str(self.root), *args, cwd=self.base, stdin=stdin)
        invoke("new", "report", "--goal", "整理读书会")
        repo = self.base / "short"
        repo.mkdir()
        invoke("link", "linked", str(repo), "--workflow", "code")
        invoke("connect", "linked", "--client", "codex", "--apply", "--skip-sessions")
        invoke("records", "start", "同步检查", "--project", "linked", "--agent", "codex", "--session", "writer")
        payload = dict(cwd=str(repo), session_id="reader", source="startup", hook_event_name="SessionStart")
        result = invoke("hook", "codex", "linked", stdin=json.dumps(payload))
        text = json.loads(result)["hookSpecificOutput"]["additionalContext"]
        self.assertLessEqual(len(text), 2200)
        for item in ("AGENTS.md", "resume linked --here --smart", "同步检查", "--session " + identity("reader")[:24]):
            self.assertIn(item, text)

    def test_short_budget_preserves_risk_and_retries_complete_summary(self):
        from workspace_sync import updates
        key = self.cli("records", "start", "长任务" * 30, "--agent", "codex", "--session", "writer",
                       "--requirement", "仅限" * 48, "--path", "work/notice").split()[0]
        self.cli("records", "progress", key, "--text", "同事进展" * 20, "--next", "尚需核对")
        self.file.write_text("unexpected")
        self.assertFalse(updates(self.root, "report", "other", "SessionStart", budget=0))
        self.assertFalse((self.data / "cache/dialogs-report.json").exists())
        short = updates(self.root, "report", "other", "SessionStart", budget=500)
        self.assertIn("待核", short)
        self.assertLessEqual(len(short), 500)
        full = updates(self.root, "report", "other", "UserPromptSubmit")
        self.assertIn("同事进展", full)
        self.assertIn("交接后检测到文件变化", full)
        self.assertFalse(updates(self.root, "report", "other", "UserPromptSubmit"))

    def test_auto_context_is_small_current_and_independent_of_default(self):
        self.cli("new", "another", "--goal", "UNRELATED")
        start = self.boot()
        for text in ("已定周五", "通知到场者", "周五晚", "resume report --here --smart"):
            self.assertIn(text, start)
        self.assertNotIn("UNRELATED", start)
        self.assertLess(len(start), 720)
        self.file.write_text("changed")
        drift = self.boot()
        self.assertNotIn("通知到场者", drift)
        self.assertIn("核对", drift)

    def test_long_plan_never_loses_its_last_constraint(self):
        action = "归档" * 90 + "，只能在临时目录进行"
        self.cli("checkpoint", "--done", "已核实", "--checked", "已确认", "--next", action)
        self.assertNotIn("归档", self.boot())
        self.assertIn(action, self.cli("resume", "--smart"))

    def test_compact_resume_only_carries_own_executable_step_if_safe(self):
        key = self.cli("records", "start", "检查消息", "--agent", "codex", "--session",
                       identity("mine")[:24], "--path", "work/notice").split()[0]
        self.cli("records", "progress", key, "--text", "已联系前三位", "--next", "核对第 4 位")
        for source in ("compact", "resume"):
            text = self.boot("mine", source)
            for expected in (key, "已联系前三位", "核对第 4 位"):
                self.assertIn(expected, text)
            self.assertNotIn("通知到场者", text)
        self.file.write_text("changed")
        text = self.boot("mine", "compact")
        self.assertNotIn("核对第 4 位", text)
        self.assertIn("核对", text)

    def test_many_large_tasks_do_not_lose_undelivered_changes(self):
        expected = set()
        for i in range(8):
            label = "未交" + str(i)
            expected.add(label)
            self.cli("records", "start", label + "详情"*80, "--agent", "codex", "--session", label)
        start = self.boot()
        self.assertLessEqual(len(start), 2200)
        self.assertIn("sync", start)
        for _ in range(10):
            payload = dict(cwd=str(self.p), session_id="reader", hook_event_name="UserPromptSubmit")
            text = json.loads(self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload)))
            if not text:
                break
            start += text["hookSpecificOutput"]["additionalContext"]
        for label in expected:
            self.assertEqual(1, start.count(label))

    def test_task_constraint_survives_compaction_but_never_outlives_task(self):
        key = self.cli("records", "start", "准备测试", "--agent", "codex", "--session", identity("mine")[:24],
                       "--requirement", "仅本轮使用匿名名单").split()[0]
        self.assertIn("仅本轮使用匿名名单", self.boot("mine", "compact"))
        self.assertIn("仅本轮使用匿名名单", self.cli("resume", "--smart"))
        self.cli("records", "progress", key, "--text", "开始复查", "--clear-requirement")
        self.assertNotIn("匿名名单", self.boot("mine", "resume"))
        self.cli("records", "progress", key, "--text", "已核对", "--requirement", "本次只查空值")
        self.assertIn("本次只查空值", self.cli("sync"))
        self.cli("records", "check", key, "--text", "核对通过")
        self.cli("records", "finish", key)
        for text in (self.boot(), self.cli("sync"), self.cli("knowledge", "inbox"), self.cli("records", "show", key)):
            self.assertNotIn("只查空值", text)

    def test_only_confirmed_short_preferences_automatically_surface(self):
        def suggest(text, *options):
            return self.cli("knowledge", "suggest", text, "--source", "TASK.md", "--kind", "preference",
                            *options).strip()
        key = suggest("默认先列待确认项")
        self.assertNotIn("默认先列待确认项", self.boot())
        self.cli("knowledge", "keep", key, "--confirm")
        self.assertIn("默认先列待确认项", self.boot())
        conditional = suggest("条件满足才打印", "--when", "打印")
        self.cli("knowledge", "keep", conditional, "--confirm")
        self.assertNotIn("条件满足才打印", self.boot())
        self.cli("knowledge", "retire", key, "--confirm")
        self.assertNotIn("默认先列待确认项", self.boot())

    def test_long_qualified_actions_and_decisions_are_never_delivered_in_part(self):
        decision = "正式发布" + "先核对" * 34 + "，仅作演示，不对外发布"
        plan = "执行迁移" + "重复检查" * 92 + "，只限隔离目录"
        self.cli("checkpoint", "--done", "已计划", "--checked", "已核对", "--next", "阅读约定",
                 "--decision-key", "范围", "--decision", decision)
        self.assertIn(decision, self.cli("decisions", "report"))
        key = self.cli("records", "start", "复核", "--agent", "codex", "--session", identity("mine")[:24]).split()[0]
        self.cli("records", "progress", key, "--text", "整理资料", "--next", plan)
        for source in ("compact", "resume"):
            text = self.boot("mine", source)
            self.assertNotIn("正式发布", text)
            self.assertIn("decisions report", text)
            self.assertNotIn("执行迁移", text)
            self.assertIn("records show " + key, text)
        for text in (self.boot("peer"), self.cli("sync", "report")):
            self.assertNotIn("执行迁移", text)
            self.assertIn("records show", text)
        self.assertIn(plan, self.cli("records", "show", key))

    def test_untracked_evidence_change_blocks_prior_step_on_compact(self):
        key = self.cli("records", "start", "确认通知", "--agent", "codex", "--session", identity("mine")[:24]).split()[0]
        self.cli("records", "progress", key, "--text", "完成核查", "--next", "执行原通知")
        self.assertIn("执行原通知", self.boot("mine", "resume"))
        self.file.write_text("changed")
        text = self.boot("mine", "compact")
        self.assertNotIn("执行原通知", text)
        self.assertIn("依据", text)
        for peer in (self.boot("peer"), self.cli("sync", "report"), self.cli("records", "show", key)):
            self.assertNotIn("执行原通知", peer)

    def test_preferences_retracted_when_resuming_after_tool_and_retirement(self):
        key = self.cli("knowledge", "suggest", "优先确认旧名单", "--source", "TASK.md", "--kind", "preference").strip()
        self.cli("knowledge", "keep", key, "--confirm")
        self.assertIn("优先确认旧名单", self.boot())
        payload = dict(cwd=str(self.p), session_id="reader", hook_event_name="PreToolUse",
                       tool_name="Bash", tool_input={"command": "git status"})
        self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))
        self.cli("knowledge", "retire", key, "--confirm")
        text = self.boot("reader", "compact")
        self.assertNotIn("优先确认旧名单", text)
        self.assertIn("先前提示的记忆", text)
        self.assertNotIn("先前提示的记忆", self.boot("reader", "resume"))

    def test_start_and_plan_do_not_survive_replaced_decision(self):
        for i, op in enumerate(("start", "plan")):
            sid = f"mine-{op}"
            step = "按旧名单周五发送" + str(i)
            key = self.cli("records", "start", "确认时间", "--agent", "codex", "--session", identity(sid)[:24],
                           *(("--next", step) if op == "start" else ())).split()[0]
            if op == "plan":
                self.cli("records", "plan", key, "--text", "形成初案", "--next", step)
            self.assertIn(step, self.cli("sync", "report"))
            self.cli("checkpoint", "--done", "已调整", "--checked", "核对过", "--next", "等确认",
                     "--decision-key", "时间", "--decision", "周六" + str(i))
            for text in (self.boot(sid, "compact"), self.boot("peer"), self.cli("sync", "report"),
                         self.cli("records", "show", key)):
                self.assertNotIn(step, text)
                self.assertIn("核对", text)
            self.cli("records", "pause", key)
