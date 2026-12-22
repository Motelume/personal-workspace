"""Rehearse local skill management in a fresh workspace with fake host installations."""
import json
import os
from unittest.mock import patch

from test_ws2_runtime import Sandbox
from workspace_runtime import load
import workspace_skills as skills


class SkillIndex(Sandbox):
    def skill(self, *args, **kw):
        return self.cli("skill", *args, "--home", self.home, **kw)

    def listing(self, *args):
        return json.loads(self.skill("list", *args, "--json"))

    def install(self, name, description="design a document layout", relative=None, body="Example"):
        folder = self.home / (relative or ".codex/skills/" + name)
        folder.mkdir(parents=True, exist_ok=True)
        (folder/"SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}", encoding="utf8")
        return folder

    def test_group_pins_complete_package_and_audit_is_read_only(self):
        folder = self.install("layout")
        script = folder / "extra.py"
        script.write_text("first")
        self.skill("group", "paper", "--include", "layout", "--apply")
        self.assertIn("layout", self.skill("select", "排版", "--group", "paper"))
        script.write_text("other")
        self.assertIn("无匹配", self.skill("select", "排版", "--group", "paper"))
        data = self.data / "records/skills.json"
        before = data.read_bytes()
        self.assertIn("组合版本待核对", self.skill("audit", "--project", "report"))
        self.assertEqual(before, data.read_bytes())

    def test_repeated_negative_evidence_survives_unverified_use(self):
        self.install("layout")
        for result in ("failed", "failed", "unverified"):
            self.skill("use", "layout", "--result", result, "--project", "report")
        self.assertIn("无匹配", self.skill("select", "排版", "--project", "report"))
        self.assertIn("连续未通过", self.skill("select", "layout", "--project", "report"))
        self.assertIn("连续未通过", self.skill("audit", "--project", "report"))
        self.cli("new", "other")
        self.assertIn("layout", self.skill("select", "排版", "--project", "other"))
        self.skill("use", "layout", "--result", "verified", "--project", "report")
        self.assertIn("同版上次通过", self.skill("select", "排版", "--project", "report"))

    def test_incremental_refresh_policy_and_independent_home(self):
        folder = self.install("layout")
        script = folder / "script.py"
        script.write_text("old")
        first = self.listing()
        self.assertEqual(len(first["changes"]["新增"]), 1)
        after = self.listing()
        self.assertEqual(after["reused"], 1)
        self.assertFalse(any(after["changes"].values()))
        script.write_text("longer")
        self.assertTrue(self.listing()["changes"]["变化"])
        self.assertIn("layout", self.skill("select", "排版"))
        policy = folder/"agents/openai.yaml"
        policy.parent.mkdir()
        policy.write_text("allow_implicit_invocation: false")
        self.assertIn("无匹配", self.skill("select", "排版"))
        self.assertIn("仅显式", self.skill("select", "layout"))
        policy.unlink()
        self.assertIn("layout", self.skill("select", "排版"))
        alt = self.base/"alt"
        alt.mkdir()
        self.assertEqual(0, json.loads(self.cli("skill", "list", "--home", alt, "--json"))["entries"])
        self.assertFalse(any(self.listing()["changes"].values()))
        (folder/"SKILL.md").unlink()
        self.assertEqual(1, len(self.listing()["changes"]["不再可见"]))

    def test_subskills_plugins_and_ambiguous_references(self):
        self.install("layout")
        self.install("style-type", relative=".codex/skills/layout/subskills/type")
        self.install("example", relative=".codex/skills/layout/node_modules/tool")
        for version in [1, 2]:
            self.install("layout", relative=f".codex/plugins/cache/store/x/{version}/skills/layout")
        self.install("builtin", relative=".codex/skills/.system/builtin")
        before = self.listing()
        self.assertEqual(5, before["entries"])
        self.assertEqual(1, len([r for r in before["skills"] if r["key"] == "style-type"]))
        entries = [r["entry"] for r in before["skills"] if r["key"] == "layout"]
        self.assertEqual(3, len(set(entries)))
        self.assertIn("多个入口", self.skill("group", "design", "--include", "layout", code=2))
        self.skill("group", "design", "--include", entries[-1], "--apply")
        self.assertIn(entries[-1], self.skill("group", "design"))
        self.assertIn(entries[-1], self.skill("select", "排版", "--group", "design"))
        self.assertIn("多来源同名", self.skill("similar"))
        self.assertFalse((self.root / "skills/layout").exists())

    def test_topics_similarity_history_and_group_preview(self):
        self.install("test-python", "run python regression tests quickly with pytest")
        self.install("check-python", "run python regression tests quickly with pytest")
        self.install("check-more", "run python regression tests quickly with pytest locally")
        self.install("paper", "audit a paper, review visual inspection and check source code")
        self.install("frontend-layout")
        self.assertIn("说明与正文重复", self.skill("similar"))
        self.assertIn("用途相近", self.skill("similar"))
        self.assertIn("frontend-layout", self.skill("select", "优化前端界面"))
        self.assertNotIn("paper", self.skill("select", "优化前端界面"))
        self.assertEqual(3, self.listing("--category", "测试")["matched"])
        args = ("group", "dev", "--include", "test-python", "--include", "check-python")
        self.assertIn("仅预览", self.skill(*args))
        self.assertFalse(load(self.root, skills.INDEX).get("groups"))
        self.skill(*args, "--apply")
        self.skill("use", "test-python", "--result", "verified", "--project", "report")
        self.assertIn("report×1", self.skill("usage", "test-python"))
        result = self.skill("select", "回归测试", "--group", "dev", "--project", "report")
        self.assertTrue(result.startswith("test-python "))
        self.assertIn("同版上次通过", result)
        self.assertNotIn("check-more", result)
        self.skill("use", "test-python", "--result", "failed")
        self.assertIn("未通过 1", self.skill("usage", "--project", "report"))
        self.skill("group", "dev", "--remove", "--apply")
        self.assertIn("尚无组合", self.skill("group"))
        self.assertTrue((self.home / ".codex/skills/test-python/SKILL.md").exists())

    def test_cache_never_authorizes_overwrite_or_restoration(self):
        folder = self.install("check")
        target = folder / "test.py"
        target.write_bytes(b"abc")
        self.skill("adopt", "check", "--apply")
        self.listing()
        before = target.stat()
        target.write_bytes(b"def")
        os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
        self.assertIn("独立修改", self.skill("doctor", code=2))
        self.skill("sync", "check", "--apply", code=2)
        self.assertEqual(b"def", target.read_bytes())
        cache, = (self.data/"cache").glob("skill-scan-*.json")
        cache.write_text("{")
        self.assertEqual(0, self.listing()["reused"])
        self.assertFalse(self.listing("--full")["reused"])

    def test_recovery_points_precede_replacement(self):
        src = self.install("check")
        self.skill("adopt", "check", "--apply")
        initial = (src/"SKILL.md").read_bytes()
        self.install("check", body="version 2")
        state = load(self.root, skills.INDEX)
        from argparse import Namespace
        args = Namespace(op="update", apply=True)
        with patch.object(skills, "swap", side_effect=OSError("temporary failure")):
            with self.assertRaises(OSError):
                skills.change(self.root, args, state, self.home, "check", src)
        self.assertEqual(2, len(load(self.root, skills.INDEX)["skills"]["check"]["versions"]))
        self.assertEqual(initial, (self.root/"skills/check/SKILL.md").read_bytes())

    def test_disable_propagates_to_nested_copy_not_unrelated_plugin(self):
        self.install("design")
        self.install("style-type", relative=".codex/skills/design/subskills/type")
        self.skill("adopt", "design", "--apply")
        self.install("design", relative=".codex/plugins/cache/store/other/1/skills/design")
        self.skill("disable", "design")
        result = self.listing()["skills"]
        self.assertEqual(4, sum("停用" in r["mark"] for r in result))
        self.assertIn("无匹配", self.skill("select", "style-type"))
        self.assertIn("缓存可见", self.skill("select", "design"))
        self.skill("use", "design", code=2)


    def test_stricter_master_and_plugin_parent_survive_group_selection(self):
        self.install("layout")
        self.skill("adopt", "layout", "--apply")
        main = self.root / "skills/layout/SKILL.md"
        main.write_text(main.read_text(encoding="utf8").replace("name: layout",
                        "name: layout\ndisable-model-invocation: True # explicit"), encoding="utf8")
        self.skill("update", "layout", "--apply")
        self.assertIn("无匹配", self.skill("select", "排版"))
        self.assertIn("仅显式", self.skill("select", "layout"))
        self.assertNotIn(".codex", self.skill("select", "layout"))
        folder = self.install("plugin", relative=".codex/plugins/cache/x/p/1/skills/plugin")
        (folder / "agents").mkdir()
        (folder / "agents/openai.yaml").write_text("policy:\n  allow_implicit_invocation: False # manual")
        self.install("style", relative=".codex/plugins/cache/x/p/1/skills/plugin/subskills/tools")
        self.skill("group", "appearance", "--include", "style", "--apply")
        self.assertIn("无匹配", self.skill("select", "排版", "--group", "appearance"))
        self.assertIn("仅显式", self.skill("select", "style", "--group", "appearance"))

    def test_same_name_external_use_requires_specific_entry(self):
        self.install("note")
        self.skill("adopt", "note", "--apply")
        self.install("note", relative=".codex/plugins/cache/x/p/1/skills/note")
        self.assertIn("多个入口", self.skill("use", "note", code=2))
        plugin, = (r for r in self.listing()["skills"] if r["category"] == "插件目录")
        self.skill("use", plugin["entry"], "--result", "verified")
        state = load(self.root, skills.INDEX)
        self.assertEqual([], state["skills"]["note"].get("usage", []))
        self.assertEqual(1, len(state["external_usage"][plugin["entry"]]["usage"]))

    def test_recommendations_and_similarity_never_consume_pending_changes(self):
        def scan():
            return json.loads(self.skill("scan", "--json"))["changes"]
        scan()
        path = self.install("layout") / "SKILL.md"
        self.skill("select", "排版")
        self.assertTrue(scan()["新增"])
        path.write_text(path.read_text(encoding="utf8") + "123", encoding="utf8")
        self.skill("similar")
        self.assertTrue(scan()["变化"])
        path.unlink()
        self.skill("select", "排版")
        self.assertTrue(scan()["不再可见"])
        self.assertFalse(any(scan().values()))

    def test_fast_advice_skips_unmanaged_payloads_but_checks_policies_and_versions(self):
        folder = self.install("layout")
        with patch.object(skills, "files", side_effect=AssertionError("walked the bundled dependencies")):
            rows = list(skills.inventory(self.root, self.home, {}, fast=True))
        self.assertEqual(rows[0]["key"], "layout")
        self.assertFalse(rows[0]["hash"])
        self.skill("adopt", "layout", "--apply")
        (folder / "body").write_bytes(b"changed")
        offered = self.skill("select", "排版")
        self.assertIn(str(self.root / "skills/layout"), offered)
        self.assertNotIn(str(folder), offered)

    def test_client_inventory_host_availability_and_ambiguous_plugin_versions(self):
        self.install("layout")
        self.install("elsewhere", relative=".claude/skills/elsewhere")
        for version in (1, 2):
            self.install("layout", relative=f".codex/plugins/cache/x/ui/{version}/skills/layout")
        entries = self.listing()["skills"]
        local, = (r for r in entries if r["category"] == "codex")
        self.assertTrue(local["installed"])
        self.assertIsNone(local["available"])
        self.assertFalse(local["library"])
        self.assertNotIn("elsewhere", self.skill("select", "排版"))
        self.assertIn("elsewhere", self.skill("select", "排版", "--client", "claude"))
        options = ("--available", "ui:layout", "--available", "layout")
        result = self.listing(*options)
        self.assertEqual([local["entry"]], [r["entry"] for r in result["skills"] if r["available"]])
        plugin = next(r for r in entries if r["category"] == "插件目录")
        self.assertIsNone(plugin["installed"])
        specific = self.skill("select", "排版", "--available", plugin["entry"])
        self.assertIn(plugin["entry"], specific)
        self.assertNotIn(local["entry"], specific)
        self.assertIsNone(self.listing()["skills"][0]["available"])

    def test_profile_host_alias_only_matches_intended_client_entry(self):
        self.install("regular")
        self.install("template", relative=".codex/plugins/cache/x/ui/1/skills/template")
        self.install("template", relative=".claude/plugins/cache/x/ui/1/skills/template")
        catalog = dict(schema=1, skills={"ui-alias":dict(host_skill="ui:template", description="首选排版")})
        (self.root / "capabilities.json").write_text(json.dumps(catalog), encoding="utf8")
        self.cli("profile", "report", "--skill", "ui-alias")
        self.cli("new", "second")
        answer = self.skill("select", "排版", cwd=self.p)
        self.assertTrue(answer.startswith("template "), answer)
        self.assertIn("项目配置", answer)
        self.assertNotIn(".claude", answer)
        self.assertNotIn("template", self.skill("select", "排版", "--project", "second"))
        self.assertNotIn("template", self.skill("select", "测试", cwd=self.p))

    def test_same_version_feedback_and_bound_use(self):
        self.install("layout")
        self.skill("adopt", "layout", "--apply")
        row, = (r for r in self.listing()["skills"] if r["category"] == "codex")
        self.assertTrue(row["library"])
        task = self.cli("records", "start", "排版验收").split()[0]
        args = ("use", row["entry"], "--result", "verified", "--evidence-task", task)
        self.skill(*args, "--version", row["version"], code=2)
        self.cli("records", "check", task, "--text", "核验样式通过")
        self.cli("records", "finish", task)
        self.skill(*args, "--version", "000000000000", code=2)
        self.skill(*args, "--version", row["version"])
        self.assertIn("同版上次通过", self.skill("select", "排版", "--project", "report"))
        self.cli("new", "another")
        self.skill(*args, "--version", row["version"], "--project", "another", code=2)
        self.assertNotIn("同版上次通过", self.skill("select", "排版", "--project", "another"))
        self.assertIn("任务可追溯 1", self.skill("usage", row["entry"]))
        from workspace_runtime import save
        from workspace_work import TASKS
        tasks = load(self.root, TASKS)
        tasks[task]["title"] = "later change"
        save(self.data / TASKS, tasks)
        self.assertNotIn("同版上次通过", self.skill("select", "排版", "--project", "report"))

    def test_host_filter_preserves_only_identical_managed_recommendations(self):
        self.install("a-layout")
        z = self.install("z-layout")
        self.skill("adopt", "z-layout", "--apply")
        self.cli("profile", "report", "--skill", "z-layout")
        self.skill("use", "z-layout", "--project", "report", "--result", "verified")
        args = ("select", "排版", "--project", "report", "--available", "a-layout", "--available", "z-layout")
        filtered = self.skill(*args)
        self.assertTrue(filtered.startswith("z-layout "), filtered)
        self.assertIn("项目配置", filtered)
        self.assertIn("同版上次通过", filtered)
        self.assertIn("本次宿主列出", filtered)
        self.assertNotIn("个人库", filtered)
        (z / "script.py").write_bytes(b"different")
        self.assertNotIn("z-layout", self.skill(*args))
        self.install("z-layout", relative=".codex/plugins/cache/org/ui/1/skills/z-layout")
        plugin = self.skill("select", "排版", "--project", "report", "--available", "ui:z-layout")
        self.assertIn("z-layout", plugin)
        self.assertNotIn("项目配置", plugin)
        self.assertNotIn("同版上次通过", plugin)
