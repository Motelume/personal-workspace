"""Access control, private and public backup tests in dedicated temporary roots."""
import json
import re
import subprocess
import sys
from test_ws2_runtime import Sandbox
from workspace_runtime import load, save


class Operations(Sandbox):
    def test_restored_receipts_are_inert_and_survive_another_backup(self):
        repo = self.base/"external"
        repo.mkdir()
        (repo/"AGENTS.md").write_text("PREVIOUS_INSTRUCTIONS", encoding="utf8")
        self.cli("link", "remote", repo, "--workflow", "code")
        self.cli("connect", "remote", "--client", "codex", "--apply", "--skip-sessions")
        receipt = (self.data/"backups/connections/remote.json").read_bytes()
        (self.root/"tests").mkdir()
        (self.root/"tests/test_portable.py").write_text("pass", encoding="utf8")
        (self.root/"tests/private.txt").write_text("exclude", encoding="utf8")
        old = self.root
        for dest in (self.base/"first", self.base/"second"):
            log = self.cli("maintenance", "backup", "--apply", cwd=old)
            key = re.search("backup-[a-f0-9]{12}", log)[0]
            self.cli("maintenance", "restore", key, "--dest", dest, "--apply", cwd=old)
            data = dest.with_name(dest.name+"-data")
            self.assertFalse((data/"backups/connections/remote.json").exists())
            self.assertNotIn("locations", json.loads((dest/"workspace.json").read_bytes()))
            saved, = (data/"recovery/connections").glob("remote-*.json")
            self.assertEqual(receipt, saved.read_bytes())
            links, = (data/"recovery").glob("locations-*.json")
            self.assertEqual(str(repo), json.loads(links.read_bytes())["locations"]["remote"])
            self.assertEqual("pass", (dest/"tests/test_portable.py").read_text())
            self.assertFalse((dest/"tests/private.txt").exists())
            old = dest

    def test_delegation(self):
        task = self.cli("records", "start", "验收代码").split()[0]
        def agent(op, name, *args, **kw):
            return self.cli("agent", op, name, "--task", task, *args, **kw)
        main = agent("lease", "codex", "--session", "owner", "--permission", "write", "--path", "work").split()[0]
        for index in range(3):
            result = agent("delegate", "claude", "--session", str(index), "--role", "reviewer",
                           "--parent", main, code=2 if index == 2 else 0)
            if index == 0:
                first = result.split()[0]
        def check(code=0):
            agent("validate", first, "--session", "0", "--target", "work/test", "--permission", "read", code=code)
        check()
        agent("validate", first, "--session", "0", "--target", "work/test", "--permission", "write", code=2)
        agent("validate", main, "--session", "owner", "--target", "materials/a", "--permission", "write", code=2)
        agent("lease", "doubao", "--session", "new", "--permission", "write", "--path", "work", code=2)
        agent("revoke", main)
        check(code=2)
        task = self.cli("records", "start", "记录").split()[0]
        ticket = agent("request", "hermes", "--session", "h", "--permission", "record").split()[0]
        agent("approve", ticket, code=2)
        agent("approve", ticket, "--confirm")
        agent("validate", ticket, "--session", "h", "--permission", "record")
        self.cli("records", "pause", task)
        agent("validate", ticket, "--session", "h", "--permission", "record", code=2)

    def test_expiry_and_scope(self):
        task = self.cli("records", "start", "改一份文件").split()[0]
        grant = self.cli("agent", "lease", "codex", "--task", task, "--session", "main").split()[0]
        rows = load(self.root, "audit/grants.json")
        rows[grant]["expires"] = "2000-01-01"
        save(self.data / "audit/grants.json", rows)
        self.cli("agent", "validate", grant, "--session", "main", "--task", task, "--permission", "read", code=2)
        self.cli("changes", "plan", "--task", task, "--path", "work/a.txt")
        (self.p / "work/a.txt").write_text("ok")
        self.cli("changes", "verify", "--task", task)
        (self.p / "work/b.txt").write_text("unexpected")
        self.assertIn("范围外", self.cli("changes", "verify", "--task", task, code=2))

    def test_private_new_destination(self):
        self.cli("connect", "report", "--apply", "--skip-sessions")
        self.cli("todo", "add", "项目私人事项")
        log = self.cli("maintenance", "backup", "--apply")
        key = re.search("backup-[a-f0-9]{12}", log)[0]
        self.cli("maintenance", "verify", key)
        new = self.base / "还原项目"
        self.cli("maintenance", "restore", key, "--dest", new, "--apply")
        self.assertIn("项目私人事项", self.cli("today", cwd=new))
        self.assertFalse((new / "projects/report/.codex/hooks.json").exists())
        self.cli("connect", "report", "--apply", "--skip-sessions", cwd=new)
        self.assertTrue(str(new).replace("\\", "/") in (new / "projects/report/AGENTS.md").read_text(encoding="utf8"))
        self.assertEqual((new / "projects/report/TASK.md").read_bytes(), (self.p / "TASK.md").read_bytes())
        self.cli("maintenance", "restore", key, "--dest", new, "--apply", code=2)
        archive = self.data / "backups/packages" / (key + ".zip")
        with archive.open("ab") as file:
            file.write(b"changed")
        self.cli("maintenance", "verify", key, code=2)

    def test_release_allowlist(self):
        self.cli("todo", "add", "PRIVATE-ONLY")
        self.cli("skill", "init", "my-skill", "--description", "PRIVATE-ONLY", "--apply")
        log = self.cli("release", "build", "--apply")
        key = re.search("release-[a-f0-9]{12}", log)[0]
        self.cli("release", "verify", key)
        dest = self.base / "public"
        self.cli("release", "sync", key, "--dest", dest, "--apply")
        for name in ("projects", "skills", "capabilities.json", ".local", "workspace.json"):
            self.assertFalse((dest / name).exists())
        for f in dest.rglob("*"):
            if f.is_file():
                self.assertNotIn(b"PRIVATE-ONLY", f.read_bytes())
        blank = self.base / "from-source"
        subprocess.run([sys.executable, "-B", "-X", "utf8", dest / "ws.py", "init", blank], cwd=dest,
                       check=True, capture_output=True)
        self.assertTrue((blank / "workspace.json").is_file())
        with (self.root / "AGENTS.md").open("a", encoding="utf8") as file:
            file.write('\nAPI_KEY="samplecredential0000"\n')
        self.cli("release", "build", "--apply", code=2)

    def test_maintenance(self):
        self.cli("setup")
        self.cli("summary")
        self.cli("health")
        self.cli("report", "refresh")
        self.cli("report", "status")
        self.cli("todo", "add", "更新")
        self.cli("report", "status", code=2)
        self.cli("integration", "mcp", "github", "--apply")
        self.assertIn("GITHUB_TOKEN", (self.data / "records/mcp/github.json").read_text())
        self.cli("integration", "notify", "测试", "--quiet", "--apply")
        self.assertEqual(json.loads(next((self.data / "records/notices").glob("*.json")).read_text(encoding="utf8"))["status"], "logged")
        (self.data / "cache/data").write_bytes(b"temp")
        self.cli("maintenance", "cache", "--apply")
        self.assertTrue(next((self.data / "backups").glob("cache-*/data")).exists())
        self.assertFalse((self.data / "cache/data").exists())
