"""Exercise the opening of the history report with actual published files."""
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ws
import workspace_delivery


class HistoryShortcutTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-history-shortcut-")
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "分刊 工作区"
        self.cli("init", self.root, tool=ws.ENGINE, cwd=self.base)
        self.cli("new", "合订本", "--workflow", "brief")
        self.first = "materials/一季度.csv"
        second = "materials/二季度.csv"
        (self.project / self.first).write_text("站点,件数\n甲,5\n乙,8\n", encoding="utf-8")
        (self.project / second).write_text("站点,件数\n甲,3\n乙,6\n", encoding="utf-8")
        self.cli("register", "--input", self.first, "--input", second)
        self.cli("checkpoint", "--done", "核对两季度", "--checked", "共22件", "--decision-key", "单位",
                 "--decision", "按件计", "--next", "审阅两期合订本")
        self.output = "两期 合订 [核准].md"
        self.publish("完整报告", self.output, "两期共22件", "--registered")

    @property
    def project(self):
        return self.root / "projects/合订本"

    def cli(self, *args, tool=None, cwd=None):
        tool = tool or self.root
        command = [str(tool / "ws.cmd")] if os.name == "nt" else [sys.executable, str(tool / "ws.py")]
        result = subprocess.run([*command, *map(str, args)], cwd=cwd or self.root,
                                env=dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1"),
                                capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

    def publish(self, version, filename, text, *sources):
        (self.project / "work" / filename).write_text(text, encoding="utf-8")
        self.cli("publish", version, "--file", "work/" + filename, *sources, "--check", text, "--note", version)

    @staticmethod
    def opening(report):
        overview = report.partition("\n交付凭据　deliverables/")[0]
        return "\n".join(overview.splitlines()[:10])

    def verify_while(self, change):
        read_version = workspace_delivery.check_version_details
        changed = False

        def check_then_edit(*args, **kwargs):
            nonlocal changed
            checked = read_version(*args, **kwargs)
            if not changed:
                change()
                changed = True
            return checked

        text = StringIO()
        with (redirect_stdout(text), redirect_stderr(text),
              patch.object(workspace_delivery, "check_version_details", check_then_edit)):
            code = ws.main(["--root", str(self.root), "verify", "--history", "--project", "合订本"])
        self.assertEqual(code, 0, text.getvalue())
        self.assertTrue(changed, "The interleaved action did not run")
        return text.getvalue()

    def test_first_ten_lines_locate_the_only_matching_archive_after_twelve_newer_special_editions(self):
        for number in range(1, 13):
            self.publish(f"专题{number:02}", "一期专题.md", f"专题 {number}：一期13件", "--source", self.first)
        sealed = self.project / "deliverables/完整报告" / self.output
        first_screen = self.opening(self.cli("verify", "--history", "--project", "合订本"))
        self.assertIn(str(sealed), first_screen)
        self.assertEqual(sealed.read_text(encoding="utf-8"), "两期共22件")
        self.assertNotIn(str(self.project / "work" / self.output), first_screen)
        self.publish("增订报告", "补订.md", "两季均在，增补索引", "--registered")
        self.publish("专刊", "一期专题.md", "只讨论一期的13件", "--source", self.first)
        latest = self.opening(self.cli("verify", "--history", "--project", "合订本"))
        self.assertIn(str(self.project / "deliverables/增订报告/补订.md"), latest)
        self.assertNotIn(str(sealed), latest)

    def test_overlapping_receipt_times_do_not_select_one_of_two_matching_files(self):
        self.publish("增订报告", "补订.md", "保留两期原件，另附索引", "--registered")
        stamps = {"完整报告": "2026-11-24T13:40:00+08:00", "增订报告": "2026-11-24T13:40:00.730010+08:00"}
        for version, stamp in stamps.items():
            receipt = self.project / "deliverables" / version / "manifest.json"
            data = json.loads(receipt.read_bytes())
            data["created_at"] = stamp
            receipt.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        first_screen = self.opening(self.cli("verify", "--history"))
        self.assertIn("完整报告", first_screen)
        self.assertIn("增订报告", first_screen)
        self.assertRegex(first_screen, "无法.{0,15}(?:先后|最近|区分)|时间.{0,15}重叠")
        files = [self.project / "deliverables/完整报告" / self.output,
                 self.project / "deliverables/增订报告/补订.md"]
        self.assertNotEqual(sum(str(path) in first_screen for path in files), 1, first_screen)

    def test_changed_registrations_or_handoff_suppress_a_previously_matching_shortcut(self):
        original = self.root
        for change in ("材料", "约定"):
            with self.subTest(change=change):
                self.root = self.base / ("修改" + change)
                shutil.copytree(original, self.root)
                additional = "materials/补充说明.txt"
                (self.project / additional).write_text("尚在复核", encoding="utf-8")
                def update():
                    if change == "材料":
                        self.cli("register", "--input", additional)
                    else:
                        self.cli("checkpoint", "--done", "改为按箱复核", "--checked", "重新清点",
                                 "--decision-key", "单位", "--decision", "按箱计", "--next", "重做合订本")

                first_screen = self.opening(self.verify_while(update))
                self.assertRegex(first_screen, "重新核对|重新运行")
                self.assertNotIn(str(self.project / "deliverables/完整报告" / self.output), first_screen)

    def test_publication_during_verification_withdraws_the_old_shortcut_until_the_next_run(self):
        records = [self.project / name for name in ("project.json", "HANDOFF.md")]
        original = [path.read_bytes() for path in records]
        archives = self.project / "deliverables"
        old = archives / "完整报告" / self.output
        latest = archives / "增补核准/增补说明.md"
        (self.project / "work/增补说明.md").write_text("两期合计22件，增补了索引。", encoding="utf-8")

        def publish_revision():
            self.cli("publish", "增补核准", "--file", "work/增补说明.md", "--registered",
                     "--check", "已核对两期", "--note", "增补了索引")

        during = self.opening(self.verify_while(publish_revision))
        self.assertEqual([path.read_bytes() for path in records], original)
        self.assertRegex(during, r"(?:交付|版本|成果).{0,20}(?:变化|改变|有变|更新|增减|新增)")
        self.assertRegex(during, "重新核对|重新运行")
        self.assertNotIn(str(old), during)
        self.assertNotIn(str(latest), during)
        after = self.opening(self.cli("verify", "--history", "--project", "合订本"))
        self.assertIn(str(latest), after)
        self.assertNotIn(str(old), after)
        self.assertEqual(latest.read_text(encoding="utf-8"), "两期合计22件，增补了索引。")

        # A publisher still preparing a temporary directory has not released another version yet.
        pending = archives / ".pending-未发布"
        self.assertIn(str(latest), self.opening(self.verify_while(pending.mkdir)))


if __name__ == "__main__":
    unittest.main()
