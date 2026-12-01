from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from uuid import uuid4

from apps.curation.decision import digest
from scripts.evaluate_result_review_holdout import workload
from scripts.freeze_result_review_queue import make_proof, publish_queue


def paper(stratum, *findings, queue=()):
    return {"stratum": stratum, "findings": findings, "queue": list(queue)}


def finding(
    stage="source_not_selected", screening="not_selected", ids=(), negative=False
):
    return {
        "stage": stage,
        "screening": screening,
        "overlapping_candidate_ids": list(ids),
        "explicit_null_wording": negative,
    }


class ResultHoldoutTests(TestCase):
    def test_denominator_includes_excluded_unscreened_and_empty_papers(self):
        rows = [
            paper(
                "partial",
                finding(negative=True),
                finding(),
                queue=(
                    {"key": "a", "explicit_null_wording": True},
                    {"key": "b", "explicit_null_wording": False},
                ),
            ),
            paper("zero_candidates", finding("screening_unknown", "unknown")),
            paper("excluded", finding()),
            paper(
                "complete_with_candidates",
                finding(
                    "candidate_at_source_requires_semantic_comparison", ids=["old"]
                ),
            ),
            paper("zero_candidates"),
        ]
        report = workload(rows)
        self.assertEqual(
            (report["selected_sentences"], report["queue_sentences"]), (5, 2)
        )
        self.assertEqual(report["mean_per_paper"], 0.4)
        self.assertEqual(report["median_per_paper"], 0)
        self.assertEqual(report["queue_explicit_null_wording"], 1)
        self.assertEqual(
            report["papers_by_queue_size"], {"0": 4, "1": 0, "2": 1, "3": 0}
        )
        self.assertIsNone(workload([])["mean_per_paper"])

    def test_publish_cannot_write_back_to_sources_or_replace_existing_directory(self):
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "operations"
            source_output = root / "batches" / "kp-123" / "new-artifact"
            with self.assertRaises(ValueError):
                publish_queue(root, ["kp-123"], source_output)
            self.assertFalse(root.exists())
            existing = base / "original"
            existing.mkdir()
            with self.assertRaises(FileExistsError):
                publish_queue(root, ["kp-123"], existing)
            self.assertTrue(existing.is_dir())

    def test_reject_inconsistent_or_changed_frozen_text(self):
        vid = uuid4().hex
        version = {
            "id": vid,
            "integrity_status": "valid",
            "media_type": "application/jats+xml",
            "rights": "fixture",
            "sha256": "a" * 64,
            "source_url": "https://example.invalid/?identifier=oai%3Apubmedcentral.nih.gov%3A42",
        }
        passage = {
            "id": uuid4().hex,
            "locator": "body/p:1",
            "version_id": vid,
            "text": "test",
        }
        doc = {
            "versions": [version],
            "fulltext_version_id": vid,
            "passages": [passage],
            "passages_sha256": digest([passage]),
        }
        proof, pmcid, rights = make_proof(doc)
        self.assertEqual(rights, "fixture")
        self.assertEqual((pmcid, proof["locations"][0]["text"]), ("PMC42", "test"))
        passage["text"] = "changed"
        with self.assertRaises(ValueError):
            make_proof(doc)
        passage["version_id"] = uuid4().hex
        doc["passages_sha256"] = digest([passage])
        with self.assertRaises(ValueError):
            make_proof(doc)
