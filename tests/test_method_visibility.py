"""Two count methods may both be valid for the same registered records."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import ws
from workspace_bootstrap import init_workspace
from workspace_delivery import method_scope_notes


class MethodVisibilityTests(unittest.TestCase):
    def test_published_methods_explain_two_counts_without_disqualifying_either_version(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve() / "计数工作区"
            init_workspace(ws.ENGINE, root)

            def cli(*args):
                result = subprocess.run([sys.executable, "-B", "-X", "utf8", str(root / "ws.py"), *args],
                                        cwd=root, capture_output=True, encoding="utf-8", timeout=30)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout

            cli("new", "counts", "--workflow", "analysis")
            project = root / "projects/counts"
            records = "materials/ids.txt"
            rows, distinct = "work/row.py", "work/distinct.py"
            (project / records).write_text("A\nA\nB\n", encoding="utf-8")

            def run_method(path, formula):
                script = project / path
                script.write_text("import sys\nfrom pathlib import Path\n"
                                  "ids = Path(sys.argv[1]).read_text(encoding='utf-8').splitlines()\n"
                                  f"print({formula})\n", encoding="utf-8")
                result = subprocess.check_output([sys.executable, "-B", str(script), str(project / records)],
                                                 encoding="utf-8", timeout=30)
                script.with_suffix(".txt").write_text(result, encoding="utf-8")
                return result.strip()

            self.assertEqual(run_method(rows, "len(ids)"), "3")
            cli("register", "--input", records, "--method", rows)
            cli("checkpoint", "--done", "收到编号", "--checked", "三行均有编号", "--next", "按问题选用指标",
                "--decision-key", "范围", "--decision", "采用表中全部记录")
            cli("publish", "v1", "--file", "work/row.txt", "--registered",
                "--check", "人工数得三行", "--note", "记录行数")
            v1 = project / "deliverables/v1"
            first_files = [project / records, project / rows, *v1.iterdir()]
            first_bytes = {p: p.read_bytes() for p in first_files}
            v1_used = "v1 凭据列明的方法　" + rows
            self.assertIn(v1_used, cli("verify", "v1"))

            self.assertEqual(run_method(distinct, "len(set(ids))"), "2")
            cli("register", "--method", distinct)
            v1_other = "项目另有登记方法，v1 凭据未列入　" + distinct
            history = cli("verify", "--history")
            opening = history.split("指纹通过且登记材料", 1)[0]
            for display in (cli("resume", "counts"), cli("verify", "v1"), opening):
                self.assertIn(v1_used, display)
                self.assertIn(v1_other, display)
            self.assertIn(str(v1 / "row.txt"), opening)
            self.assertIn("指纹通过且登记材料与具名约定相符的版本　v1", history.splitlines())

            cli("publish", "v2", "--file", "work/distinct.txt", "--source", records, "--source", distinct,
                "--check", "列举不同编号 A、B", "--note", "不同编号数")
            history = cli("verify", "--history")
            overview, details = history.split("\n交付凭据　deliverables/", 1)
            v2_used = "v2 凭据列明的方法　" + distinct
            v2_other = "项目另有登记方法，v2 凭据未列入　" + rows
            for display in (cli("resume", "counts"), cli("verify", "v2"), overview, details):
                self.assertIn(v2_used, display)
                self.assertIn(v2_other, display)
            self.assertIn("指纹通过且登记材料与具名约定相符的版本　v2、v1", overview.splitlines())
            self.assertIn("这些相符版本使用的方法不同", overview)
            self.assertIn(v1_used, details)
            self.assertIn(v1_other, details)
            for version, path in (("v1", rows), ("v2", distinct)):
                row = next(line for line in overview.splitlines() if line.startswith("  " + version + "　"))
                self.assertIn(path, row)
                receipt = json.loads((project / "deliverables" / version / "manifest.json").read_bytes())
                self.assertEqual([s["path"] for s in receipt["sources"]], [records, path])
                self.assertEqual(receipt["decision_snapshot"], {"范围": "采用表中全部记录"})
            self.assertEqual({p: p.read_bytes() for p in first_bytes}, first_bytes)
            self.assertEqual((v1 / "row.txt").read_text(encoding="utf-8").strip(), "3")
            self.assertEqual((project / "deliverables/v2/distinct.txt").read_text(encoding="utf-8").strip(), "2")

    def test_method_notes_respect_full_paths_platform_case_and_display_limit(self):
        self.assertEqual(method_scope_notes("v1", (), ()), [])
        names = ["old/count.py", "work/count.py", "work/other.py"]
        lines = method_scope_notes("v1", (), names, limit=2)
        self.assertIn("v1 凭据未列方法文件。", lines)
        self.assertIn("old/count.py、work/count.py", lines[-1])
        self.assertNotIn("work/other.py", lines[-1])
        self.assertIn("共 3 份", lines[-1])
        other = method_scope_notes("v1", ("old/count.py",), ["old\\count.py", "work/count.py"])
        self.assertEqual(other[-1], "项目另有登记方法，v1 凭据未列入　work/count.py")
        case = method_scope_notes("v1", ("work/count.py",), ["WORK/count.py"])
        self.assertEqual(len(case), 1 if Path("work") == Path("WORK") else 2)


if __name__ == "__main__":
    unittest.main()
