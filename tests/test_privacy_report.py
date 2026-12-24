"""Read-only history reports in temporary Git repositories and a synthetic Workspace."""
import json
import re
import shutil
import subprocess
import unittest

from test_autosync import Repo
from test_media import ADDRESS, MARKER, PDF, PIL, SAME, pdf
from test_ws2_runtime import Sandbox
from workspace_media import MISSING, PIXELS
from workspace_privacy import MAX_BYTES


@unittest.skipUnless(shutil.which("git"), "needs Git")
class Reports(Sandbox):
    git = Repo.git
    commit = Repo.commit

    def setUp(self):
        super().setUp()
        self.pub = self.base / (self.root.name + "-public")
        self.repo = self.base / "checkout"
        self.git(self.base, "init", "-q", "-b", "main", self.repo)
        (self.repo / "code.py").write_text("print(1)", encoding="utf8")
        self.baseline = self.commit(self.repo, "initial")
        self.cli("link", "DemoRepo", self.repo)

    def report(self, *args, code=2):
        return self.cli("privacy", "report", "--project", "DemoRepo", *args, code=code)

    def assert_summary(self, output, expected):
        self.assertEqual(re.findall(r"^风险项 (\d+)", output, re.M),
                         [str(i + 1) for i in range(expected)], output)
        self.assertIn(f"共 {expected} 个阻断项", output)
        self.assertNotIn("报告不完整", output)
        if expected:
            self.assertIn("首要类别", output)

    def test_scope_and_uncommitted_work_are_untouched(self):
        staged = self.repo / "pending.txt"
        staged.write_text(ADDRESS, encoding="utf8")
        self.git(self.repo, "add", staged)
        staged.write_text(MARKER, encoding="utf8")
        before = self.git(self.repo, "ls-files", "-s")
        output = self.report(code=0)
        self.assert_summary(output, 0)
        self.assertIn("未包含未提交改动", output)
        self.assertNotIn(staged.name, output)
        self.assertNotIn(ADDRESS, output)
        self.assertIn("--project", self.cli("privacy", "report", code=2))
        self.assertIn("--file", self.report("--file", staged.name))
        self.assertIn("--apply", self.report("--apply"))
        self.assertEqual(self.git(self.repo, "ls-files", "-s"), before)
        self.assertEqual(staged.read_text(encoding="utf8"), MARKER)
        self.assertEqual(self.git(self.repo, "rev-parse", "HEAD"), self.baseline)

    def test_deleted_file_side_branch_tag_only_history_and_policy(self):
        name = "deMo-RePo"
        old = self.repo / "deleted.txt"
        old.write_text("ok\n" + ADDRESS, encoding="utf8")
        deleted = self.commit(self.repo, "old revision")
        old.unlink()
        self.commit(self.repo, "clean tip")

        self.git(self.repo, "checkout", "-qb", "topic/" + name)
        credential = "ghp_" + "a" * 21
        (self.repo / (name + ".txt")).write_text(credential, encoding="utf8")
        side = self.commit(self.repo, "side branch")
        self.git(self.repo, "checkout", "-q", "--detach", self.baseline)
        (self.repo / "tag-only.txt").write_text(ADDRESS, encoding="utf8")
        target = self.commit(self.repo, name)
        self.git(self.repo, "tag", "-a", "draft", "-m", ADDRESS)
        self.git(self.repo, "checkout", "-q", "main")
        self.cli("setup")
        settings = self.data / "privacy/projects/DemoRepo.json"
        settings.parent.mkdir(exist_ok=True, parents=True)
        settings.write_text(json.dumps({"block_push": True}), encoding="utf8")

        before = self.git(self.repo, "show-ref")
        output = self.report()
        self.assert_summary(output, 8)
        for part in (deleted[:12], side[:12], target[:12], "第 2 行", "deleted.txt", "tag-only.txt",
                     "远端分支或标签名", "路径已隐藏", "疑似凭据或私钥", "提交元数据", "标签 ",
                     "项目禁止推送", "命中隐私规则 7", "推送策略限制 1"):
            self.assertIn(part, output)
        for value in (name, credential, ADDRESS, str(self.repo)):
            self.assertNotIn(value, output)
        self.assertEqual(self.git(self.repo, "show-ref"), before)
        self.assertFalse(list((self.data / "cache/privacy-push").glob("*.json")))

    def test_distinct_paths_and_versions_share_git_objects(self):
        for folder in ("one", "two"):
            path = self.repo / folder / "notes.txt"
            path.parent.mkdir()
            path.write_text(ADDRESS, encoding="utf8")
        first = self.commit(self.repo, "two identical subtrees")
        self.git(self.repo, "branch", "also", first)
        (self.repo / "two/notes.txt").write_text("excerpt\n" + ADDRESS, encoding="utf8")
        self.commit(self.repo, "another edition")
        objects = self.git(self.repo, "rev-list", "--objects", "--branches", "--tags", "--no-object-names")
        output = self.report()
        self.assert_summary(output, 3)
        self.assertEqual(output.count("one/notes.txt"), 1)
        self.assertEqual(output.count("two/notes.txt"), 2)
        self.assertNotIn(ADDRESS, output)
        self.assertIn(f"核验 {len(set(objects.splitlines()))} 个历史对象", output)

    def test_large_blob_is_drained_and_next_object_is_checked(self):
        # The reverse tree walk sees the oversize object first.
        (self.repo / "z.dat").write_bytes(b"\0" * (MAX_BYTES + 1))
        (self.repo / "b.dat").write_bytes(b"abc\0")
        (self.repo / "a.txt").write_text(ADDRESS, encoding="utf8")
        self.commit(self.repo, "large files")
        output = self.report()
        self.assert_summary(output, 3)
        for text in ("对象超过 8 MiB", "二进制内容", "联系邮箱", "无法自动核验 2", "命中隐私规则 1"):
            self.assertIn(text, output)
        self.assertNotIn(ADDRESS, output)

    def test_public_media_reports_locations_without_values(self):
        self.git(self.base, "init", "-q", "-b", "main", self.pub)
        self.cli("setup")
        terms = self.data / "privacy/terms.json"
        terms.parent.mkdir(parents=True, exist_ok=True)
        terms.write_text(json.dumps([MARKER]), encoding="utf8")
        (self.pub / "notes.PDF").write_bytes(pdf(ADDRESS, private=True, picture=True))
        image = b"invalid"
        if PIL:
            code = ("import sys;from PIL import Image,PngImagePlugin;"
                    "meta=PngImagePlugin.PngInfo();meta.add_text('Notes',sys.argv[1]);"
                    "Image.new('RGB',(1,1)).save(sys.stdout.buffer,format='PNG',pnginfo=meta)")
            image = subprocess.check_output([*SAME, "-c", code, ADDRESS], timeout=10)
        (self.pub / "preview.png").write_bytes(image)
        self.commit(self.pub, "documents")
        output = self.cli("privacy", "report", "--public", code=2)
        self.assert_summary(output, 2)
        self.assertIn("PDF 文档", output)
        self.assertIn("图片 文档", output)
        if PIL:
            self.assertIn("PNG 文本", output)
            self.assertIn("图片像素", output)
        if PDF:
            for part in ("PDF 属性", "PDF 正文", "PDF 链接", "PDF 图片", "PDF 批注", "第 1 页", PIXELS):
                self.assertIn(part, output)
        else:
            self.assertIn(MISSING, output)
        for sensitive in (ADDRESS, MARKER, "Fixture Author"):
            self.assertNotIn(sensitive, output)

    def test_missing_parent_never_claims_complete_report(self):
        (self.repo / "visible.txt").write_text(ADDRESS, encoding="utf8")
        self.commit(self.repo, "new tip")
        parent = self.repo / ".git/objects" / self.baseline[:2] / self.baseline[2:]
        parent.rename(self.base / "missing-parent")
        output = self.report()
        self.assertIn("visible.txt", output)
        self.assertIn("历史对象缺失", output)
        self.assertIn("报告不完整", output)
        self.assertNotIn("个阻断项", output)
        self.assertNotIn(ADDRESS, output)
