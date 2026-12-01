from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.curation.decision import digest
from apps.curation.management.commands.export_result_review_examples import (
    export_examples,
)
from apps.curation.models import ResultReview
from apps.curation.private_reports import save_private


class ReviewedExamplesTests(TestCase):
    def setUp(self):
        self.a = get_user_model().objects.create_user("review-a")
        self.b = get_user_model().objects.create_user("review-b")
        self.source = {
            "rule": "test-only",
            "pmid": "123",
            "locator": "body/p:1",
            "quote": "Outcome estimate, 95% CI 0.93–1.02.",
        }
        self.study = "a" * 64
        self.key = digest(self.source)
        self.queue = {
            self.key: {
                **self.source,
                "key": self.key,
                "paragraph": self.source["quote"],
            }
        }

    def review(self, actor, revision, decision, *, practice=False, statements=()):
        return ResultReview.objects.create(
            study=self.study,
            key=self.key,
            source=self.source,
            actor=actor,
            request_hash="b" * 64,
            revision=revision,
            practice=practice,
            decision=decision,
            statements=list(statements),
            statement=f"reviewed statement {revision}",
            note="note",
        )

    def test_conflicts_revisions_and_practice(self):
        self.review(self.a, 1, "retain", practice=True)
        self.assertEqual(
            export_examples(self.study, self.queue, practice=False)["examples"], []
        )
        self.review(self.a, 1, "defer")
        self.review(self.b, 1, "retain")
        mixed = export_examples(self.study, self.queue, practice=False)
        self.assertEqual(mixed["summary"]["latest_dispositions"], {"mixed": 1})
        self.assertEqual(mixed["examples"], [])
        saved = self.review(
            self.a, 2, "retain", statements=["Group A finding", "Group B finding"]
        )
        formal = export_examples(self.study, self.queue, practice=False)
        (item,) = formal["examples"]
        self.assertEqual(formal["summary"]["retained_statements"], 3)
        self.assertEqual(item["source"], self.source)
        self.assertEqual(
            [
                (r["statement_index"], r["statement"])
                for r in item["labels"]
                if r["review_id"] == str(saved.pk)
            ],
            [(1, "Group A finding"), (2, "Group B finding")],
        )
        self.assertIn(str(saved.pk), [v["review_id"] for v in item["labels"]])
        exercise = export_examples(self.study, self.queue, practice=True)
        self.assertTrue(exercise["practice"])
        self.assertEqual(exercise["summary"]["retained_statements"], 1)
        self.assertFalse(exercise["independent_gold"])

    def test_source_mismatch_and_exclusive_private_export(self):
        self.review(self.a, 1, "retain")
        self.queue[self.key]["quote"] += "Different."
        with self.assertRaises(ValueError):
            export_examples(self.study, self.queue, practice=False)
        with TemporaryDirectory() as temp:
            dest = Path(temp) / "examples.json"
            save_private({"examples": []}, dest)
            self.assertEqual(dest.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                save_private({"examples": ["second"]}, dest)
