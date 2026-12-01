import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings

from apps.curation.decision import digest
from apps.curation.models import BlindReading, ResultReview
from apps.curation.result_review import RULE


def write(path, obj):
    path.write_text(json.dumps(obj), encoding="utf-8")


class ResultReviewTests(TestCase):
    url = "/api/v1/curation/knowledge/result-review/"

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        study = self.root / "study"
        study.mkdir()
        (self.root / "audit").mkdir()
        self.enterContext(
            self.settings(RESULT_REVIEW_DIR=self.root, BLIND_READING_PRACTICE=False)
        )
        self.source = "Background. 🧪 Group A had 12% response. See Table 2."
        quote = "Group A had 12% response."
        start = self.source.index(quote)
        pid = uuid4().hex
        self.proof = {
            "version_id": str(uuid4()),
            "sha256": "b" * 64,
            "locations": [
                {
                    "kind": "passage",
                    "locator": "body/p:2",
                    "passage_id": pid,
                    "text": self.source,
                },
            ],
        }
        self.public = {
            "pmid": "112",
            "pmcid": "PMC113",
            "title": "Test paper",
            "version_id": self.proof["version_id"],
            "sha256": self.proof["sha256"],
        }
        self.paper = {
            **self.public,
            "proof_sha256": digest(self.proof),
            "batch": "test-batch",
            "stratum": "zero_candidates",
            "rights": "source rights",
        }
        organizer = {
            "version": "blind-finding-study-v1",
            "seed": "test",
            "papers": [self.paper],
        }
        self.study = digest(organizer)
        write(study / "organizer.json", {**organizer, "study_id": self.study})
        write(
            study / "catalog.json",
            {
                "study_id": self.study,
                "version": organizer["version"],
                "papers": [self.public],
            },
        )
        write(study / "112.json", self.proof)
        self.finding = {
            "kind": "passage",
            "source_check": "verified",
            "locator": "body/p:2",
            "passage_id": pid,
            "start": start,
            "end": start + len(quote),
            "quote": quote,
            "explicit_null_wording": False,
            "screening": "not_selected",
            "stage": "source_not_selected",
            "overlapping_candidate_ids": [],
        }
        self.report = {
            "schema": RULE,
            "study_id": self.study,
            "source": "deterministic_rule_simulation",
            "human_gold": False,
            "articles": [
                {
                    "pmid": "112",
                    "pmcid": "PMC113",
                    "batch": "test-batch",
                    "stratum": "zero_candidates",
                    "version_id": self.proof["version_id"],
                    "source_sha256": self.proof["sha256"],
                    "findings": [
                        self.finding,
                        {
                            **self.finding,
                            "stage": "screening_unknown",
                            "screening": "unknown",
                        },
                    ],
                }
            ],
        }
        self.report_path = self.root / "audit" / "quantitative-results-v1.json"
        write(self.report_path, self.report)
        self.user = get_user_model().objects.create_user("organizer")
        self.permission = Permission.objects.get(codename="change_resultreview")
        self.user.user_permissions.add(self.permission)
        self.client.force_login(self.user)
        self.row = self.client.get(self.url).json()["items"][0]
        self.detail = self.url + self.row["key"] + "/"
        self.data = {
            "study_id": self.study,
            "request_id": str(uuid4()),
            "previous_revision": 0,
            "decision": "retain",
            "statement": "The reported response was 12% in group A.",
            "note": "",
        }

    def post(self, **changes):
        return self.client.post(
            self.detail, {**self.data, **changes}, content_type="application/json"
        )

    def test_source_and_history_including_empty_historical_article(self):
        rows = self.client.get(self.url).json()["items"]
        self.assertEqual(len(rows), 1)
        self.assertTrue(self.row["zero_candidates"])
        self.assertIsNone(self.row["decision"])
        self.assertNotIn("paragraph", self.row)
        detail = self.client.get(self.detail).json()
        self.assertEqual(detail["history"], [])
        item = detail["item"]
        self.assertEqual(
            item["paragraph"][item["start"] : item["end"]], self.finding["quote"]
        )
        self.assertEqual(self.post(statement=" ").status_code, 400)
        first = self.post()
        self.assertEqual(first.status_code, 201)
        self.assertEqual(first.json()["item"]["decision"], "retain")
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post(decision="defer").status_code, 409)
        self.assertEqual(self.post(request_id=str(uuid4())).status_code, 409)
        second = self.post(
            request_id=str(uuid4()),
            previous_revision=1,
            decision="dismiss",
            statement="",
            note="Scope reviewed",
        )
        self.assertEqual(second.status_code, 201)
        self.assertEqual(
            [r["decision"] for r in second.json()["history"]], ["dismiss", "retain"]
        )
        self.assertEqual(self.post().json()["item"]["revision"], 2)
        self.assertEqual(
            self.client.get(self.url).json()["items"][0]["decision"], "dismiss"
        )
        self.assertEqual(digest(ResultReview.objects.first().source), self.row["key"])
        self.assertFalse(BlindReading.objects.exists())

    def test_multiple_findings_and_legacy_multiline_roundtrip(self):
        legacy = "The reported response was 12%.\nThis includes group A."
        old_body = {**self.data, "statement": legacy}
        old_outcome = {"statement": legacy, "decision": "retain", "note": ""}
        detail = self.client.get(self.detail).json()["item"]
        source = {
            k: v
            for k, v in detail.items()
            if k
            not in {
                "paragraph",
                "key",
                "statement",
                "statements",
                "note",
                "revision",
                "decision",
            }
        }
        ResultReview.objects.create(
            pk=self.data["request_id"],
            study=self.study,
            actor=self.user,
            practice=False,
            key=self.row["key"],
            revision=1,
            source=source,
            **old_outcome,
            request_hash=digest([self.study, self.row["key"], False, 0, old_outcome]),
        )
        # Idempotent delivery of a request sent before field expansion.
        retry = self.client.post(self.detail, old_body, content_type="application/json")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.json()["item"]["statements"], [legacy])
        two = ["Observed response in group A.", "The study reported response in 12%."]
        new = {
            **self.data,
            "request_id": str(uuid4()),
            "previous_revision": 1,
            "statements": two,
            "practice": False,
        }
        del new["statement"]

        def send(**changes):
            return self.client.post(
                self.detail, {**new, **changes}, content_type="application/json"
            )

        for invalid in (
            [" ", "valid"],
            [],
            ["duplicate", " duplicate "],
            [None],
            ["x" * 2001],
            [str(i) for i in range(21)],
        ):
            self.assertEqual(send(statements=invalid).status_code, 400)
        self.assertEqual(send(statement="conflicting legacy field").status_code, 400)
        self.assertEqual(send(practice=True).status_code, 400)
        saved = send()
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(saved.json()["item"]["statement"], two[0])
        self.assertEqual(
            [v["statements"] for v in saved.json()["history"]], [two, [legacy]]
        )
        self.assertEqual(send().status_code, 200)
        self.assertEqual(send(statements=two[::-1]).status_code, 409)
        self.assertEqual(ResultReview.objects.get(revision=2).source, source)

    def test_review_history_is_append_only(self):
        self.assertEqual(self.post().status_code, 201)
        event = ResultReview.objects.get()
        for operation in (
            lambda: ResultReview.objects.all().update(note="overwrite"),
            lambda: ResultReview.objects.all().delete(),
            lambda: ResultReview.objects.bulk_create(
                [event],
                update_conflicts=True,
                unique_fields=["id"],
                update_fields=["note"],
            ),
            lambda: event.save(update_fields=["note"]),
            event.delete,
        ):
            with self.assertRaises(ValueError):
                operation()
        self.assertEqual(ResultReview.objects.get().note, "")

    def test_no_cross_actor_or_practice_visibility(self):
        self.assertEqual(self.post().status_code, 201)
        with self.settings(BLIND_READING_PRACTICE=True):
            self.assertEqual(self.client.get(self.detail).json()["history"], [])
            self.assertEqual(self.post().status_code, 409)
            self.assertEqual(
                self.post(request_id=str(uuid4()), decision="defer").status_code, 201
            )
        self.assertEqual(
            self.client.get(self.detail).json()["item"]["decision"], "retain"
        )
        other = get_user_model().objects.create_user("other-organizer")
        other.user_permissions.add(self.permission)
        self.client.force_login(other)
        self.assertIsNone(self.client.get(self.url).json()["items"][0]["decision"])
        self.assertEqual(self.client.get(self.detail).json()["history"], [])
        self.assertEqual(self.post().status_code, 409)
        self.assertEqual(self.post(request_id=str(uuid4())).status_code, 201)
        self.assertEqual(ResultReview.objects.count(), 3)

    def test_reader_permissions_and_configuration(self):
        reader = get_user_model().objects.create_user("blind-reader")
        reader.user_permissions.add(Permission.objects.get(codename="change_evidence"))
        self.client.force_login(reader)
        for url in (self.url, self.detail):
            self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.post().status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.detail).status_code, 401)
        self.client.force_login(self.user)
        with override_settings(RESULT_REVIEW_DIR=None):
            self.assertFalse(self.client.get(self.url).json()["configured"])
            self.assertEqual(self.post().status_code, 409)

    def test_modified_versions_spans_or_report_fail_closed(self):
        for patch in (
            {"locator": "body/p:99"},
            {"start": True},
            {"end": self.finding["end"] - 1},
            {"quote": "Invented"},
            {"overlapping_candidate_ids": ["unexpected"]},
            {"screening": "unknown"},
        ):
            with self.subTest(patch=patch):
                tampered = deepcopy(self.report)
                tampered["articles"][0]["findings"][0].update(patch)
                write(self.report_path, tampered)
                self.assertEqual(self.post().status_code, 503)
        write(self.report_path, {**self.report, "study_id": "wrong"})
        self.assertEqual(self.client.get(self.url).status_code, 503)
        write(self.report_path, self.report)
        self.proof["locations"][0]["text"] += " changed"
        write(self.root / "study" / "112.json", self.proof)
        self.assertEqual(self.post().status_code, 503)
        self.assertFalse(ResultReview.objects.exists())
