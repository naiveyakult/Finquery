from __future__ import annotations

import copy
import unittest

from iwencai_augmentation.semantic import (
    build_semantic_record,
    canonical_semantics,
    compare_semantics,
    validate_semantic_record,
    walk_nodes,
)


EXAMPLE = "4月17日量比3-5，4月17日换手率5%-10%，4月17日多头排列不要北交所不要科创板不要ST"


def predicate_nodes(node: dict) -> list[dict]:
    if node["node_type"] == "predicate":
        return [node]
    if node["node_type"] == "not":
        return predicate_nodes(node["child"])
    result: list[dict] = []
    for child in node.get("children", []):
        result.extend(predicate_nodes(child))
    return result


class SemanticAstTests(unittest.TestCase):
    def test_user_example_builds_complete_ast_with_shared_date(self) -> None:
        record = build_semantic_record(EXAMPLE, "Q000001")
        predicates = predicate_nodes(record["where"])
        self.assertEqual(record["operation"], "filter")
        self.assertEqual(len(predicates), 6)
        self.assertEqual(
            [node["predicate_type"] for node in predicates],
            ["metric_range", "metric_range", "opaque_predicate", "scope_exclusion", "scope_exclusion", "scope_exclusion"],
        )
        dated = [node for node in predicates if node["predicate_type"] in {"metric_range", "opaque_predicate"}]
        self.assertEqual({node["time_scope"]["value"] for node in dated}, {"4月17日"})
        self.assertEqual(record["projection"], [])
        self.assertTrue(all(node["evidence_text"] for node in predicates))
        self.assertTrue(all(node["evidence_span"][0] < node["evidence_span"][1] for node in predicates))

    def test_or_and_not_are_preserved(self) -> None:
        record = build_semantic_record("量比大于2或换手率小于5%，且排除ST", "Q000002")
        root = record["where"]
        self.assertEqual(root["node_type"], "all")
        self.assertEqual(root["children"][0]["node_type"], "any")
        self.assertEqual(root["children"][1]["node_type"], "not")
        self.assertTrue(all("evidence_text" in node and "evidence_span" in node for node in walk_nodes(root)))

    def test_ambiguous_signal_is_retained_without_definition(self) -> None:
        record = build_semantic_record("筛选趋势向上的股票", "Q000003")
        node = predicate_nodes(record["where"])[0]
        self.assertEqual(node["predicate_type"], "opaque_predicate")
        self.assertTrue(node["definition_required"])
        self.assertIn("趋势向上", record["ambiguities"])

    def test_semantic_comparison_detects_changed_value_and_negation(self) -> None:
        source = build_semantic_record("量比大于2且排除ST", "Q1")
        changed = build_semantic_record("量比大于3且排除ST", "Q2")
        no_negation = build_semantic_record("量比大于2且包含ST", "Q3")
        self.assertFalse(compare_semantics(source, changed)["equivalent"])
        self.assertFalse(compare_semantics(source, no_negation)["equivalent"])

    def test_canonicalization_ignores_and_child_order(self) -> None:
        first = build_semantic_record("量比大于2且换手率小于5%", "Q1")
        second = build_semantic_record("换手率小于5%且量比大于2", "Q2")
        self.assertEqual(canonical_semantics(first), canonical_semantics(second))

    def test_validation_rejects_bad_evidence_span(self) -> None:
        record = build_semantic_record("量比大于2", "Q1")
        broken = copy.deepcopy(record)
        node = predicate_nodes(broken["where"])[0]
        node["evidence_span"] = [0, 1]
        errors = validate_semantic_record(broken)
        self.assertIn("evidence_span_mismatch", errors)

    def test_cleaned_opaque_fragment_keeps_coarse_source_evidence(self) -> None:
        record = build_semantic_record("回测603317，MA5上穿MA10买入，周期两年", "Q4")
        self.assertNotIn("evidence_not_located", record["validation_errors"])
        opaque = predicate_nodes(record["where"])[0]
        start, end = opaque["evidence_span"]
        self.assertEqual(record["raw_query"][start:end], opaque["evidence_text"])


if __name__ == "__main__":
    unittest.main()
