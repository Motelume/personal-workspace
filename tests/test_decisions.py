import unittest

from workspace_decisions import decision_line, parse_decisions, render_decisions


def entry(number, *fields, date=None):
    date = date or f"2026-11-{number:02d}T09:00:00+08:00"
    return "\n\n".join((f"## 接续记录 · {date}", *fields, "下一步　复核草稿。")) + "\n\n"


class DecisionTests(unittest.TestCase):
    def test_ten_checkpoints_keep_independent_terms_and_only_explicit_replacement(self):
        early = "模拟退款按到账月份归集，保留原单编号。"
        old = "按部门分册。"
        replacement = "按月份合订。"
        distinct = "附件按活动编号去重。"
        note = entry(1, decision_line("", "退款口径", early))
        note += entry(2, decision_line(note, "交付版式", old))
        note += entry(3, "已完成　核对第一季度。")
        note += entry(4, "已完成　讨论是否改按月份合订。")
        note += entry(5, "决定与理由　拟下周演示新样张。")
        self.assertEqual(parse_decisions(note).active["交付版式"].text, old)
        note += entry(6, decision_line(note, "交付版式", replacement))
        note += entry(7, "已完成　补齐第二季度。")
        note += entry(8, "已完成　找到两份同名附件。")
        note += entry(9, decision_line(note, "附件去重", distinct))
        note += entry(10, "已核验　" + "\n".join(f"{i:03d}号逐项核对日期、编号和金额。" for i in range(500)))
        brief = render_decisions(note)
        for required in (early, replacement, distinct):
            self.assertIn(required, brief)
        self.assertNotIn(old, brief)
        self.assertIn("有效性未标注", brief)
        self.assertIn("2026-11-05", brief)
        self.assertNotIn("500", brief)
        history = render_decisions(note, full=True)
        self.assertIn("登记 [交付版式]　" + old, history)
        self.assertIn("替换 [交付版式]　" + replacement, history)

    def test_retire_requires_an_active_key_and_keeps_the_reason_in_history(self):
        note = entry(1, decision_line("", "Layout-1", "按组出册。"))
        note += entry(2, decision_line(note, "LAYOUT-1", "本轮交付已结束。", retire=True))
        self.assertEqual(parse_decisions(note).active, {})
        with self.assertRaisesRegex(ValueError, "当前没有"):
            decision_line(note, "layout-1", retire=True)
        self.assertNotIn("按组出册", render_decisions(note))
        self.assertIn("取消 [layout-1]　本轮交付已结束。", render_decisions(note, full=True))
        note += entry(3, decision_line(note, "layout-1", "新一轮采用单册。"))
        self.assertEqual(parse_decisions(note).active["layout-1"].text, "新一轮采用单册。")
        self.assertEqual(decision_line(note, "layout-1", retire=True), "取消约定 [layout-1]")

    def test_unkeyed_judgments_keep_dates_and_multiline_explanation_without_becoming_active(self):
        note = entry(1, "决定与理由　拟先按部门汇总。\n待数据组复核。", "已核验　已演示。")
        note += entry(2, "已完成　改为按月。", "决定与理由　新想法尚未确认。", "依据　草稿.md")
        parsed = parse_decisions(note)
        self.assertFalse(parsed.active)
        self.assertEqual([i.action for i in parsed.history], ["legacy", "legacy"])
        self.assertEqual(parsed.history[0].text, "拟先按部门汇总。\n待数据组复核。")
        overview = render_decisions(note, full=True)
        self.assertIn("2026-11-01T09:00:00+08:00　未具名历史判断", overview)
        self.assertIn("2026-11-02T09:00:00+08:00　未具名历史判断", overview)
        self.assertNotIn("已核验", overview)

    def test_only_checkpoint_fields_are_events_and_fenced_notes_remain_examples(self):
        note = "\ufeff# 原始记录\n具名约定 [草案]　示例。\n"
        note += entry(1, "已完成　手写格式举例。", "```text\n具名约定 [样例]　样例值。\n```",
                      "> 具名约定 [引文]　摘引。", "    取消约定 [草案]", decision_line("", "收据", "保留编号。"))
        note += "## 草稿区\n具名约定 [另一个样例]　草稿。"
        parsed = parse_decisions(note.replace("\n", "\r\n"))
        self.assertEqual(list(parsed.active), ["收据"])
        self.assertFalse(parsed.issues)

    def test_file_order_is_authoritative_across_repeated_or_earlier_timestamps(self):
        note = entry(4, decision_line("", "日期", "第一版。"))
        note += entry(4, decision_line(note, "日期", "第二版。"))
        note += entry(2, decision_line(note, "日期", "第三版。"))
        result = parse_decisions(note)
        self.assertEqual(result.active["日期"].text, "第三版。")
        self.assertEqual([event.action for event in result.history], ["set", "replace", "replace"])

    def test_short_keys_single_lines_and_empty_records(self):
        for key in ("", "带 空格", "x/y", "-x", "[x]", "字" * 33, None):
            with self.subTest(key=key), self.assertRaises(ValueError):
                decision_line("", key, "内容")
        for content in ("", "  ", "一行\n下一行", " \r", "多\u2028行", "制\t表符"):
            with self.subTest(content=content), self.assertRaises(ValueError):
                decision_line("", "键", content)
        self.assertEqual(render_decisions("# 纯手写文本"), "")
        self.assertIn("尚无", render_decisions("# 纯手写文本", full=True))

    def test_malformed_manual_fields_are_visible_without_removing_valid_terms(self):
        note = entry(1, "具名约定 [退 账]　错误键。" , "取消约定 [不存在]", "具名约定 [还没有值]",
                     decision_line("", "留档", "保留原件。"))
        view = parse_decisions(note)
        self.assertEqual(len(view.issues), 3)
        self.assertIn("保留原件", render_decisions(note))
        self.assertIn("共 3 处", render_decisions(note))
        self.assertEqual(render_decisions(note, full=True).count("HANDOFF.md 第"), 3)

    def test_summary_bounds_each_rule_and_full_view_preserves_all_values(self):
        text = "规则很长。" * 40 + "终止条件在此。"
        note = entry(1, decision_line("", "方法", text))
        for i in range(18):
            note += entry(2, decision_line(note, f"口径{i}", f"本地约定{i}"))
        summary = render_decisions(note)
        self.assertIn("[方法]", summary)
        self.assertNotIn("终止条件在此", summary)
        for i in range(18):
            self.assertIn(f"[口径{i}]", summary)
        self.assertIn("终止条件在此", render_decisions(note, full=True))


if __name__ == "__main__":
    unittest.main()
