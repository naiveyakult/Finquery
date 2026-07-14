from __future__ import annotations

import unittest

from iwencai_augmentation.normalization import normalize_query
from iwencai_augmentation.slots import parse_record


EXAMPLE = "4月17日量比3-5，4月17日换手率5%-10%，4月17日多头排列不要北交所不要科创板不要ST"


class QueryNormalizationTests(unittest.TestCase):
    def test_condition_only_query_is_completed_without_inventing_result_metrics(self) -> None:
        result = normalize_query(EXAMPLE, "Q000001")

        self.assertEqual(result["task_action"], "筛选")
        self.assertEqual(result["target_entity"], "股票")
        self.assertEqual(result["normalized_query"], "筛选4月17日量比在3至5之间、换手率在5%至10%之间、呈多头排列，且排除北交所、科创板和ST的股票。")
        self.assertEqual(result["requested_output_fields"], [])
        self.assertEqual(result["default_output_fields"], ["股票代码", "股票简称"])
        self.assertEqual(result["result_metrics"], [])
        self.assertEqual(result["output_field_source"], "system_default")

        self.assertEqual(len(result["conditions"]), 3)
        quantity_ratio, turnover, trend = result["conditions"]
        self.assertEqual(
            (quantity_ratio["date"], quantity_ratio["metric"], quantity_ratio["operator"], quantity_ratio["lower"], quantity_ratio["upper"], quantity_ratio["unit"]),
            ("4月17日", "量比", "between_inclusive", 3, 5, "number"),
        )
        self.assertEqual(
            (turnover["date"], turnover["metric"], turnover["operator"], turnover["lower"], turnover["upper"], turnover["unit"]),
            ("4月17日", "换手率", "between_inclusive", 5, 10, "percent"),
        )
        self.assertEqual((trend["date"], trend["signal"]), ("4月17日", "多头排列"))
        self.assertEqual([item["value"] for item in result["exclusions"]], ["北交所", "科创板", "ST"])
        self.assertEqual(result["normalization_status"], "待审核")
        self.assertIn("口径依赖:多头排列", result["review_reasons"])

    def test_repeated_same_date_is_not_classified_as_multi_date(self) -> None:
        record = parse_record({"c": "01", "n": "复杂取数计算类", "q": EXAMPLE}, 1)
        self.assertEqual(record["action_type"], "多条件筛选")
        self.assertEqual(record["unique_dates"], ["4月17日"])
        self.assertEqual(record["source_query"], EXAMPLE)
        self.assertEqual(record["working_query"], record["normalized_query"])

    def test_distinct_dates_remain_a_multi_date_comparison(self) -> None:
        query = "比较4月17日和4月18日的涨幅"
        record = parse_record({"c": "01", "n": "复杂取数计算类", "q": query}, 1)
        self.assertEqual(record["action_type"], "多日期对比")
        self.assertEqual(record["unique_dates"], ["4月17日", "4月18日"])

    def test_explicit_output_fields_are_separate_from_condition_metrics(self) -> None:
        result = normalize_query("筛选换手率大于5%的股票，表格输出股票代码、股票名称和换手率", "Q000001")
        self.assertEqual(result["requested_output_fields"], ["股票代码", "股票简称", "换手率"])
        self.assertEqual(result["default_output_fields"], [])
        self.assertEqual(result["result_metrics"], ["换手率"])
        self.assertEqual(result["output_field_source"], "user_explicit")

    def test_incompatible_range_units_are_rejected(self) -> None:
        result = normalize_query("筛选换手率5%-10亿的股票", "Q000001")
        self.assertEqual(result["normalization_status"], "拒绝")
        self.assertIn("区间单位不一致:换手率", result["review_reasons"])

    def test_descending_range_is_rejected(self) -> None:
        result = normalize_query("筛选换手率10%-5%的股票", "Q000001")
        self.assertEqual(result["normalization_status"], "拒绝")
        self.assertIn("区间下限大于上限:换手率", result["review_reasons"])

    def test_market_scope_is_preserved_when_query_is_rebuilt(self) -> None:
        result = normalize_query("筛选换手率大于5%的沪深A股", "Q000001")
        self.assertEqual(result["market_scopes"], ["沪深A股"])
        self.assertEqual(result["normalized_query"], "筛选换手率大于5%的沪深A股。")
        self.assertEqual(result["normalization_status"], "通过")

    def test_list_action_is_not_mistaken_for_an_output_clause(self) -> None:
        result = normalize_query("列出换手率大于5%的股票", "Q000001")
        self.assertEqual(len(result["conditions"]), 1)
        self.assertEqual(result["conditions"][0]["metric"], "换手率")
        self.assertEqual(result["requested_output_fields"], [])
        self.assertEqual(result["result_metrics"], [])
        self.assertEqual(result["normalization_status"], "通过")

    def test_output_fields_use_longest_non_overlapping_matches(self) -> None:
        result = normalize_query("筛选换手率大于5%的股票，输出总市值", "Q000001")
        self.assertEqual(result["requested_output_fields"], ["总市值"])
        self.assertEqual(result["result_metrics"], ["总市值"])

    def test_raw_query_preserves_internal_whitespace(self) -> None:
        raw = "  筛选 换手率大于5%的股票  "
        result = normalize_query(raw, "Q000001")
        self.assertEqual(result["raw_query"], raw)

    def test_subjective_unparsed_condition_requires_review(self) -> None:
        result = normalize_query("筛选形态较好的股票", "Q000001")
        self.assertEqual(result["normalization_status"], "待审核")
        self.assertIn("存在未结构化条件", result["review_reasons"])


if __name__ == "__main__":
    unittest.main()
