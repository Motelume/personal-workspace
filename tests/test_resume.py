import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import ws
from workspace_common import atomic_text,safe_child,validate_slug,workspace_lock


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        (self.root/"workspace.json").write_text('{"schema":1,"active":"alpha"}')
        for name in ("alpha","beta"):
            p=self.root/"projects"/name
            (p/"work").mkdir(parents=True)
            (p/"materials").mkdir()
            (p/"deliverables").mkdir()
            (p/"TASK.md").write_text(f"Goal for {name}")
            (p/"HANDOFF.md").write_text(f"Carry on with {name}")
            (p/"project.json").write_text(json.dumps(dict(schema=1,title=name,workflow="brief",inputs=[],methods=[])))

    def run_ws(self,*args):
        output=io.StringIO()
        with contextlib.redirect_stdout(output),contextlib.redirect_stderr(output):
            code=ws.main(["--root",str(self.root),*args])
        return code,output.getvalue()

    def test_new_process_can_resume_without_any_personal_platform(self):
        with patch.dict(os.environ,{},clear=True):
            code,summary=self.run_ws("resume")
        self.assertEqual(code,0)
        self.assertIn("Carry on with alpha",summary)
        self.assertNotIn("Carry on with beta",summary)

    def test_authoritative_selection_is_explicit_then_working_project_then_saved(self):
        original=Path.cwd()
        try:
            os.chdir(self.root/"projects/beta/work")
            self.assertIn("Goal for beta",self.run_ws("resume")[1])
            self.assertIn("Goal for alpha",self.run_ws("resume","alpha")[1])
        finally:os.chdir(original)
        self.assertEqual(self.run_ws("use","beta")[0],0)
        self.assertIn("Goal for beta",self.run_ws("resume")[1])

    def test_checkpoint_preserves_prior_text_and_requires_existing_evidence(self):
        p=self.root/"projects/alpha"
        args=["checkpoint","--project","alpha","--done","对照原始观察","--checked","核对六项","--next","核对新记录"]
        initial=(p/"HANDOFF.md").read_bytes()
        self.assertEqual(self.run_ws(*args,"--evidence","work/missing")[0],2)
        self.assertEqual(initial,(p/"HANDOFF.md").read_bytes())
        (p/"work/draft.md").write_text("evidence")
        self.assertEqual(self.run_ws(*args,"--evidence","work/draft.md","--decision","保留临时停用项")[0],0)
        note=(p/"HANDOFF.md").read_text(encoding="utf-8")
        self.assertTrue(note.startswith(initial.decode()))
        self.assertIn("work/draft.md",self.run_ws("resume")[1])
        self.assertEqual((self.root/"projects/beta/HANDOFF.md").read_text(),"Carry on with beta")

    def test_resume_flags_only_missing_files_from_the_latest_checkpoint(self):
        project = self.root / "projects/alpha"
        draft = project / "work/例会 纪要.md"
        earlier = project / "work/初校.md"
        checked = ["checkpoint", "--done", "完成校对", "--checked", "已核对会议记录",
                   "--next", "确认会议时间"]
        earlier.write_text("old", encoding="utf-8")
        draft.write_text("final", encoding="utf-8")
        self.assertEqual(self.run_ws(*checked, "--evidence", "work/初校.md")[0], 0)
        self.assertEqual(self.run_ws(*checked, "--evidence", "work/例会 纪要.md")[0], 0)
        note = project / "HANDOFF.md"
        initial = note.read_bytes()
        earlier.unlink()
        self.assertNotIn("最新交接的依据需要核对", self.run_ws("resume")[1])
        moved = draft.with_name("会期终稿.md")
        draft.rename(moved)
        code, report = self.run_ws("resume")
        self.assertEqual(code, 0, report)
        self.assertIn("找不到交接依据　work/例会 纪要.md", report)
        self.assertNotIn("找不到交接依据　work/初校.md", report)
        self.assertIn("确认会议时间", report)
        self.assertEqual(note.read_bytes(), initial)
        self.assertEqual(self.run_ws(*checked, "--evidence", "work/会期终稿.md")[0], 0)
        self.assertNotIn("最新交接的依据需要核对", self.run_ws("resume")[1])

    def test_resume_checks_evidence_before_compacting_and_ignores_fenced_examples(self):
        project = self.root / "projects/alpha"
        entries = [f"work/{'长名称' * 15}-{i}.md" for i in range(75)]
        for entry in entries:
            (project / entry).write_text("draft", encoding="utf-8")
        args = [arg for entry in entries for arg in ("--evidence", entry)]
        outcome = self.run_ws("checkpoint", "--done", "完成初校", "--checked", "备齐材料",
                              "--next", "读末尾的稿件", *args)
        self.assertEqual(outcome[0], 0, outcome[1])
        (project / entries[-1]).unlink()
        note = project / "HANDOFF.md"
        with note.open("a", encoding="utf-8") as stream:
            stream.write("\n```md\n## 接续记录 · 示例\n依据　`work/仅示例.md`\n```\n")
        code, report = self.run_ws("resume")
        self.assertEqual(code, 0, report)
        self.assertIn("找不到交接依据　" + entries[-1], report)
        self.assertNotIn("找不到交接依据　work/仅示例.md", report)

    def test_unknown_and_escaped_project_names_fail_without_creating_any_directory(self):
        original=set(self.root.rglob("*"))
        for name in ("../private","nul","X:/tmp","beta.","ghost"):
            code,_=self.run_ws("use",name)
            self.assertEqual(code,2,name)
        self.assertEqual(original,set(self.root.rglob("*")))

    def test_uncheckpointed_drafts_show_only_five_names_in_the_selected_project(self):
        folder=self.root/"projects/alpha/work"
        (folder/"topic").mkdir()
        for index in range(7):
            path=folder/"topic"/f"draft-{index}.md"
            path.write_text("this body should never be printed")
            os.utime(path,(1000+index,1000+index))
        (folder/".writing-part").write_text("hidden")
        (self.root/"projects/beta/work/another.md").write_text("another project")
        code,report=self.run_ws("resume","alpha")
        self.assertEqual(code,0)
        for number in range(2,7):
            self.assertIn(f"work/topic/draft-{number}.md",report)
        for omitted in ("draft-1.md","draft-0.md","another.md",".writing-part","this body"):
            self.assertNotIn(omitted,report)

    def test_changing_project_preserves_success_if_manually_edited_summary_is_broken(self):
        status=self.root/"STATUS.md"
        original="My own note\n<!-- workspace-status:begin -->\n"
        status.write_text(original,encoding="utf-8")
        code,report=self.run_ws("use","beta")
        self.assertEqual(code,0)
        self.assertEqual(json.loads((self.root/"workspace.json").read_text())["active"],"beta")
        self.assertIn("status --refresh",report)
        self.assertEqual(status.read_text(encoding="utf-8"),original)
        self.assertEqual(self.run_ws("status","--refresh")[0],2)

    def test_missing_input_reports_remedy_and_latest_valid_result_remains(self):
        p=self.root/"projects/alpha"
        (p/"project.json").write_text(json.dumps(dict(schema=1,title="alpha",workflow="analysis",inputs=["materials/missing.json"])))
        (p/"deliverables/v1").mkdir()
        (p/"deliverables/v1/receipt.json").write_text('{"created_at":"2026-01-01T09:00:00+08:00"}')
        summary=self.run_ws("resume")[1]
        self.assertIn("materials/missing.json",summary)
        self.assertIn("deliverables/v1",summary)
        self.assertIn("恢复",summary)

    def test_existing_release_overrides_initial_placeholder_on_resume(self):
        project=self.root/"projects/alpha"
        note=project/"HANDOFF.md"
        original="**当前状态**　已建项目。尚无本项目的正式成果。\n\n**下一步**　请执行首次交付。"
        note.write_text(original,encoding="utf-8")
        released=project/"deliverables/v1"
        released.mkdir()
        (released/"manifest.json").write_text('{"created_at":"2026-11-19T02:00:00+08:00"}')
        code,report=self.run_ws("resume")
        self.assertEqual(code,0)
        self.assertIn("先核验已保存的 v1",report)
        self.assertNotIn("尚无本项目的正式成果",report)
        self.assertNotIn("请执行首次交付",report)
        self.assertEqual(note.read_text(encoding="utf-8"),original)

    def test_tied_legacy_versions_require_a_choice_and_both_receipts_are_visible(self):
        project=self.root/"projects/alpha"
        for version in ("v9","v10"):
            folder=project/"deliverables"/version
            folder.mkdir()
            (folder/"manifest.json").write_text('{"created_at":"2026-11-19T02:00:00+08:00"}')
        code,report=self.run_ws("verify")
        self.assertEqual(code,2)
        self.assertIn("交付时间相同",report)
        overview=self.run_ws("resume")[1]
        for version in ("v9","v10"):
            self.assertIn(f"deliverables/{version}/manifest.json",overview)

    def publish_observations(self, other_input=None):
        project = self.root / "projects/alpha"
        (project / "materials/counts.txt").write_text("30", encoding="utf-8")
        (project / "work/summary.md").write_text("30", encoding="utf-8")
        args = ["register", "--input", "materials/counts.txt"]
        if other_input:
            (project / other_input).write_text("room map", encoding="utf-8")
            args.extend(["--input", other_input])
        self.assertEqual(self.run_ws(*args)[0], 0)
        code, message = self.run_ws("publish", "v1", "--file", "work/summary.md",
                                    "--source", "materials/counts.txt", "--check", "checked", "--note", "Monday")
        self.assertEqual(code, 0, message)
        return project

    def test_resume_distinguishes_registered_revisions_from_the_release_inputs(self):
        project = self.publish_observations()
        self.assertNotIn("未列入", self.run_ws("resume")[1])
        revised = self.root / "revised.txt"
        revised.write_text("10", encoding="utf-8")
        self.assertEqual(self.run_ws("import", str(revised), "--as", "revised/counts.txt")[0], 0)
        (project / "work/summary.md").write_text("in progress", encoding="utf-8")
        with patch("workspace_delivery.fingerprint", side_effect=AssertionError("resume hashed a file")):
            code, overview = self.run_ws("resume")
        self.assertEqual(code, 0, overview)
        self.assertIn("未列入 v1 凭据的登记材料　materials/revised/counts.txt", overview)
        self.assertIn("请判断这些材料是否影响本次任务", overview)
        code, verification = self.run_ws("verify", "v1")
        self.assertEqual(code, 0, verification)
        self.assertIn("工作稿已变化", verification)
        (project / "materials/counts.txt").write_text("27", encoding="utf-8")
        self.assertEqual(self.run_ws("verify", "v1")[0], 3)
        self.assertEqual((project / "deliverables/v1/summary.md").read_text(encoding="utf-8"), "30")

    def test_material_deliberately_excluded_before_release_gets_a_neutral_hint(self):
        self.publish_observations("materials/map.txt")
        code, overview = self.run_ws("resume")
        self.assertEqual(code, 0, overview)
        self.assertIn("未列入 v1 凭据的登记材料　materials/map.txt", overview)
        self.assertNotIn("新增", overview)
        self.assertNotIn("需要重新", overview)

    def test_tied_receipts_display_only_the_materials_missing_from_each_version(self):
        project = self.publish_observations("materials/map.txt")
        modern = json.loads((project / "deliverables/v1/manifest.json").read_text(encoding="utf-8"))
        legacy = project / "deliverables/old"
        legacy.mkdir()
        digest = "0" * 64
        receipt = {"schema": 1, "created_at": modern["created_at"],
                   "inputs": [{"path": "materials\\map.txt", "sha256": digest}],
                   "program": {"path": "analysis.py", "sha256": digest},
                   "outputs": {"report.md": digest}, "method": "count", "checks": {}}
        (legacy / "receipt.json").write_text(json.dumps(receipt), encoding="utf-8")
        code, overview = self.run_ws("resume")
        self.assertEqual(code, 0, overview)
        lines = {line for line in overview.splitlines() if "未列入" in line}
        self.assertEqual(lines, {"未列入 v1 凭据的登记材料　materials/map.txt",
                                 "未列入 old 凭据的登记材料　materials/counts.txt"})

    def test_incomplete_or_unsafe_receipt_cannot_produce_a_material_comparison(self):
        project = self.publish_observations("materials/map.txt")
        path = project / "deliverables/v1/manifest.json"
        original = json.loads(path.read_text(encoding="utf-8"))
        invalid = {**original, "sources": [{"path": "../outside.txt", "role": "material", "sha256": "0" * 64}]}
        for data in ({"created_at": original["created_at"]}, invalid):
            with self.subTest(data=data):
                path.write_text(json.dumps(data), encoding="utf-8")
                code, overview = self.run_ws("resume")
                self.assertEqual(code, 0, overview)
                self.assertIn("v1 的凭据无法用于比较材料清单", overview)
                self.assertIn("verify v1", overview)
                self.assertNotIn("未列入", overview)
                self.assertNotIn("outside.txt", overview)

    def test_long_handoff_keeps_next_action_and_tells_where_to_find_every_reference(self):
        note=self.root/"projects/alpha/HANDOFF.md"
        paths=[f"work/evidence-{index:03d}.md" for index in range(48)]
        text="\n\n## 接续记录 · 2026-11-19T02:00:00+08:00\n\n已完成　查验\n\n已核验　"+"逐项对照"*800
        text+="\n\n依据　"+"、".join(f"`{path}`" for path in paths)+"\n\n下一步　检查最后一项并登记作者回执。"
        note.write_text(text,encoding="utf-8")
        report=self.run_ws("resume")[1]
        self.assertIn("48 份",report)
        self.assertIn("HANDOFF.md 最新交接",report)
        self.assertIn("下一步　检查最后一项并登记作者回执。",report)
        self.assertLess(len(report),2600)

    def test_named_decisions_survive_later_independent_checkpoints_and_retirement(self):
        base=["checkpoint","--done","完成本轮","--checked","已对照来源","--next","核对最后一稿"]
        for key,decision in (("口径","逐项计数"),("装订","分册"),("装订","按月合并"),("命名","保留编号")):
            self.assertEqual(self.run_ws(*base,"--decision-key",key,"--decision",decision)[0],0)
        self.assertEqual(self.run_ws(*base,"--retire-decision","命名")[0],0)
        self.assertEqual(self.run_ws(*base)[0],0)
        report=self.run_ws("resume")[1]
        for active in ("逐项计数","按月合并"):
            self.assertIn(active,report)
        for old in ("分册","保留编号"):
            self.assertNotIn(old,report)
        audit=self.run_ws("decisions")[1]
        self.assertIn("分册",audit)
        self.assertIn("取消",audit)

    def test_no_partial_note_after_replace_failure(self):
        p=self.root/"projects/alpha/HANDOFF.md"
        with patch.object(Path,"replace",side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):atomic_text(p,"new note")
        self.assertEqual(p.read_text(),"Carry on with alpha")
        self.assertFalse(list(p.parent.glob(".writing-*")))

    def test_regular_project_identifiers_can_be_chinese(self):
        self.assertEqual(validate_slug("图书讨论-2"),"图书讨论-2")
        for name in ("CON.txt","dir/../out","name ","nul","x:y"):
            with self.assertRaises(ValueError):safe_child(self.root,name)
