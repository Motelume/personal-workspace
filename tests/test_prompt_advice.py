"""Only relevant, confirmed facts and local skill names. No prompt retention."""
import json
from test_ws2_runtime import Sandbox


class PromptAdvice(Sandbox):
    def setUp(self):
        super().setUp()
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")
        self.path = self.home / ".codex/skills/layout-design"
        self.path.mkdir(parents=True)
        self.manifest = self.path / "SKILL.md"
        self.text = "---\nname: layout-design\ndescription: 海报设计与文档排版\n---\nPRIVATE_SKILL_BODY"
        self.manifest.write_text(self.text, encoding="utf8")

    def test_prompt_skips_repeated_failure_only_on_same_version(self):
        prompt = "请设计海报，调整排版。"
        self.assertIn("layout-design", self.ask(prompt))
        for result in ("failed", "failed", "unverified"):
            self.cli("skill", "use", "layout-design", "--project", "report", "--result", result)
        self.assertNotIn("layout-design", self.ask(prompt, "again"))
        self.manifest.write_text(self.text + " changed", encoding="utf8")
        self.assertIn("layout-design", self.ask(prompt, "third"))

    def ask(self, prompt, sid="reader"):
        payload = dict(cwd=str(self.p), session_id=sid, hook_event_name="UserPromptSubmit", prompt=prompt)
        out = self.cli("hook", "codex", "report", cwd=self.p, stdin=json.dumps(payload))
        return json.loads(out).get("hookSpecificOutput", {}).get("additionalContext", "")

    def test_new_install_is_discovered_without_storing_query_or_opening_its_package(self):
        self.assertFalse(self.ask("继续这个项目"))
        self.assertFalse(self.ask("目前进度怎么样？"))
        secret = "本轮内部代号_71751"
        prompt = "请设计海报，调整排版。" + secret
        first = self.ask(prompt)
        self.assertIn("layout-design", first)
        self.assertNotIn("PRIVATE_SKILL_BODY", first)
        self.assertNotIn(secret, first)
        self.assertFalse(self.ask(prompt))
        self.assertIn("layout-design", self.ask(prompt, "second"))
        self.assertLess(len(first), 200)
        for path in self.data.rglob("*.json"):
            text = path.read_text(encoding="utf8")
            self.assertNotIn(secret, text)
            self.assertNotIn("PRIVATE_SKILL_BODY", text)
        self.assertFalse((self.data / "records/tasks.json").exists())
        self.assertEqual([], list((self.data / "cache").glob("skill-scan-*")))
        self.manifest.write_text(self.text.replace("name:", "disable-model-invocation: true\nname:"), encoding="utf8")
        self.assertNotIn("layout-design", self.ask(prompt, "third"))
        self.manifest.unlink()
        self.assertNotIn("layout-design", self.ask(prompt, "fourth"))

    def test_scoped_knowledge_revalidated_roles_only_for_complex_work(self):
        item = self.cli("knowledge", "suggest", "对照原始编号后再统计", "--source", "TASK.md",
                        "--kind", "method", "--when", "去重").strip()
        prompt = "请核对去重统计，检查测试代码和脱敏结果"
        self.assertNotIn("原始编号", self.ask(prompt, "unapproved"))
        self.cli("knowledge", "keep", item, "--confirm")
        self.assertNotIn("原始编号", self.ask("请核对出席人数"))
        msg = self.ask(prompt)
        self.assertIn("原始编号", msg)
        self.assertIn("privacy", msg)
        self.assertIn("tester", msg)
        self.assertNotIn("agent start", msg)
        self.assertLessEqual(len(msg), 200)
        (self.p / "TASK.md").write_text("换了一类任务", encoding="utf8")
        self.assertNotIn("原始编号", self.ask(prompt, "late"))
        self.assertFalse(self.ask("不要使用任何技能或委派助手，只回答思路", "none"))

    def test_high_risk_without_explicit_request_for_review(self):
        self.assertIn("只读复核", self.ask("请实现跨模块迁移与回滚"))
        self.assertNotIn("只读复核", self.ask("请实现跨模块迁移与回滚，独立完成", "solo"))

    def test_announcement_has_priority_over_advice(self):
        self.ask("继续这个项目")
        self.cli("checkpoint", "--done", "核对", "--checked", "已验", "--next", "落实")
        prompt = "请设计海报，调整排版"
        message = self.ask(prompt)
        self.assertIn("项目资料已更新", message)
        self.assertNotIn("layout-design", message)
        self.assertIn("layout-design", self.ask(prompt))

    def test_explicit_opt_out_and_inherit_apply_to_automatic_advice(self):
        prompt = "请设计海报，调整排版，检查测试代码"
        self.cli("profile", "report", "--clear", "skills", "--clear", "roles")
        self.assertFalse(self.ask(prompt, "off"))
        self.cli("profile", "report", "--inherit", "roles")
        roles = self.ask(prompt, "roles")
        self.assertIn("tester", roles)
        self.assertNotIn("layout-design", roles)
        self.cli("profile", "report", "--inherit", "skills", "--clear", "roles")
        skill = self.ask(prompt, "skills")
        self.assertIn("layout-design", skill)
        self.assertNotIn("tester", skill)
        self.assertNotIn("agent plan", self.cli("records", "start", "检查测试代码", "--agent", "codex",
                                               "--session", "off"))

    def test_respect_explicit_negation_and_local_path_identity(self):
        for i, msg in enumerate(("请勿使用任何技能，帮我设计海报和排版",
                                 "请不使用子 Agent，检查测试代码",
                                 "Please do not use skills to design a layout",
                                 "Do not delegate. Please test and review code")):
            self.assertFalse(self.ask(msg, "no" + str(i)), msg)
        folder = self.root / "workflows"
        folder.mkdir(exist_ok=True)
        (folder / "weekly.md").write_text("local")
        catalog = dict(schema=1, skills={"layout-design":dict(path="workflows/weekly.md", description="本地文档")})
        (self.root / "capabilities.json").write_text(json.dumps(catalog), encoding="utf8")
        self.cli("profile", "report", "--skill", "layout-design")
        self.assertNotIn("layout-design", self.ask("请帮我设计"))

    def test_withdrawal_reaches_only_readers_who_received_memory(self):
        def save():
            item = self.cli("knowledge", "suggest", "对照原始编号后再统计", "--source", "TASK.md",
                            "--kind", "method", "--when", "去重").strip()
            self.cli("knowledge", "keep", item, "--confirm")
            return item
        key = save()
        prompt = "请核对去重统计"
        self.assertIn("原始编号", self.ask(prompt))
        self.assertFalse(self.ask("继续", "other"))
        self.cli("knowledge", "retire", key, "--confirm")
        self.assertFalse(self.ask("继续", "other"))
        msg = self.ask("继续")
        self.assertIn("先前提示的记忆", msg)
        self.assertNotIn("原始编号", msg)
        self.assertFalse(self.ask("继续"))
        save()
        self.assertIn("原始编号", self.ask(prompt))
        (self.p / "TASK.md").write_text("新来源", encoding="utf8")
        self.assertIn("先前提示的记忆", self.ask("核对进展"))
        self.assertNotIn("原始编号", self.ask(prompt))
        self.assertNotIn("原始编号", (self.data / "cache/dialogs-report.json").read_text(encoding="utf8"))
