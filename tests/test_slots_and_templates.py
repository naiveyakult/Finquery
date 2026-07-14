from __future__ import annotations

import unittest

from iwencai_augmentation.slots import delexicalize, identify_slots, parse_record, skeleton_norm
from iwencai_augmentation.templates import build_template_library
from iwencai_augmentation.values import build_value_pools


class SlotTests(unittest.TestCase):
    def test_longest_match_and_repeated_slots_are_numbered(self) -> None:
        query = "2026年5月28日和2026年5月29日，沪深A股主力净流入大于10亿"
        slots = identify_slots(query)
        values = {(slot.slot_type, slot.value) for slot in slots}
        self.assertIn(("市场范围", "沪深A股"), values)
        self.assertIn(("指标", "主力净流入"), values)
        skeleton = delexicalize(query, slots)
        self.assertIn("{时间点1}", skeleton)
        self.assertIn("{时间点2}", skeleton)
        self.assertNotIn("{时间点}", skeleton)

    def test_aliases_are_normalized(self) -> None:
        slots = identify_slots("筛选成交金额大于30亿且站上5日线、五日均线的股票")
        normalized = {(slot.slot_type, slot.normalized_value) for slot in slots}
        self.assertIn(("指标", "成交额"), normalized)
        self.assertIn(("指标", "MA5"), normalized)
        self.assertFalse(any(slot.slot_type == "时间范围" and slot.value == "五日" for slot in slots))

    def test_skeleton_normalization_removes_politeness_not_action(self) -> None:
        normalized = skeleton_norm("请问帮我筛选{市场范围}股票？")
        self.assertEqual(normalized, "筛选{市场范围}股票")

    def test_common_stock_name_boundary_is_recognized(self) -> None:
        slots = identify_slots("查询贵州茅台的成交额并统计宁德时代的涨幅")
        names = [slot.value for slot in slots if slot.slot_type == "股票名称"]
        self.assertEqual(names, ["贵州茅台", "宁德时代"])


class TemplateAndPoolTests(unittest.TestCase):
    def test_templates_group_by_action_slots_and_risk(self) -> None:
        rows = [
            {"c": "01", "n": "复杂取数计算类", "q": "近5日换手率大于10%的A股有哪些？"},
            {"c": "01", "n": "复杂取数计算类", "q": "近10日换手率大于5%的A股有哪些？"},
        ]
        parsed = [parse_record(row, index) for index, row in enumerate(rows, 1)]
        templates = build_template_library(parsed)
        self.assertEqual(len(templates), 1)
        self.assertEqual(templates[0]["support_count"], 2)
        self.assertEqual(templates[0]["sub_task_type"], "多条件筛选")

    def test_value_pool_preserves_provenance_and_normalization(self) -> None:
        row = {"c": "01", "n": "复杂取数计算类", "q": "筛选成交金额大于30亿的A股"}
        pools = build_value_pools([parse_record(row, 1)])
        metric = next(item for item in pools["指标值池"] if item["value"] == "成交额")
        self.assertEqual(metric["count"], 1)
        self.assertEqual(metric["source_query_ids"], ["Q000001"])

    def test_source_ids_are_normalized_to_strings(self) -> None:
        rows = [
            {"c": "01", "n": "复杂取数计算类", "q": "近5日涨停股票有哪些", "case_id": 1},
            {"c": "01", "n": "复杂取数计算类", "q": "近10日涨停股票有哪些", "case_id": "A"},
        ]
        parsed = [parse_record(row, index) for index, row in enumerate(rows, 1)]
        self.assertEqual([row["source_query_id"] for row in parsed], ["1", "A"])
        build_template_library(parsed)


if __name__ == "__main__":
    unittest.main()
