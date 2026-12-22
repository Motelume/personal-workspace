"""Real Git transactions against temporary bare repositories only."""
import json
import os
import re
import shutil
import subprocess
import unittest

from test_ws2_runtime import Sandbox
from workspace_privacy import Blocked, Policy, scan


@unittest.skipUnless(shutil.which("git"), "needs Git")
class PushTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.repo = self.base / "源 ' 文件"
        self.public = self.base / (self.root.name + "-public")
        self.bare = self.base / "isolated.git"
        self.git(self.base, "init", "--bare", "-q", self.bare)
        self.git(self.base, "init", "-b", "main", "-q", self.repo)
        self.cli("link", "BlueNotebook", self.repo)
        self.file = self.repo / "作品.txt"
        self.commit("public")

    def git(self, cwd, *args, fail=False):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
        env.update(USERPROFILE=str(self.home), HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="file")
        p = subprocess.run(["git", "-c", "user.name=Fixture", "-c", "user.email=demo@example.org", *args],
                           cwd=cwd, env=env, capture_output=True, timeout=20)
        msg = (p.stdout + p.stderr).decode("utf8", "replace")
        self.assertEqual(p.returncode == 0, not fail, msg)
        return msg.strip()

    def commit(self, content, title="fixture"):
        self.file.write_text(content, encoding="utf8")
        self.git(self.repo, "add", "-A")
        self.git(self.repo, "commit", "-qm", title)
        return self.git(self.repo, "rev-parse", "HEAD")

    def enable(self):
        self.cli("privacy", "install", "--project", "BlueNotebook", "--apply")

    def test_deleted_in_tip_still_blocks_and_remote_is_unchanged(self):
        self.enable()
        self.git(self.repo, "push", self.bare, "main")
        before = self.git(self.bare, "rev-parse", "main")
        bad = self.commit("ok\nBlue-notE_Book\n")
        self.commit("public again")
        result = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn(bad[:12], result)
        self.assertIn("第 2 行", result)
        self.assertNotIn("Blue-notE_Book", result)
        self.assertEqual(before, self.git(self.bare, "rev-parse", "main"))
        self.git(self.bare, "cat-file", "-e", bad, fail=True)
        self.assertIn(bad[:12], self.cli("privacy", "check", "--project", "BlueNotebook", code=2))

    def test_public_copy_and_author_and_commit_message(self):
        self.git(self.base, "clone", "-q", self.repo, self.public)
        self.cli("privacy", "install", "--public", "--apply")
        self.assertIn("通过", self.cli("privacy", "check", "--public"))
        self.git(self.public, "commit", "--allow-empty", "-qm", "blue notebook")
        self.assertIn("提交元数据", self.git(self.public, "push", self.bare, "main", fail=True))
        self.git(self.public, "commit", "--amend", "--allow-empty", "--author",
                 "Fixture <person@" + "local.test>", "-qm", "ok")
        problem = self.git(self.public, "push", self.bare, "main", fail=True)
        self.assertIn("联系邮箱", problem)
        self.assertIn("作者信息", problem)
        self.assertIn("作者信息", self.cli("privacy", "last", "--public"))
        self.assertNotIn("local.test", problem)
        self.assertEqual("", self.git(self.bare, "for-each-ref"))

    def test_multiple_updates_tag_message_and_target_ref(self):
        self.enable()
        self.git(self.repo, "tag", "-a", "review", "-m", "blue.note-book")
        result = self.git(self.repo, "push", self.bare, "main", "review", fail=True)
        self.assertIn("标签", result)
        self.assertEqual("", self.git(self.bare, "for-each-ref"))
        result = self.git(self.repo, "push", self.bare, "HEAD:refs/heads/blue-notebook", fail=True)
        self.assertIn("远端分支", result)
        self.git(self.repo, "push", self.bare, "HEAD:refs/heads/clean")
        self.git(self.repo, "push", self.bare, ":refs/heads/clean")
        self.assertEqual("", self.git(self.bare, "for-each-ref"))

    def test_rename_same_blob_and_ref_replacement(self):
        self.enable()
        self.file.rename(self.repo / "BLUE_note-book.txt")
        self.file = self.repo / "more.txt"
        bad = self.commit("public")
        self.git(self.repo, "replace", bad, "HEAD^")
        out = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("路径已隐藏", out)
        self.assertNotIn("BLUE_note-book.txt", out)
        self.assertEqual("", self.git(self.bare, "for-each-ref"))

    def test_explain_unchanged_word_and_retry_with_new_content(self):
        doc = self.repo / "计划 [1].docx"
        doc.write_bytes(b"PK\x03\x04\xff")
        old = self.commit("first")
        self.git(self.repo, "push", self.bare, "main")
        self.enable()
        tip = self.commit("only updated text")
        out = self.git(self.repo, "push", self.bare, "main", fail=True)
        for phrase in ("无法自动核验", "Word", "结构不符", "检查不完整", "同一路径", "内容相同",
                       "首个", "快照", old[:12], tip[:12], doc.name):
            self.assertIn(phrase, out)
        self.assertNotIn("命中隐私规则", out)
        self.assertEqual(old, self.git(self.bare, "rev-parse", "main"))
        self.git(self.bare, "cat-file", "-e", tip, fail=True)
        last = self.cli("privacy", "last", "--project", "BlueNotebook")
        self.assertIn("Word", last)
        self.assertIn("文件损坏或结构不符", last)
        self.assertIn("内容相同", last)
        self.assertIn(tip[:12], last)
        self.assertNotIn(doc.name, last)
        for record in (self.data / "cache/privacy-push").glob("*.json"):
            raw = record.read_text(encoding="utf8")
            self.assertNotIn(doc.name, raw)
            self.assertNotIn("refs/", raw)
            self.assertNotIn(str(self.repo.name), raw)
        doc.write_bytes(b"PK\x03\x04\xfe")
        self.commit("changed")
        out = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("内容不同", out)
        self.assertNotIn("内容相同", out)

    def test_office_hook_history_redacted_details_and_cache_validation(self):
        from test_office_privacy import package, MAIL
        self.enable()
        book = self.repo / "sheet.xlsx"
        book.write_bytes(package("xlsx"))
        (self.repo / "notes.pptx").write_bytes(package("pptx"))
        (self.repo / "report.docx").write_bytes(package())
        old = self.commit("clean")
        self.git(self.repo, "push", self.bare, "main")
        clean = book.read_bytes()
        book.write_bytes(package("xlsx", parts={
            "xl/worksheets/sheet2.xml": '<row><c r="B4"><f>"' + MAIL + '"</f></c></row>',
            "docProps/core.xml": "<core><creator>NeverEcho</creator></core>",
            "docProps/thumbnail.jpeg": b"unknown",
        }))
        single = self.cli("privacy", "check", "--project", "BlueNotebook", "--file", book.name, code=2)
        self.assertIn("Excel 公式", single)
        bad = self.commit("bad")
        book.write_bytes(clean)
        self.commit("clean again")
        out = self.git(self.repo, "push", self.bare, "main", fail=True)
        last = self.cli("privacy", "last", "--project", "BlueNotebook")
        for msg in (out, last):
            for expected in ("Excel 公式", "部件 2 · B4", "联系邮箱", "作者", "预览缩略图", bad[:12], "内容不同"):
                self.assertIn(expected, msg)
            self.assertNotIn("NeverEcho", msg)
            self.assertNotIn(MAIL, msg)
        self.assertEqual(old, self.git(self.bare, "rev-parse", "main"))
        cache, = (self.data / "cache/privacy-push").glob("*.json")
        raw = cache.read_text(encoding="utf8")
        for hidden in (book.name, MAIL, "NeverEcho", "xl/worksheets", "sheet2.xml"):
            self.assertNotIn(hidden, raw)
        for field in (0, 1, 2):
            row = json.loads(raw)
            row["findings"][0][field] = "NeverEcho"
            cache.write_text(json.dumps(row), encoding="utf8")
            msg = self.cli("privacy", "last", "--project", "BlueNotebook", code=2)
            self.assertIn("无效", msg)
            self.assertNotIn("NeverEcho", msg)

    def test_office_copy_stays_outside_repo_until_explicit_publication(self):
        from test_office_sanitize import document
        self.enable()
        source = self.repo / "original.docx"
        raw = document()
        source.write_bytes(raw)
        args = ("--project", "BlueNotebook", "--file", source.name)
        self.assertIn("privacy sanitize", self.cli("privacy", "check", *args, code=2))
        before = self.git(self.repo, "status", "--porcelain")
        self.cli("privacy", "sanitize", *args, "--apply")
        self.assertEqual(before, self.git(self.repo, "status", "--porcelain"))
        self.assertEqual(raw, source.read_bytes())
        copy, = (self.data / "office-copies").glob("*.docx")
        shutil.copyfile(copy, self.repo / "clean.docx")
        self.git(self.repo, "add", "clean.docx")
        self.git(self.repo, "commit", "-qm", "only the reviewed copy")
        self.git(self.repo, "push", self.bare, "main")
        self.git(self.bare, "cat-file", "-e", "main:clean.docx")
        self.git(self.bare, "cat-file", "-e", "main:original.docx", fail=True)
        old = self.git(self.bare, "rev-parse", "main")
        self.commit("original enters history")
        source.unlink()
        self.commit("latest tree clean")
        result = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("最后修改者", result)
        self.assertEqual(old, self.git(self.bare, "rev-parse", "main"))

    def test_identical_blob_rechecked_under_office_extension(self):
        self.enable()
        (self.repo / "a.docx").write_bytes(b"ordinary")
        (self.repo / "z.txt").write_bytes(b"ordinary")
        self.commit("duplicate")
        msg = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("a.docx", msg)
        self.assertIn("结构不符", msg)
        self.assertEqual("", self.git(self.bare, "for-each-ref"))

    def test_unavailable_remote_snapshot_and_fresh_branch(self):
        self.enable()
        self.file.write_bytes(b"\xff")
        self.git(self.repo, "commit", "-qam", "unreadable")
        out = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("新建远端引用", out)
        self.assertIn("转换", out)
        oid = self.git(self.repo, "rev-parse", "HEAD")
        with self.assertRaises(Blocked) as hit:
            scan(self.repo, Policy(), [("refs/heads/main", oid)], remote_tips=["f" * 40])
        self.assertIn("无法对比", str(hit.exception))
        self.assertNotIn("内容相同", str(hit.exception))
        self.assertNotIn("远端原快照", self.cli("privacy", "check", "--project", "BlueNotebook", code=2))
        self.assertIn("无记录", self.cli("privacy", "last", "--project", "report"))

    def test_hit_replay_hides_secrets_and_is_replaced_by_pass(self):
        self.enable()
        self.cli("setup")
        self.commit("notice\nPrivateMarker")
        cfg = self.data / "privacy"
        cfg.mkdir(exist_ok=True)
        (cfg / "terms.json").write_text('["PrivateMarker"]')
        out = self.git(self.repo, "push", self.bare, "main", fail=True)
        last = self.cli("privacy", "last", "--project", "BlueNotebook")
        for msg in (out, last):
            self.assertIn("命中隐私规则", msg)
            self.assertIn("第 2 行", msg)
            self.assertIn("禁用词", msg)
            self.assertNotIn("PrivateMarker", msg)
        (cfg / "terms.json").write_text("[]")
        self.git(self.repo, "push", self.bare, "main")
        last = self.cli("privacy", "last", "--project", "BlueNotebook")
        self.assertIn("检查通过", last)
        self.assertNotIn("禁用词", last)

    def test_many_refs_and_missing_file_on_remote_do_not_guess_provenance(self):
        self.git(self.repo, "push", self.bare, "main")
        self.enable()
        (self.repo / "notes[1].docx").write_bytes(b"PK\x03\x04\0")
        bad = self.commit("changed")
        self.git(self.repo, "branch", "other")
        msg = self.git(self.repo, "push", self.bare, "main", "other", fail=True)
        self.assertIn("多个推送目标", msg)
        self.assertNotIn("内容相同", msg)
        msg = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("未找到同一路径", msg)
        self.git(self.bare, "cat-file", "-e", bad, fail=True)

    def test_damaged_report_never_echoes_text_or_disables_blocking(self):
        self.enable()
        self.commit("Blue Notebook")
        self.git(self.repo, "push", self.bare, "main", fail=True)
        cache, = (self.data / "cache/privacy-push").glob("*.json")
        record = json.loads(cache.read_bytes())
        record["comparison"] = "SHOULD_NEVER_BE_ECHOED"
        cache.write_text(json.dumps(record), encoding="utf8")
        msg = self.cli("privacy", "last", "--project", "BlueNotebook", code=2)
        self.assertNotIn(record["comparison"], msg)
        self.assertIn("无效", msg)
        cache.unlink()
        cache.mkdir()
        msg = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("禁用词", msg)
        self.assertIn("未保存检查摘要", msg)
        self.assertEqual("", self.git(self.bare, "for-each-ref"))

    def test_oversize_path_and_rule_redaction(self):
        self.enable()
        (self.repo / "opaque.bin").write_bytes(b"x" * (8 * 1024 * 1024 + 1))
        self.commit("large")
        msg = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("8 MiB", msg)
        self.assertIn("opaque.bin", msg)
        self.assertIn("无法自动核验", msg)
        (self.repo / "opaque.bin").rename(self.repo / "zz-Blue-Notebook.bin")
        self.commit("renamed")
        msg = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("路径已隐藏", msg)
        self.assertNotIn("zz-Blue-Notebook", msg)
        self.assertNotIn("zz-Blue-Notebook", self.cli("privacy", "last", "--project", "BlueNotebook"))

    def test_manual_check_reports_current_branch_before_other_commits(self):
        self.git(self.repo, "switch", "-qc", "aaa")
        self.commit("BlueNotebook")
        self.git(self.repo, "switch", "-q", "main")
        self.file.write_bytes(b"\xff")
        self.git(self.repo, "commit", "-qam", "opaque")
        out = self.cli("privacy", "check", "--project", "BlueNotebook", code=2)
        self.assertIn("UTF-8", out)
        self.assertNotIn("禁用词", out)

    def test_dynamic_terms_not_stale_after_install(self):
        self.cli("setup")
        self.enable()
        self.commit("new label")
        self.git(self.repo, "push", self.bare, "main")
        terms = self.data / "privacy/terms.json"
        terms.parent.mkdir(parents=True, exist_ok=True)
        terms.write_text(json.dumps(["NewLabel"]), encoding="utf8")
        self.commit("done")
        out = self.git(self.repo, "push", self.bare, "main", fail=True)
        self.assertIn("禁用词", out)
        self.assertNotIn("new label", out)
        terms.write_text('{"unexpected":', encoding="utf8")
        self.assertIn("隐私规则", self.git(self.repo, "push", self.bare, "main", fail=True))

    def test_existing_hook_custom_path_and_removal(self):
        hook = self.repo / ".git/hooks/pre-push"
        command = ("privacy", "install", "--project", "BlueNotebook")
        self.cli(*command)
        self.assertFalse(hook.exists())
        hook.write_bytes(b"original")
        self.cli(*command, "--apply", code=2)
        self.cli("privacy", "remove", "--project", "BlueNotebook", "--apply", code=2)
        self.assertEqual(b"original", hook.read_bytes())
        hook.unlink()
        self.git(self.repo, "config", "core.hooksPath", "custom")
        self.cli(*command, "--apply", code=2)
        self.assertFalse(hook.exists())
        self.git(self.repo, "config", "--unset", "core.hooksPath")
        self.enable()
        before = hook.read_bytes()
        self.enable()
        self.assertEqual(before, hook.read_bytes())
        self.assertIn("privacy remove", self.cli("unlink", "BlueNotebook", code=2))
        self.cli("privacy", "remove", "--project", "BlueNotebook", "--apply")
        self.assertFalse(hook.exists())
        self.cli("unlink", "BlueNotebook")

    def test_file_check_also_works_without_git(self):
        item = self.p / "work/out.md"
        item.write_text("clean", encoding="utf8")
        args = ("privacy", "check", "--project", "report", "--file")
        self.assertIn("未检查 Git", self.cli(*args, "work/out.md"))
        item.write_text("Blue Notebook", encoding="utf8")
        out = self.cli(*args, "work/out.md", code=2)
        self.assertNotIn("Blue Notebook", out)
        self.assertIn("私人项目", out)
        self.cli(*args, "../workspace.json", code=2)

    def test_merge_second_parent_and_shallow_history(self):
        self.git(self.repo, "switch", "-qc", "other")
        bad = self.commit("blue_notebook")
        self.commit("public")
        self.git(self.repo, "switch", "-q", "main")
        self.commit("side")
        self.git(self.repo, "merge", "--no-ff", "-qm", "merge", "other")
        self.enable()
        self.assertIn(bad[:12], self.git(self.repo, "push", self.bare, "main", fail=True))
        self.git(self.base, "clone", "--quiet", "--no-local", "--depth=1", self.repo, self.public)
        self.assertIn("历史对象缺失", self.cli("privacy", "check", "--public", code=2))

    def test_auto_install_after_link_and_no_parent_fallback(self):
        self.git(self.base, "clone", "-q", self.repo, self.public)
        self.cli("privacy", "install", "--all", "--auto", "--apply")
        self.assertTrue((self.public / ".git/hooks/pre-push").exists())
        other = self.base / "second"
        self.git(self.base, "init", "-q", "-b", "main", other)
        self.cli("link", "OrangePaper", other)
        self.assertTrue((other / ".git/hooks/pre-push").exists())
        self.commit("orange.paper")
        self.assertIn("私人项目", self.git(self.repo, "push", self.bare, "main", fail=True))
        parent = self.base / "parent"
        self.git(self.base, "init", "-q", parent)
        nested = parent / "child"
        nested.mkdir()
        self.cli("link", "OtherNotes", nested)
        self.assertFalse((parent / ".git/hooks/pre-push").exists())
        self.assertIn("无独立", self.cli("privacy", "status", "--project", "OtherNotes"))
        (other / ".git/hooks/pre-push").unlink()
        self.assertIn("缺少推送保护", self.cli("health", code=2))
        self.cli("privacy", "remove", "--auto", "--all", "--apply")
        self.assertFalse((self.public / ".git/hooks/pre-push").exists())
        self.assertFalse((other / ".git/hooks/pre-push").exists())

    def test_linked_checkout_shared_hook(self):
        extra = self.base / "linked"
        self.git(self.repo, "worktree", "add", "-qb", "side", extra)
        self.cli("unlink", "BlueNotebook")
        self.cli("link", "BlueNotebook", extra)
        self.enable()
        self.assertTrue((self.repo / ".git/hooks/pre-push").exists())
        self.assertIn("共用", self.cli("privacy", "status", "--project", "BlueNotebook"))
        self.git(extra, "commit", "--allow-empty", "-qm", "Blue Notebook")
        self.assertIn("提交元数据", self.git(extra, "push", self.bare, "side", fail=True))

    def test_workspace_direct_push_prohibited(self):
        self.git(self.root, "init", "-q", "-b", "main")
        self.git(self.root, "commit", "--allow-empty", "-qm", "safe")
        self.cli("privacy", "install", "--workspace", "--apply")
        self.assertIn("禁止直接推送", self.git(self.root, "push", self.bare, "main", fail=True))

    def test_archive_rechecks_newly_registered_name(self):
        with (self.root / "AGENTS.md").open("a", encoding="utf8") as out:
            out.write("\nFresh Label\n")
        key = re.search("release-[a-f0-9]{12}", self.cli("release", "build", "--apply"))[0]
        self.cli("new", "FreshLabel", "--goal", "fixture")
        for action in (("preview",), ("verify", key),
                       ("sync", key, "--remote", self.bare, "--dest", self.public, "--push", "--apply")):
            out = self.cli("release", *action, code=2)
            self.assertIn("私人项目", out)
            self.assertNotIn("Fresh Label", out)
        self.assertFalse(self.public.exists())
        self.assertEqual("", self.git(self.bare, "for-each-ref"))

    def test_local_public_project_names_do_not_disable_private_terms(self):
        self.cli("setup")
        self.enable()
        self.commit("Blue Notebook")
        cfg = self.data / "privacy"
        cfg.mkdir(exist_ok=True)
        (cfg / "public-projects.json").write_text('["BlueNotebook"]', encoding="utf8")
        self.git(self.repo, "push", self.bare, "main")
        (cfg / "terms.json").write_text('["BlueNotebook"]', encoding="utf8")
        self.assertIn("禁用词", self.cli("privacy", "check", "--project", "BlueNotebook", code=2))

    def test_missing_object_and_nontext_fail_closed(self):
        with self.assertRaises(Blocked):
            scan(self.repo, Policy(), [("refs/tags/test", "f"*40)])
        self.enable()
        self.file.write_bytes(b"\x00\xfe")
        self.git(self.repo, "commit", "-qam", "opaque")
        self.assertIn("UTF-8", self.git(self.repo, "push", self.bare, "main", fail=True))


