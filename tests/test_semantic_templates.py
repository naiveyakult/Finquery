from __future__ import annotations

import unittest

from iwencai_augmentation.semantic import build_semantic_record
from iwencai_augmentation.semantic_templates import (
    build_semantic_templates,
    generate_readable_variants,
    instantiate_template,
    validate_generated_variant,
)


class SemanticTemplateTests(unittest.TestCase):
    def test_same_ast_shape_groups_values_but_not_condition_count(self) -> None:
        records = [
            build_semantic_record("近5日换手率大于10%的A股有哪些", "Q1"),
            build_semantic_record("近10日成交额大于30亿的A股有哪些", "Q2"),
            build_semantic_record("近5日换手率大于10%且量比大于2的A股有哪些", "Q3"),
        ]
        templates = build_semantic_templates(records)
        self.assertEqual(sorted(template["support_count"] for template in templates), [1, 2])
        grouped = next(template for template in templates if template["support_count"] == 2)
        self.assertEqual(grouped["source_query_ids"], ["Q1", "Q2"])
        self.assertTrue(grouped["template_id"].startswith("T_"))

    def test_shared_date_reuses_one_slot_and_variants_cover_all_slots(self) -> None:
        record = build_semantic_record(
            "4月17日量比3-5，4月17日换手率5%-10%，4月17日多头排列不要ST",
            "Q1",
        )
        template = build_semantic_templates([record])[0]
        date_slots = [slot for slot in template["slot_definitions"] if slot["slot_type"] == "date"]
        self.assertEqual(len(date_slots), 1)
        variants = generate_readable_variants(template)
        self.assertEqual(set(variants), {"standard", "concise", "colloquial"})
        required = {slot["placeholder"] for slot in template["slot_definitions"]}
        for text in variants.values():
            self.assertTrue(required <= {"{" + part.split("}", 1)[0] + "}" for part in text.split("{")[1:]})

    def test_instantiated_variants_preserve_representative_values(self) -> None:
        source = build_semantic_record("量比大于2且排除ST的股票", "Q1")
        template = build_semantic_templates([source])[0]
        text = instantiate_template(template, "standard")
        self.assertIn("量比", text)
        self.assertIn("2", text)
        self.assertIn("ST", text)
        validation = validate_generated_variant(template, "standard", text)
        self.assertTrue(validation["equivalent"], validation)

    def test_changed_generated_value_fails_round_trip(self) -> None:
        source = build_semantic_record("量比大于2且排除ST的股票", "Q1")
        template = build_semantic_templates([source])[0]
        text = instantiate_template(template, "standard").replace("2", "3")
        self.assertFalse(validate_generated_variant(template, "standard", text)["equivalent"])

    def test_backtest_and_aggregate_operations_round_trip_without_raw_query_duplication(self) -> None:
        for query in (
            "回测603317，MA5上穿MA10买入，MA5下穿MA10卖出，回测周期两年",
            "统计近5日换手率大于10%的股票数量",
        ):
            with self.subTest(query=query):
                source = build_semantic_record(query, "QX")
                template = build_semantic_templates([source])[0]
                text = instantiate_template(template, "standard")
                self.assertTrue(validate_generated_variant(template, "standard", text)["equivalent"])


if __name__ == "__main__":
    unittest.main()
