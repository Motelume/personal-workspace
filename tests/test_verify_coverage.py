"""Resume a project and verify historical results after a registered input changes."""
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class VerifyCoverageTests(unittest.TestCase):
    def test_verify_historical_version_after_revision(self):
        with tempfile.TemporaryDirectory(prefix="ws-verify-coverage-") as temporary:
            base = Path(temporary).resolve()
            root = base / "workspace"
            project = root / "projects/tickets"

            def cli(*args, cwd=None, engine=None):
                result = subprocess.run(
                    [sys.executable, "-X", "utf8", "-B", str((engine or root) / "ws.py"), *map(str, args)],
                    cwd=cwd or root, capture_output=True, encoding="utf-8", timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout

            cli("init", root, cwd=base, engine=ROOT)
            cli("new", "tickets", "--workflow", "analysis", "--goal", "按有效口径填报工单数")
            source = base / "tickets.csv"
            source.write_text("A\nA\nB\n", encoding="utf-8")
            cli("import", source, "--as", "first/tickets.csv")
            cli("checkpoint", "--done", "首批材料已登记", "--checked", "已点收三行",
                "--decision-key", "计数", "--decision", "按行计数", "--next", "生成初版")
            draft = project / "work/count.txt"
            draft.write_text("3\n", encoding="utf-8")
            cli("publish", "v1", "--file", "work/count.txt", "--registered", "--check", "逐行复核",
                "--note", "初版，共三行")
            cli("checkpoint", "--done", "已交付 v1", "--checked", "已核对原始清单",
                "--evidence", "deliverables/v1/count.txt", "--next", "收到终校后复核")
            archive = project / "deliverables/v1"
            before = {p.name: p.read_bytes() for p in archive.iterdir()}

            source.write_text("A\nA\nC\nC\n", encoding="utf-8")
            revision = "materials/revised/tickets.csv"
            cli("import", source, "--as", "revised/tickets.csv")
            cli("checkpoint", "--done", "收到终校", "--checked", "已点收四行",
                "--decision-key", "计数", "--decision", "按工单编号去重", "--evidence", revision,
                "--next", "对终校清单去重后再填报")
            cli("new", "other", "--workflow", "brief")
            work = project / "work"
            resume = cli("resume", cwd=work)
            self.assertIn(str(project), resume)
            active = resume.split("当前有效约定", 1)[1].split("完整约定与变更记录", 1)[0]
            self.assertIn("[计数] 按工单编号去重", active)
            self.assertNotIn("按行计数", active)
            self.assertIn("[计数] 交付时　按行计数", resume)
            coverage = "未列入 v1 凭据的登记材料　" + revision
            self.assertIn(coverage, resume)
            verification = cli("verify", "v1", cwd=work)
            self.assertIn("当前依据与交付时相符：1/1", verification)
            self.assertIn(coverage, verification)

            unique = set((project / revision).read_text(encoding="utf-8").splitlines())
            self.assertEqual(len(unique), 2)
            draft.write_text(f"{len(unique)}\n", encoding="utf-8")
            cli("publish", "v2", "--file", "work/count.txt", "--registered", "--check", "对照两稿后终校有两个编号",
                "--note", "按新口径核对两份输入", cwd=work)
            self.assertNotIn("未列入", cli("verify", cwd=work))
            self.assertIn(coverage, cli("verify", "v1", cwd=work))
            self.assertEqual({p.name: p.read_bytes() for p in archive.iterdir()}, before)


if __name__ == "__main__":
    unittest.main()
