"""Exercise reconciliation only in fresh installations and synthetic local repositories."""
import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

from test_ws2_runtime import Sandbox
from workspace_consistency import STALE, run, split_index
from workspace_status import BEGIN, END


class ConsistencyTests(Sandbox):
    @property
    def page(self):
        return self.root / "STATUS.md"

    def test_preview_repair_and_repeat_preserve_manual_history(self):
        self.cli("checkpoint", "--done", "核对数据", "--checked", "完成抽样", "--next", "绘图")
        content = f"\ufeff# 状态\r\n\r\n{BEGIN}\r\n过期摘要\r\n{END}\r\n\r\n手工备注  \r\n"
        self.page.write_bytes(content.encode())
        self.assertIn("自动摘要已过期", self.cli("reconcile", "--project", "report"))
        self.assertEqual(self.page.read_bytes(), content.encode())
        self.cli("reconcile", "--apply")
        data = self.page.read_bytes()
        self.assertTrue(data.startswith("\ufeff# 状态\r\n".encode()))
        self.assertTrue(data.endswith("手工备注  \r\n".encode()))
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertIn("核对数据".encode(), data)
        self.assertNotIn("过期摘要".encode(), data)
        stamp = self.page.stat().st_mtime_ns
        self.assertIn("一致", self.cli("reconcile", "--apply"))
        self.assertEqual((stamp, data), (self.page.stat().st_mtime_ns, self.page.read_bytes()))

    def test_scoped_rebuild_flags_obsolete_notes_only_for_linked_projects(self):
        repo = self.base / "演示"
        repo.mkdir()
        self.cli("link", "北组LAB", repo)
        old = "两个 LAB 和其他样例未接入。"
        self.page.write_text("# 进度\n\n" + old, encoding="utf8")
        def risks(project):
            return json.loads(self.cli("resume", project, "--json"))["risks"]
        self.assertIn(STALE, risks("北组LAB"))
        self.assertNotIn(STALE, risks("report"))
        self.cli("reconcile", "--apply")
        text = self.page.read_text(encoding="utf8")
        self.assertIn("已关联外部目录", text)
        self.assertIn(old, text)
        self.assertNotIn(STALE, risks("北组LAB"))
        original = split_index(text)[1]["北组LAB"]
        self.cli("records", "start", "更新", "--project", "report")
        self.cli("reconcile", "--project", "report", "--apply")
        rows = split_index(self.page.read_text(encoding="utf8"))[1]
        self.assertEqual(rows["北组LAB"], original)
        self.assertIn("未结任务 1", rows["report"])
        repo.rename(self.base / "搬迁")
        self.assertIn("实际入口不可核实", self.cli("reconcile"))

    def test_invalid_release_and_handoff_are_flagged_without_modifying_them(self):
        source = self.p / "materials/source"
        result = self.p / "work/out.txt"
        source.write_text("a")
        result.write_text("b")
        self.cli("register", "--input", "materials/source")
        self.cli("publish", "v1", "--file", "work/out.txt", "--registered", "--check", "ok", "--note", "v1")
        self.cli("checkpoint", "--done", "整理", "--checked", "确认", "--next", "发布",
                 "--evidence", "work/out.txt", "--fingerprint")
        self.assertIn("相符版本 v1", self.cli("reconcile"))
        source.write_text("x")
        result.write_text("y")
        def project_data():
            return {p: p.read_bytes() for p in self.p.rglob("*") if p.is_file()}
        original = project_data()
        report = self.cli("reconcile", "--apply")
        for phrase in ("交接依据已变化", "存在失效", "暂无可确认成果"):
            self.assertIn(phrase, report)
        self.assertEqual(project_data(), original)

    def test_checked_files_and_branch_drift(self):
        repo = self.base / "外部仓库"
        repo.mkdir()
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(HOME=str(self.home), USERPROFILE=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                   GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
        def git(*args):
            subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=test@example.org", *args],
                           cwd=repo, env=env, check=True)
        git("init", "-q", "-b", "main")
        file = repo / "draft.txt"
        file.write_text("1")
        git("add", "draft.txt")
        git("commit", "-qm", "initial")
        self.cli("link", "example", repo)
        task = self.cli("records", "start", "编辑", "--agent", "codex", "--project", "example",
                        "--path", "draft.txt").split()[0]
        self.cli("records", "check", task, "--text", "已核验")
        self.assertNotIn("核验后", self.cli("reconcile"))
        file.write_text("2")
        self.assertIn("核验后", self.cli("reconcile"))
        git("checkout", "-qb", "alternate")
        self.assertIn("核验后 Git 分支", self.cli("reconcile"))
        view = json.loads(self.cli("resume", "example", "--json"))
        self.assertIn("核验后 Git 分支", str(view["risks"]))

    def test_reject_modified_generated_rows_or_broken_status(self):
        self.cli("reconcile", "--apply")
        original = self.page.read_bytes()
        for data in (original.replace(b"report", b"manual", 1), original + BEGIN.encode()):
            self.page.write_bytes(data)
            self.cli("reconcile", "--apply", code=2)
            self.assertEqual(self.page.read_bytes(), data)

    def test_missing_status_is_reconstructible_and_hardlinks_are_refused(self):
        saved = self.base / "old.md"
        self.page.rename(saved)
        self.assertIn("手写历史", self.cli("reconcile"))
        self.assertFalse(self.page.exists())
        self.cli("reconcile", "--apply")
        self.assertIn("一致", self.cli("reconcile"))
        original = self.page.read_bytes()
        try:
            os.link(self.page, self.base / "duplicate.md")
        except OSError:
            self.skipTest("No hardlinks on this filesystem")
        self.cli("reconcile", "--apply", code=2)
        self.assertEqual(original, self.page.read_bytes())

    def test_concurrent_status_edits_are_preserved(self):
        replacement = b"# Concurrent manual edit"
        with patch("workspace_common.os.fsync", side_effect=lambda _: self.page.write_bytes(replacement)):
            with self.assertRaisesRegex(ValueError, "已被编辑"):
                run(self.root, SimpleNamespace(apply=True, project=None))
        self.assertEqual(self.page.read_bytes(), replacement)
