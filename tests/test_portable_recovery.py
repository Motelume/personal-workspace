"""Rehearse private recovery in a brand-new path without reactivating host integrations."""
import json
import re

from test_ws2_runtime import Sandbox
from workspace_runtime import load, identity
from workspace_work import TASKS


class PortableRecovery(Sandbox):
    def restored(self):
        output = self.cli("maintenance", "backup", "--apply")
        key = re.search("backup-[a-f0-9]{12}", output)[0]
        self.cli("maintenance", "verify", key)
        dest = self.base / "恢复站 [2] & 验收"
        self.cli("maintenance", "restore", key, "--dest", dest, "--apply")
        return dest

    def write(self, folder):
        self.cli("connect", "report", "--client", "codex", "--apply", "--skip-sessions")
        event = dict(cwd=str(folder), session_id="lead", hook_event_name="PreToolUse",
                     tool_name="Write", tool_input=dict(file_path="work/alpha.txt", content="PRIVATE"))
        self.assertNotIn("deny", self.cli("hook", "codex", "report", stdin=json.dumps(event), cwd=folder))
        (folder / "work").mkdir(exist_ok=True)
        (folder / "work/alpha.txt").write_text("草稿", encoding="utf8")
        key, = load(self.root, TASKS)
        return key

    def test_new_backup_needs_program_files(self):
        (self.root / "ws.cmd").rename(self.root / "moved.cmd")
        self.assertIn("ws.cmd", self.cli("maintenance", "backup", "--apply", code=2))
        self.assertFalse((self.data / "backups/packages").exists())

    def test_internal_work_is_recoverable_after_restore(self):
        key = self.write(self.p)
        self.cli("records", "check", key, "--text", "旧位置核验过")
        original = (self.data / TASKS).read_bytes()
        dest = self.restored()
        fresh = dest / "projects/report"
        self.assertEqual("草稿", (fresh / "work/alpha.txt").read_text(encoding="utf8"))
        previous = self.root
        self.root = dest
        note = self.cli("records", "show", key)
        self.assertIn("--seen", note)
        self.assertIn("恢复", note)
        self.cli("records", "finish", key, code=2)
        self.cli("records", "recover", key, "--session", "restored", "--agent", "codex", "--project", "report",
                 "--seen", re.search("--seen ([0-9a-f]+)", note)[1], "--confirm-stopped", "--text", "确认原任务已停止")
        self.cli("records", "progress", key, "--text", "恢复完毕", "--next", "收尾")
        self.cli("records", "check", key, "--text", "新目录核验通过")
        self.cli("records", "finish", key)
        self.cli("health")
        self.assertEqual(original, (self.data / TASKS).read_bytes())
        self.assertNotEqual(previous, dest)

    def test_external_work_never_maps_to_the_internal_placeholder(self):
        repo = self.base / "external"
        repo.mkdir()
        self.cli("link", "report", repo)
        key = self.write(repo)
        dest = self.restored()
        self.assertEqual(load(dest, TASKS)[key]["location"], identity(str(repo)))
        self.root = dest
        self.assertNotIn("--seen", self.cli("records", "show", key))
        self.assertFalse((dest / "projects/report/work/alpha.txt").exists())
