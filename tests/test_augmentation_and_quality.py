from __future__ import annotations

import re
import unittest

from iwencai_augmentation.augmentation import generate_candidates
from iwencai_augmentation.quality import evaluate_candidate
from iwencai_augmentation.slots import parse_record
from iwencai_augmentation.templates import build_template_library
from iwencai_augmentation.values import build_value_pools


def candidate(source: str, synthetic: str, augmentation_type: str = "slot_substitution") -> dict:
    return {
        "source_query_id": "Q000001",
        "source_query": source,
        "synthetic_query": synthetic,
        "category_id": "01",
        "category_name": "复杂取数计算类",
        "template_id": "T0001",
        "skeleton": "{时间范围}{指标}{比较关系}{阈值}的{市场范围}",
        "slots": {"时间范围": ["近5日"], "指标": ["成交额"], "比较关系": ["大于"], "阈值": ["30亿"], "市场范围": ["A股"]},
        "augmentation_type": augmentation_type,
        "slot_value_source": {"阈值": "observed_slot_value_pool"},
        "risk_level": "low",
    }


class AugmentationTests(unittest.TestCase):
    def test_safe_augmentation_types_are_generated(self) -> None:
        queries = [
            "近5日换手率大于10%的A股有哪些？",
            "近10日换手率大于5%的A股有哪些？",
            "近5日换手率大于10%，且主力净流入为正的A股有哪些？",
            "今日涨停股票有哪些？",
            "昨日涨停且量比大于1的A股有哪些？",
        ]
        parsed = [parse_record({"c": "01", "n": "复杂取数计算类", "q": query}, index) for index, query in enumerate(queries, 1)]
        candidates = generate_candidates(parsed, build_template_library(parsed), build_value_pools(parsed), seed=20260710)
        kinds = {row["augmentation_type"] for row in candidates}
        self.assertEqual(kinds, {
            "paraphrase_same_slots",
            "slot_substitution",
            "time_perturbation",
            "output_format_expansion",
            "condition_composition",
        })
        composed = [row for row in candidates if row["augmentation_type"] == "condition_composition"]
        self.assertTrue(all(row["risk_level"] == "medium" for row in composed))
        self.assertTrue(all(row["composed_condition_count"] <= 3 for row in composed))
        semantic_substitutions = [
            row for row in candidates
            if row["augmentation_type"] == "slot_substitution" and row.get("substituted_slot_type") in {"指标", "比较关系"}
        ]
        self.assertTrue(all(row["risk_level"] == "medium" for row in semantic_substitutions))
        expansions = [row["synthetic_query"] for row in candidates if row["augmentation_type"] == "output_format_expansion"]
        self.assertFalse(any("；，" in query or "。，" in query for query in expansions))
        self.assertTrue(all("股票代码、股票简称" in query for query in expansions))
        self.assertFalse(any("相关指标" in query or "涨跌幅和成交额" in query for query in expansions))

    def test_ambiguous_normalization_is_never_high_confidence(self) -> None:
        parsed = [parse_record({"c": "01", "n": "复杂取数计算类", "q": "4月17日多头排列不要ST"}, 1)]
        candidates = generate_candidates(parsed, build_template_library(parsed), build_value_pools(parsed), seed=20260710)
        self.assertTrue(candidates)
        self.assertTrue(all(row["risk_level"] in {"medium", "high"} for row in candidates))

    def test_structured_range_is_not_mutated_one_boundary_at_a_time(self) -> None:
        parsed = [parse_record({"c": "01", "n": "复杂取数计算类", "q": "4月17日换手率5%-10%，4月17日多头排列不要ST"}, 1)]
        record = parsed[0]
        self.assertIn("技术信号", record["slot_signature"])
        self.assertIn("排除条件", record["slot_signature"])
        candidates = generate_candidates(parsed, build_template_library(parsed), build_value_pools(parsed), seed=20260710)
        self.assertFalse(any("10%至10%" in row["synthetic_query"] for row in candidates))

    def test_exclusion_substitution_never_duplicates_an_existing_exclusion(self) -> None:
        queries = [
            "筛选换手率大于5%不要北交所不要科创板不要ST的股票",
            "筛选换手率大于8%排除创业板的股票",
        ]
        parsed = [parse_record({"c": "01", "n": "复杂取数计算类", "q": query}, index) for index, query in enumerate(queries, 1)]
        candidates = generate_candidates(parsed, build_template_library(parsed), build_value_pools(parsed), seed=20260710)
        for row in candidates:
            self.assertNotIn("科创板、科创板", row["synthetic_query"])
            self.assertNotIn("北交所、北交所", row["synthetic_query"])
            self.assertNotIn("ST、ST", row["synthetic_query"])

    def test_substitutions_preserve_semantic_families(self) -> None:
        queries = [
            "近三日MACD零轴金叉的股票有哪些？",
            "近三日KDJ金叉的股票有哪些？",
            "40日80日160日均线粘合的股票有哪些？",
            "当天五日均线十日均线20日均线多头排列，请选股",
            "近一个月涨停股票有哪些？",
            "排除创业板的涨停股票有哪些？",
            "剔除ST的涨停股票有哪些？",
        ]
        parsed = [parse_record({"c": "01", "n": "复杂取数计算类", "q": query}, index) for index, query in enumerate(queries, 1)]
        candidates = generate_candidates(parsed, build_template_library(parsed), build_value_pools(parsed), seed=20260710)
        substitutions = [row["synthetic_query"] for row in candidates if row["augmentation_type"] == "slot_substitution"]
        self.assertFalse(any("竞价金额零轴" in query for query in substitutions))
        self.assertFalse(any("一月80日160日均线" in query for query in substitutions))
        self.assertFalse(any(re.search(r"\d{5,}日均线", query) for query in substitutions))
        self.assertFalse(any("排除剔除ST" in query for query in substitutions))


