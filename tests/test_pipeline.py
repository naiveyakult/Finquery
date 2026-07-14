from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from iwencai_augmentation.io import InputValidationError, read_jsonl
from iwencai_augmentation.pipeline import OUTPUT_FILES, _recover_interrupted_publish, run_pipeline


FIXTURE = Path(__file__).parent / "fixtures" / "input.jsonl"
REQUIRED_FIELDS = {
    "synthetic_id", "source_query_id", "source_query", "synthetic_query", "category_id",
    "category_name", "template_id", "skeleton", "slots", "augmentation_type",
    "slot_value_source", "validity_score", "novelty_score", "risk_level",
    "need_human_review", "reject_reasons",
}

NORMALIZED_REQUIRED_FIELDS = {
    "query_id", "raw_query", "normalized_query", "task_action", "target_entity",
    "conditions", "exclusions", "requested_output_fields", "default_output_fields",
    "result_metrics", "normalization_actions", "normalization_status", "review_reasons",
}


def digest_tree(path: Path) -> dict[str, str]:
    return {
        name: hashlib.sha256((path / name).read_bytes()).hexdigest()
        for name in sorted(OUTPUT_FILES)
    }


def read_lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


class InputValidationTests(unittest.TestCase):
    def test_malformed_json_reports_line_number(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.jsonl"
            path.write_text(
                '{"c":"01","n":"复杂取数计算类","q":"筛选有效股票问题","r":"测试","l":8,"m":false}\n{bad}\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(InputValidationError, "第 2 行"):
                read_jsonl(path)

    def test_wrong_category_and_empty_query_are_rejected(self) -> None:
        for payload, message in [
            ({"c": "02", "n": "其他", "q": "问题"}, "类别"),
            ({"c": "01", "n": "复杂取数计算类", "q": ""}, "q"),
        ]:
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "bad.jsonl"
                path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
                with self.assertRaisesRegex(InputValidationError, message):
                    read_jsonl(path)


class PipelineTests(unittest.TestCase):
    def test_interrupted_publish_backup_is_recovered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            output = parent / "outputs"
            backup = parent / ".outputs.backup-test"
            backup.mkdir()
            (backup / "sentinel.txt").write_text("old-good-output", encoding="utf-8")
            _recover_interrupted_publish(output)
            self.assertEqual((output / "sentinel.txt").read_text(encoding="utf-8"), "old-good-output")
            self.assertFalse(backup.exists())

    def test_pipeline_outputs_are_valid_partitioned_and_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            out1, out2 = Path(first), Path(second)
            run_pipeline(FIXTURE, out1, seed=20260710)
            run_pipeline(FIXTURE, out2, seed=20260710)
            self.assertEqual(set(OUTPUT_FILES), {path.name for path in out1.iterdir()})
            self.assertEqual(digest_tree(out1), digest_tree(out2))

            high = read_lines(out1 / "synthetic_high_confidence.jsonl")
            review = read_lines(out1 / "synthetic_need_review.jsonl")
            rejected = read_lines(out1 / "synthetic_rejected.jsonl")
            all_rows = high + review + rejected
            self.assertTrue(all_rows)
            self.assertEqual(len(all_rows), len({row["synthetic_id"] for row in all_rows}))
            self.assertTrue(all(REQUIRED_FIELDS <= row.keys() for row in all_rows))
            self.assertTrue(all(row["risk_level"] == "low" and not row["need_human_review"] for row in high))
            self.assertTrue(all(row["risk_level"] in {"medium", "high"} and row["need_human_review"] for row in review))
            self.assertTrue(all(row["reject_reasons"] for row in rejected))
            summary = json.loads((out1 / "run_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(summary["candidates"], len(high) + len(review) + len(rejected))
            normalized = read_lines(out1 / "normalized_queries.jsonl")
            self.assertEqual(len(normalized), summary["raw_samples"])
            self.assertTrue(all(NORMALIZED_REQUIRED_FIELDS <= row.keys() for row in normalized))
            observed = [
                row for row in all_rows
                if any(source == "observed_slot_value_pool" for source in row["slot_value_source"].values())
            ]
            self.assertTrue(observed)
            self.assertTrue(all(row.get("slot_value_provenance") for row in observed))


if __name__ == "__main__":
    unittest.main()
