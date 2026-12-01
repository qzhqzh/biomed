import json
import tempfile
import unittest
from functools import partial
from pathlib import Path
from unittest.mock import patch

from apps.curation.decision import digest
from scripts.classify_fulltext_fallback import prepare
from scripts.prepare_knowledge_intake import freeze, read, sha
from scripts.prepare_minimal_e2e import freeze_snapshot_sources
from scripts.recover_unclassified_fulltext import (
    oversized_articles,
    recover,
    recovery_bundles,
)
from scripts.test_classify_fulltext_fallback import fixture


class PassageRecoveryTests(unittest.TestCase):
    def test_full_article_outputs_fit_existing_import_boundaries_and_keep_immutable_origin(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            manifest = {"pmid": "123", "classification_status": "unresolved"}
            freeze(output / "pipeline-manifest.json", {"example": True})
            bundle = {"source_run": "raw", "provenance": {}, "records": [{"id": n} for n in range(201)]}
            freeze(output / "delivery/bundle.json", bundle)
            paths = recovery_bundles(output, manifest)
            first, second = map(read, paths)
            self.assertEqual(first["records"] + second["records"], bundle["records"])
            self.assertEqual(len(first["records"]), 200)
            self.assertNotEqual(first["source_run"], second["source_run"])
            self.assertEqual(first["provenance"]["recovery"]["classification_status"], "unresolved")
            self.assertEqual(read(output / "delivery/bundle.json"), bundle)
            self.assertEqual(recovery_bundles(output, manifest), paths)

    def test_only_failed_articles_can_be_prepared_without_overwriting_or_running_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            batch = root / "batch"
            batch.mkdir()
            snapshot, selection, definition, _ = fixture(batch)
            prior = batch / "classification/selection.json"
            freeze(prior, read(selection))
            folder = batch / "fallback-fulltext-v1"
            plan = prepare([snapshot], prior, folder, pmids=["123"], definition_path=definition)
            selected = next(row for row in plan["records"] if row["pmid"] == "123")
            raw = {"id": "123", "status": "input_too_long", "input_tokens": 7000, "output_tokens": 0}
            freeze(folder / "extract/result-123.json", raw)
            failed = {**selected, "fallback_status": "input_too_long", "model_input_tokens": 7000,
                      "fallback_category": None, "model_result_sha256": digest(raw)}
            freeze(folder / "routing.json", {"preparation_sha256": sha(folder / "preparation.json"), "records": [failed]})
            routing_path = batch / "classification-routing-v2.json"
            freeze(routing_path, {"fallback_routing_sha256": sha(folder / "routing.json"),
                                  "original_selection_sha256": sha(prior),
                                  "records": [{"pmid": "123", "effective_status": "unresolved", "fulltext_fallback": failed}]})
            original = sha(routing_path)
            output = root / "isolated"
            experiments = root / "experiments"
            screen_definition = {"version": "fixture", "prompt": "Screen the passage for a study result."}
            freeze(experiments / "evidence-passages-20261023/definition.json", screen_definition)
            with (
                patch("scripts.recover_unclassified_fulltext.freeze_snapshot_sources",
                      new=partial(freeze_snapshot_sources, experiments=experiments)),
                patch("scripts.recover_unclassified_fulltext.screen_pipeline", side_effect=AssertionError("unexpected inference")),
            ):
                self.assertEqual([r["pmid"] for r in oversized_articles(batch)], ["123"])
                with self.assertRaisesRegex(ValueError, "No unresolved"):
                    recover(batch, "222", output)
                with self.assertRaisesRegex(ValueError, "separate"):
                    recover(batch, "123", batch / "final")
                result = recover(batch, "123", output)
                self.assertEqual(result["state"], "ready_for_screening")
                self.assertEqual(recover(batch, "123", output), result)
            self.assertEqual(result["passages"], 2)
            self.assertEqual(read(output / "screening/definition.json"), screen_definition)
            self.assertEqual(sha(routing_path), original)
            self.assertFalse((output / "delivery/bundle.json").exists())
            self.assertEqual({p["version_id"] for p in read(output / "screening/inputs.json")["records"]}, {"full-123"})
            data = read(routing_path)
            data["records"][0]["fulltext_fallback"]["model_input_tokens"] = 9
            routing_path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "differs from its frozen fallback"):
                recover(batch, "123", output)