class QualityTests(unittest.TestCase):
    def test_metric_unit_mismatch_is_rejected(self) -> None:
        row = candidate("近5日成交额大于30亿的A股", "近5日成交额大于30%的A股")
        result = evaluate_candidate(row, set())
        self.assertFalse(result["is_valid"])
        self.assertIn("metric_threshold_unit_mismatch", result["reject_reasons"])

    def test_investment_advice_is_never_high_confidence(self) -> None:
        row = candidate("今日涨停股票有哪些？", "推荐买入今日涨停股票")
        result = evaluate_candidate(row, set())
        self.assertFalse(result["is_valid"])
        self.assertEqual(result["risk_level"], "high")
        self.assertIn("investment_advice_or_prediction", result["reject_reasons"])

    def test_duplicate_and_unfilled_slot_are_rejected(self) -> None:
        row = candidate("近5日换手率大于10%的A股", "近10日{指标}大于5%的A股")
        result = evaluate_candidate(row, {row["synthetic_query"]})
        self.assertFalse(result["is_valid"])
        self.assertIn("duplicate_synthetic_query", result["reject_reasons"])
        self.assertIn("unfilled_slot_marker", result["reject_reasons"])

    def test_descending_numeric_range_and_indicator_context_are_rejected(self) -> None:
        descending = candidate("连续红柱少于7根", "连续红柱少于30至14根")
        result = evaluate_candidate(descending, set())
        self.assertFalse(result["is_valid"])
        self.assertIn("invalid_numeric_range", result["reject_reasons"])

        mismatch = candidate("近三日MACD零轴金叉的股票", "近三日竞价金额零轴金叉的股票")
        result = evaluate_candidate(mismatch, set())
        self.assertFalse(result["is_valid"])
        self.assertIn("indicator_context_mismatch", result["reject_reasons"])

    def test_output_slots_are_reparsed_from_synthetic_query(self) -> None:
        row = candidate("近5日成交额大于30亿的A股", "近10日成交额大于30亿的A股", "time_perturbation")
        result = evaluate_candidate(row, set())
        self.assertEqual(result["slots"]["时间范围"], ["近10日"])

    def test_hyphenated_date_is_not_a_descending_range(self) -> None:
        row = candidate("2026-05-27涨停股票有哪些", "2026-05-28涨停股票有哪些", "time_perturbation")
        result = evaluate_candidate(row, set())
        self.assertNotIn("invalid_numeric_range", result["reject_reasons"])

    def test_every_metric_threshold_clause_is_validated(self) -> None:
        row = candidate(
            "换手率大于10%且成交额大于30亿的股票有哪些",
            "换手率大于10%且成交额大于30%的股票有哪些",
        )
        result = evaluate_candidate(row, set())
        self.assertFalse(result["is_valid"])
        self.assertIn("metric_threshold_unit_mismatch", result["reject_reasons"])

    def test_percentage_range_with_units_is_checked_for_descending_bounds(self) -> None:
        row = candidate("筛选换手率5%-10%的股票", "筛选换手率10%至5%的股票")
        result = evaluate_candidate(row, set())
        self.assertFalse(result["is_valid"])
        self.assertIn("invalid_numeric_range", result["reject_reasons"])

    def test_synthetic_semantics_requiring_review_cannot_remain_low_risk(self) -> None:
        row = candidate(
            "筛选换手率大于5%并排除北交所、科创板和ST的股票",
            "筛选换手率大于5%，且排除科创板、科创板和ST的股票。",
        )
        result = evaluate_candidate(row, set())
        self.assertEqual(result["synthetic_semantics"]["normalization_status"], "待审核")
        self.assertEqual(result["risk_level"], "medium")
        self.assertTrue(result["need_human_review"])
        self.assertEqual(result["conditions"], result["synthetic_semantics"]["conditions"])
        self.assertEqual(result["exclusions"], result["synthetic_semantics"]["exclusions"])


if __name__ == "__main__":
    unittest.main()
