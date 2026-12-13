"""Exercise fresh installs, intentional demo distribution and interrupted creation."""
import hashlib
from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import workspace_bootstrap as boot
import ws


ROOT = Path(__file__).resolve().parents[1]


def inventory(root):
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


class BootstrapTests(unittest.TestCase):
    def test_take_over_created_project_after_an_editor_changes_the_active_state(self):
        boot.init_workspace(self.source,self.dest)
        output=io.StringIO()
        atomic=ws.atomic_text
        def save_from_editor(path,text,**options):
            subprocess.run([sys.executable,"-B","-c",
                "import json,sys;from pathlib import Path;p=Path(sys.argv[1]);"
                "s=json.loads(p.read_bytes());s['user_note']='editor';p.write_text(json.dumps(s),encoding='utf-8')",
                str(path)],check=True)
            return atomic(path,text,**options)
        with redirect_stderr(output), redirect_stdout(output), patch("ws.atomic_text",side_effect=save_from_editor):
            self.assertEqual(ws.main(["--root",str(self.dest),"new","mine","--goal","核验交接"]),2)
        self.assertIn("项目已创建",output.getvalue())
        self.assertIn("use mine",output.getvalue())
        task=self.dest/"projects/mine/TASK.md"
        original=task.read_bytes()
        with redirect_stdout(output):
            self.assertEqual(ws.main(["--root",str(self.dest),"use","mine"]),0)
        self.assertEqual(task.read_bytes(),original)
        state=json.loads((self.dest/"workspace.json").read_bytes())
        self.assertEqual((state["active"],state["user_note"]),("mine","editor"))

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-bootstrap-test-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.source = self.base / "distribution"
        self.dest = self.base / "my-space"
        self.source.mkdir()
        # Bootstrap is tested with a minimal distribution. The CLI tests exercise
        # real ws.py; the demo scripts and material bytes below are the signed files.
        for relative in boot.DISTRIBUTION:
            out = self.source / relative
            out.parent.mkdir(parents=True, exist_ok=True)
            if relative in (".gitattributes", ".gitignore"):
                out.write_bytes((ROOT / relative).read_bytes())
            else:
                out.write_bytes(b"distribution fixture")
        self.manifest, assets = boot.demo_files(ROOT)
        (self.source / "demo-manifest.json").write_bytes(boot.json_file(self.manifest))
        for relative, payload in assets.items():
            out = self.source / "projects" / "study-rooms" / relative
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(payload)
        (self.source / "projects" / "study-rooms" / "private-note.txt").write_bytes(b"private")

    def test_empty_directory_core_only_and_repeat_preserves_edits(self):
        self.dest.mkdir()
        # The basic toolkit must work even when optional demonstration data is missing.
        (self.source / "demo-manifest.json").unlink()
        self.assertEqual(boot.init_workspace(self.source, self.dest), str(self.dest))
        self.assertEqual(json.loads((self.dest / "workspace.json").read_text()), {"schema":1, "active":None})
        self.assertFalse((self.dest / "examples").exists())
        self.assertFalse(any(p.is_dir() for p in (self.dest / "projects").iterdir()))
        initial_status = (self.dest / "STATUS.md").read_text(encoding="utf-8")
        self.assertIn("<!-- workspace-status:begin -->\n当前尚未选中项目。\n<!-- workspace-status:end -->", initial_status)
        self.assertIn(".\\ws.cmd resume", initial_status)
        (self.dest / "STATUS.md").write_text("我自己的记录", encoding="utf-8")
        first = inventory(self.dest)
        boot.init_workspace(self.source, self.dest)
        self.assertEqual(inventory(self.dest), first)
        with self.assertRaisesRegex(ValueError, "未随附示例"):
            boot.init_workspace(self.source, self.dest, True)
        self.assertEqual(inventory(self.dest), first)

    def test_demo_is_allowlisted_and_chainable(self):
        boot.init_workspace(self.source, self.dest, True)
        examples = self.dest / "examples" / "study-rooms"
        self.assertEqual(inventory(examples), self.manifest["files"])
        self.assertFalse(any(p.is_dir() for p in (self.dest / "projects").iterdir()))
        clone = self.base / "next-machine"
        boot.init_workspace(self.dest, clone, True)
        self.assertEqual(inventory(clone / "examples" / "study-rooms"), self.manifest["files"])
        project = boot.new_project(clone, "复习室", "自习室复现", "重新验证容量加权结果", True)
        self.assertIn("重新验证容量加权结果", (project / "HANDOFF.md").read_text(encoding="utf-8"))
        task = (project / "TASK.md").read_text(encoding="utf-8")
        self.assertTrue(task.startswith("# 自习室复现\n\n## 本轮目标\n\n重新验证容量加权结果"))
        self.assertIn("可用座位数之和", task)
        self.assertEqual(inventory(examples), self.manifest["files"])
        default = boot.new_project(clone, "defaults", "默认目标", "", True)
        original_goal = "哪间自习室、哪个时段的可用座位占用率最高"
        self.assertIn(original_goal, (default / "TASK.md").read_text(encoding="utf-8"))
        self.assertIn(original_goal, (default / "HANDOFF.md").read_text(encoding="utf-8"))
        self.assertEqual(json.loads((project / "project.json").read_text(encoding="utf-8"))["workflow"], "analysis")
        self.assertIsNone(json.loads((clone / "workspace.json").read_text())["active"])
        for filename in self.manifest["files"]:
            self.assertFalse(os.path.samefile(examples / filename, project / filename))
        official = project / "deliverables" / "v1"
        subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", str(project / "analysis.py"), "--output-dir", str(official)],
                       check=True, cwd=self.base, capture_output=True)
        subprocess.run([sys.executable, "-I", "-S", "-B", "-X", "utf8", str(project / "verify.py")],
                       check=True, cwd=self.base, capture_output=True)
        self.assertTrue((official / "report.md").is_file())

    def test_modified_demo_or_manifest_never_published(self):
        source = self.source / "projects" / "study-rooms" / "materials" / "observations.json"
        source.write_bytes(b"changed private content")
        with self.assertRaisesRegex(ValueError, "已改变"):
            boot.init_workspace(self.source, self.dest, True)
        self.assertFalse(self.dest.exists())
        self.manifest["files"]["materials/observations.json"] = hashlib.sha256(source.read_bytes()).hexdigest()
        (self.source / "demo-manifest.json").write_bytes(boot.json_file(self.manifest))
        with self.assertRaisesRegex(ValueError, "清单"):
            boot.init_workspace(self.source, self.dest, True)
        self.assertFalse(self.dest.exists())

    @unittest.skipUnless(shutil.which("git"), "Git is optional; checkout assurance needs the Git executable")
    def test_new_git_repository_preserves_materials_and_confirmed_deliverables(self):
        from workspace_delivery import check_version, publish

        boot.init_workspace(self.source, self.dest, True)
        project = boot.new_project(self.dest, "byte-check", "字节核验", "保留首次交付的字节")
        (project / "materials" / "input.txt").write_bytes(b"first\r\nsecond\r\n")
        (project / "work" / "report.md").write_bytes(b"# result\r\n\r\nline two\n")
        publish(project, "v1", ["work/report.md"], ["materials/input.txt"], "逐字节核对", "保存首版")

        def git(*args, cwd):
            env = {**os.environ, "GIT_CONFIG_GLOBAL":os.devnull, "GIT_CONFIG_NOSYSTEM":"1"}
            return subprocess.run(["git", "-c", "core.autocrlf=true", "-c", "user.name=Workspace test",
                                   "-c", "user.email=workspace-test@localhost", *map(str, args)],
                                  cwd=cwd, env=env, check=True, capture_output=True)

        git("init", "--quiet", cwd=self.dest)
        git("check-ignore", "--quiet", ".local/ignored.tmp", cwd=self.dest)
        git("add", "--all", cwd=self.dest)
        git("commit", "--quiet", "-m", "Verify byte-preserving checkout", cwd=self.dest)
        clone = self.base / "checkout"
        git("clone", "--no-local", "--quiet", "--", self.dest, clone, cwd=self.base)
        self.assertEqual(inventory(clone / "projects"), inventory(self.dest / "projects"))
        self.assertEqual(inventory(clone / "examples"), inventory(self.dest / "examples"))
        self.assertEqual((clone / "demo-manifest.json").read_bytes(), (self.dest / "demo-manifest.json").read_bytes())
        self.assertTrue(check_version(clone / "projects" / "byte-check", "v1")[1])

    def test_regular_project_preserves_active_and_existing_directories(self):
        boot.init_workspace(self.source, self.dest)
        before = (self.dest / "workspace.json").read_bytes()
        project = boot.new_project(self.dest, "brief-one", "阅读笔记", "核对两份材料的适用范围")
        self.assertIn("核对两份材料", (project / "TASK.md").read_text(encoding="utf-8"))
        config = json.loads((project / "project.json").read_text(encoding="utf-8"))
        self.assertEqual((config["inputs"], config["methods"], config["workflow"]), ([], [], "brief"))
        for name in boot.PROJECT_DIRS:
            self.assertTrue((project / name).is_dir())
        before_existing = inventory(project)
        with self.assertRaisesRegex(ValueError, "已存在"):
            boot.new_project(self.dest, "brief-one", "新标题", "新目标")
        self.assertEqual(inventory(project), before_existing)
        (self.dest / "projects" / "empty").mkdir()
        with self.assertRaisesRegex(ValueError, "已存在"):
            boot.new_project(self.dest, "empty", "新标题", "")
        with self.assertRaises(ValueError):
            boot.new_project(self.dest, "../out", "bad", "")
        self.assertEqual(before, (self.dest / "workspace.json").read_bytes())

    def test_interrupted_init_can_resume_without_rewriting_completed_file(self):
        original = boot.publish_file
        def interrupted(root, name, payload, transaction):
            if name == "AGENTS.md":
                raise RuntimeError("synthetic interruption")
            original(root, name, payload, transaction)
        with patch.object(boot, "publish_file", side_effect=interrupted), self.assertRaises(RuntimeError):
            boot.init_workspace(self.source, self.dest, True)
        self.assertFalse((self.dest / "workspace.json").exists())
        wrote = (self.dest / "ws.py").stat().st_mtime_ns
        boot.init_workspace(self.source, self.dest, True)
        self.assertEqual((self.dest / "ws.py").stat().st_mtime_ns, wrote)
        self.assertTrue((self.dest / "workspace.json").is_file())
        self.assertFalse(list(self.base.glob(".ws-bootstrap-*")))

    def test_interrupted_project_refuses_conflict_then_retries(self):
        boot.init_workspace(self.source, self.dest)
        original = boot.publish_file
        def interrupted(root, name, payload, transaction):
            if name == "HANDOFF.md":
                raise RuntimeError("synthetic interruption")
            original(root, name, payload, transaction)
        with patch.object(boot, "publish_file", side_effect=interrupted), self.assertRaises(RuntimeError):
            boot.new_project(self.dest, "draft", "说明", "完成初稿")
        task = self.dest / "projects" / "draft" / "TASK.md"
        generated = task.read_bytes()
        task.write_bytes(b"user-edited task")
        with self.assertRaisesRegex(ValueError, "内容不同"):
            boot.new_project(self.dest, "draft", "说明", "完成初稿")
        self.assertEqual(task.read_bytes(), b"user-edited task")
        task.write_bytes(generated)
        project = boot.new_project(self.dest, "draft", "说明", "完成初稿")
        self.assertTrue((project / "project.json").is_file())

    def test_process_exit_before_and_after_activation_is_recoverable(self):
        body = """
import os,sys
from pathlib import Path
import workspace_bootstrap as boot
original = boot.publish_file
def crash_mid_file(root, name, payload, transaction):
    if name == "README.md":
        (transaction / "payload.part").write_bytes(b"interrupted")
        os._exit(73)
    original(root, name, payload, transaction)
if sys.argv[3] == "middle":
    boot.publish_file = crash_mid_file
else:
    boot.finish_transaction = lambda *_: os._exit(73)
boot.init_workspace(Path(sys.argv[1]), Path(sys.argv[2]))
"""
        for stage in ("middle", "end"):
            target = self.base / stage
            process = subprocess.run([sys.executable, "-B", "-X", "utf8", "-c", body, str(self.source),
                                      str(target), stage], cwd=ROOT, capture_output=True)
            self.assertEqual(process.returncode, 73, process.stderr)
            self.assertTrue(boot.transaction_for(target).is_dir())
            boot.init_workspace(self.source, target)
            self.assertTrue((target / "workspace.json").is_file())
            self.assertFalse(boot.transaction_for(target).exists())

    def test_protected_and_nonempty_destinations_are_preserved(self):
        self.dest.mkdir()
        note = self.dest / "已有笔记.md"
        note.write_bytes(b"preserve")
        with self.assertRaisesRegex(ValueError, "已存在"):
            boot.init_workspace(self.source, self.dest)
        self.assertEqual(list(self.dest.iterdir()), [note])
        for prefix in ("materials", "deliverables", "PrivateVault", "private-storage", ".git"):
            target = self.base / prefix / "new"
            with self.assertRaisesRegex(ValueError, "受保护"):
                boot.init_workspace(self.source, target)
            self.assertFalse(target.exists())

    def test_linked_parent_is_rejected(self):
        real = self.base / "elsewhere"
        real.mkdir()
        link = self.base / "alias"
        try:
            link.symlink_to(real, target_is_directory=True)
        except OSError:
            if os.name != "nt":
                self.skipTest("filesystem does not support directory links")
            # Windows usually permits a directory junction without developer mode.
            import _winapi
            _winapi.CreateJunction(str(real), str(link))
        with self.assertRaisesRegex(ValueError, "链接|重解析点"):
            boot.init_workspace(self.source, link / "new")
        self.assertEqual(list(real.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
