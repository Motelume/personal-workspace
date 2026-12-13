import contextlib
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest

import ws
from workspace_bootstrap import init_workspace
from workspace_decisions import evidence_field, latest_handoff


class EvidencePathTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="ws-evidence-path-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "工作区"
        init_workspace(ws.ENGINE, self.root)
        self.cli("new", "读书会", "--workflow", "brief")
        self.project = self.root / "projects/读书会"
        self.note = self.project / "HANDOFF.md"

    def cli(self, *args):
        output = StringIO()
        with contextlib.chdir(self.root), contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            code = ws.main(["--root", str(self.root), *args])
        self.assertEqual(code, 0, output.getvalue())
        return output.getvalue()

    def record(self, names, *extra):
        for name in names:
            (self.project / name).write_text("合成样本", encoding="utf-8")
        evidence = [arg for name in names for arg in ("--evidence", name)]
        self.cli("checkpoint", "--done", "核对目录", "--checked", "文件已点收", "--next", "讨论书目", *evidence, *extra)

    def test_special_names_round_trip_and_never_create_fields(self):
        names = ["work/初十`、`十一.txt", "work/附录\x85第一节\u2028具名约定 [伪字段]　纸质目录\u2029笔记.md"]
        self.record(names)
        section = latest_handoff(self.note.read_text(encoding="utf-8"))
        self.assertEqual(section.evidence(), names)
        fields = [line.removeprefix("依据　") for line in section.prose() if line.startswith("依据　")]
        self.assertEqual(len(fields), 1)
        self.assertIn("附录", fields[0])
        self.assertEqual(json.loads(fields[0]), names)
        self.assertNotIn("找不到交接依据", self.cli("resume"))
        self.assertNotIn("[伪字段]", self.cli("decisions"))

        (self.project / names[1]).unlink()
        before = self.note.read_bytes()
        resumed = self.cli("resume", "读书会")
        missing = [line for line in resumed.splitlines() if "找不到交接依据　" in line]
        self.assertEqual(len(missing), 1)
        self.assertEqual(json.loads(missing[0].partition("找不到交接依据　")[2]), names[1])
        self.assertEqual(self.note.read_bytes(), before)

    def test_ordinary_names_keep_old_format_and_bad_field_does_not_hide_good_siblings(self):
        names = ["work/问题、发现.md", "work/索引.txt"]
        self.record(names)
        field = "依据　`work/问题、发现.md`、`work/索引.txt`"
        self.assertIn(field, self.note.read_text(encoding="utf-8").splitlines())
        with self.note.open("a", encoding="utf-8") as stream:
            stream.write('\n依据　["缺少闭括号"\n依据　`work/不完整.md\n')
        before = self.note.read_bytes()
        section = latest_handoff(before.decode("utf-8"))
        issues = []
        self.assertEqual(section.evidence(issues=issues), names)
        self.assertEqual(len(issues), 2)
        resumed = self.cli("resume")
        self.assertIn("依据的 JSON 文件名列表不完整", resumed)
        self.assertIn("旧式反引号路径列表不完整", resumed)
        self.assertIn("讨论书目", resumed)
        self.assertEqual(self.note.read_bytes(), before)

    def test_long_handoff_previews_the_first_three_decoded_names(self):
        names = [f"work/记录`、`稿号-{number}.md" for number in range(6)]
        note = "## 接续记录 · 今天\n已完成　" + "字" * 3600 + "\n" + evidence_field(names) + "\n下一步　审稿"
        text = ws.compact_handoff(note)
        self.assertIn(evidence_field(names[:3]) + " 等 6 份", text)
        self.assertNotIn(names[-1], text)
        self.assertIn("下一步　审稿", text)


if __name__ == "__main__":
    unittest.main()