class RuleTests(unittest.TestCase):
    def test_git_stdin_lf_crlf_and_incomplete_rows(self):
        import io
        from types import SimpleNamespace
        from unittest.mock import patch
        from workspace_push import hook

        row = b"refs/heads/topic " + b"a" * 40 + b" refs/heads/topic " + b"0" * 40
        for ending in (b"\n", b"\r\n"):
            with patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(row + ending))), \
                    patch("sys.stderr", io.StringIO()), patch("workspace_push.policy"), \
                    patch("workspace_push.scan", return_value=1) as scan_objects:
                self.assertEqual(hook(".", False), 0)
                self.assertEqual(scan_objects.call_args.args[-1], [("refs/heads/topic", "a"*40)])
        with patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO(b"incomplete\n"))), \
                patch("sys.stderr", io.StringIO()):
            self.assertNotEqual(hook(".", False), 0)

    def test_paths_credentials_contacts_and_redaction(self):
        rules = Policy(["GreenFolder"])
        for secret in ["gReen_ FOLDER", "Ｇｒｅｅｎ.Folder", "green-\nfolder", "ghp_" + "x"*30,
                       "user@" + "mycompany.test", "电话138" + "76543210", "api_key" + "='not_a_real_token'",
                       "https" + "://user:pass@" + "site.invalid", "C:" + "/Users" + "/fixture/dev",
                       "DB_PASSWORD" + "=fixture123", "AWS_SECRET_ACCESS_KEY" + "=fixture123",
                       "GITHUB_TOKEN" + "=fixture123",
                       "-----BEGIN " + "ED25519 PRIVATE KEY-----", "a\0b"]:
            with self.subTest(secret=secret), self.assertRaises(Blocked) as caught:
                rules.content(secret.encode(), "safe")
            self.assertNotIn(secret, str(caught.exception))
        for path in ["my/.env.local", "tmp/id_rsa", "private.key", ".codex/history", "Green-Folder.md"]:
            with self.assertRaises(Blocked):
                rules.path(path)
        rules.content(b"123+demo@users.noreply.github.com test@example.org", "public")
        Policy(["app", "a"]).content(b"application sample", "public")
        with self.assertRaises(Blocked):
            Policy(["App"]).content(b"app", "public")

    def test_locations_need_to_match_the_reported_rule(self):
        rules = Policy(["BlueNotebook"])
        for sample, expected in [("BlueNotebook", True), ("Blue\nNotebook", False)]:
            with self.assertRaises(Blocked) as hit:
                rules.content(("person@" + "local.test\n" + sample).encode(), "fixture")
            msg = str(hit.exception)
            self.assertIn("禁用词", msg)
            self.assertNotIn("第 1 行", msg)
            self.assertEqual(expected, "第 2 行" in msg)
            self.assertNotIn("local.test", msg)
            self.assertNotIn("Blue", msg)

    def test_escaped_path_and_credential_fixture_scope(self):
        from pathlib import Path
        directory = Path("X:" + "/demo-private/data")
        if os.name == "nt":
            with self.assertRaises(Blocked):
                Policy([], [directory]).content(json.dumps(str(directory)).encode(), "public")
        with self.assertRaises(Blocked):
            Policy().content(("TOKEN" + "=newValueSample").encode(), "test", "tests/test_hook_resilience.py")
