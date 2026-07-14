from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from iwencai_augmentation.semantic_offline import (
    BatchValidationError,
    build_templates_stage,
    finalize_run,
    prepare_run,
    validate_semantics_stage,
)


FIXTURE = Path(__file__).parent / "fixtures" / "input.jsonl"


class SemanticOfflineTests(unittest.TestCase):
    def test_four_stage_run_is_deterministic_and_complete(self) -> None:
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            for root in (Path(first), Path(second)):
                prepare_run(FIXTURE, root, batch_size=5)
                validate_semantics_stage(root)
                build_templates_stage(root)
                finalize_run(root, root / "final", build_workbook=False)
            first_manifest = json.loads((Path(first) / "final" / "run_manifest.json").read_text(encoding="utf-8"))
            second_manifest = json.loads((Path(second) / "final" / "run_manifest.json").read_text(encoding="utf-8"))
            self.assertEqual(first_manifest, second_manifest)
            self.assertEqual(first_manifest["source_records"], 12)
            self.assertEqual(
                {path.name for path in (Path(first) / "final").iterdir()},
                {
                    "semantic_records.jsonl",
                    "semantic_review.jsonl",
                    "template_library.jsonl",
                    "generated_queries.jsonl",
                    "run_manifest.json",
                },
            )

    def test_missing_and_duplicate_batch_records_fail_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_run(FIXTURE, root, batch_size=6)
            batch = root / "semantic_batches" / "batch_0001.jsonl"
            lines = batch.read_text(encoding="utf-8").splitlines()
            batch.write_text("\n".join(lines[:-1]) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(BatchValidationError, "missing_query_ids"):
                validate_semantics_stage(root)

            prepare_run(FIXTURE, root, batch_size=6, overwrite=True)
            lines = batch.read_text(encoding="utf-8").splitlines()
            batch.write_text("\n".join(lines + [lines[0]]) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(BatchValidationError, "duplicate_query_ids"):
                validate_semantics_stage(root)

    def test_stratified_pilot_is_recorded_and_stable(self) -> None:
        with tempfile.TemporaryDirectory() as first, tempfile.TemporaryDirectory() as second:
            manifests = [
                prepare_run(FIXTURE, Path(root), batch_size=3, sample_size=7)
                for root in (first, second)
            ]
            self.assertEqual(manifests[0], manifests[1])
            self.assertEqual(manifests[0]["source_records"], 7)
            self.assertEqual(manifests[0]["sample_strategy"], "operation_length_multiturn_round_robin")


if __name__ == "__main__":
    unittest.main()
