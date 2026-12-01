import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connections
from django.test import RequestFactory, TestCase, TransactionTestCase

from apps.curation.models import (
    KnowledgeCandidate,
    Material,
    MaterialVersion,
    Passage,
    PassageAnnotation,
)
from apps.curation.passage_annotation_views import annotations


class PassageAnnotationTests(TestCase):
    root = "/api/v1/curation/knowledge/"

    def setUp(self):
        self.material = Material.objects.create(
            title="Test article", source_key="fixture:unicode"
        )
        self.version = MaterialVersion.objects.create(
            material=self.material, sha256="a" * 64
        )
        self.passage = Passage.objects.create(
            version=self.version,
            parser_version="v1",
            ordinal=1,
            locator="abstract/p:1",
            text="🧪 Group A. Marker X was not associated with survival or toxicity.",
        )
        self.url = f"{self.root}passages/{self.passage.pk}/annotations/"
        self.export = f"{self.root}versions/{self.version.pk}/references/"
        self.reviewer = get_user_model().objects.create_user("reviewer")
        self.reviewer.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="curation", codename="change_evidence"
            )
        )
        self.state = self.client.get(self.url).json()
        self.quote = self.passage.text[11:]

    def body(self, kind, **payload):
        return {
            "kind": kind,
            "request_id": str(uuid.uuid4()),
            "previous_revision": self.state["revision"],
            "version_id": str(self.version.pk),
            "passage_sha256": self.state["passage"]["sha256"],
            **payload,
        }

    def submit(self, body, expected=201):
        response = self.client.post(self.url, body, content_type="application/json")
        self.assertEqual(response.status_code, expected, response.content)
        if expected < 300:
            self.state = response.json()
        return response

    def sentence(self, kind="core_sentence", **kwargs):
        return self.body(
            kind, start=11, end=len(self.passage.text), quote=self.quote, **kwargs
        )

    def test_zero_candidate_multi_finding_labels_and_bounded_coverage(self):
        self.client.force_login(self.reviewer)
        self.assertEqual(self.client.get(self.export).json()["count"], 0)
        location = self.sentence()
        self.submit(location)
        no_scope = self.client.get(self.export).json()["results"][0]
        self.assertEqual(no_scope["fields"], [])
        self.assertEqual(no_scope["coverage"], [])
        self.assertEqual(no_scope["findings"], [])
        self.assertEqual(no_scope["sentences"][0]["start"], 11)

        finding = self.sentence(
            "missed_finding",
            statement="No significant association with survival.",
            fields={"relation": "prognostic", "endpoint": "survival"},
        )
        self.submit(finding)
        second = self.sentence(
            "missed_finding",
            statement="No significant association with toxicity.",
            fields={"relation": "toxicity", "endpoint": "toxicity"},
        )
        self.submit(second)
        self.submit(
            self.body("coverage", evidence_type="prognostic", reference_ids=[]), 400
        )
        scoped = self.body(
            "coverage",
            evidence_type="prognostic",
            reference_ids=[finding["request_id"]],
        )
        self.submit(scoped)
        self.submit(self.body("coverage", evidence_type="diagnostic", reference_ids=[]))
        reference = self.client.get(self.export).json()["results"][0]
        self.assertEqual(len(reference["findings"]), 2)
        self.assertEqual(
            {x["field"] for x in reference["fields"]}, {"relation", "endpoint"}
        )
        self.assertEqual(
            reference["coverage"][0]["reference_ids"], [finding["request_id"]]
        )
        self.assertEqual(reference["coverage"][1]["reference_ids"], [])
        self.assertTrue(all(x["actor"] == "reviewer" for x in reference["sentences"]))
        self.assertEqual(KnowledgeCandidate.objects.count(), 0)

        self.submit(self.body("retract", annotation_id=finding["request_id"]))
        reference = self.client.get(self.export).json()["results"][0]
        self.assertEqual(
            [x["evidence_type"] for x in reference["coverage"]], ["diagnostic"]
        )
        self.assertEqual(len(reference["findings"]), 1)
        self.assertFalse(
            next(r for r in self.state["history"] if r["id"] == scoped["request_id"])[
                "active"
            ]
        )

        # An untyped new observation makes earlier declarations of completeness stale.
        self.submit(
            self.sentence("missed_finding", statement="New untyped observation")
        )
        self.assertFalse(self.client.get(self.export).json()["results"][0]["coverage"])

    def test_authentication_source_integrity_conflict_and_request_replay(self):
        payload = self.sentence()
        self.submit(payload, 401)
        reader = get_user_model().objects.create_user("reader")
        self.client.force_login(reader)
        self.submit(payload, 403)
        self.client.force_login(self.reviewer)
        self.submit({**payload, "start": 12}, 400)
        self.submit({**payload, "passage_sha256": "b" * 64}, 409)
        self.submit({**payload, "candidate_id": str(uuid.uuid4())}, 400)
        self.submit({**payload, "fields": {"standard_id": "1"}}, 400)
        self.submit({**payload, "fields": {"drug_id": "1"}}, 400)
        stale = self.sentence(
            "missed_finding", statement="Different concurrent judgment"
        )
        self.submit(payload)
        self.submit(payload, 200)
        self.submit({**payload, "statement": "different request"}, 409)
        self.submit(stale, 409)
        self.assertEqual(PassageAnnotation.objects.count(), 1)

        # Re-parsed or corrupted source text cannot corroborate old labels.
        Passage.objects.filter(pk=self.passage.pk).update(text="Different contents")
        refreshed = self.client.get(self.url).json()
        self.assertEqual(refreshed["annotations"], [])
        self.assertFalse(refreshed["history"][0]["source_current"])
        self.assertFalse(self.client.get(self.export).json()["results"][0]["sentences"])
        self.submit(payload, 409)
        self.version.integrity_status = "quarantined"
        self.version.save()
        self.assertEqual(self.client.get(self.export).status_code, 404)
        self.assertEqual(self.client.get(self.url).status_code, 404)

    def test_article_pagination_linked_candidate_and_typed_coverage_invalidation(self):
        listing = self.client.get(
            f"{self.root}versions/{self.version.pk}/passages/", {"limit": 1}
        ).json()
        self.assertEqual(listing["results"][0]["text"], self.passage.text)
        self.assertEqual(self.client.get(self.export, {"limit": 101}).status_code, 400)
        self.client.force_login(self.reviewer)
        c = KnowledgeCandidate.objects.create(
            source_run="r",
            group_id="A",
            version=self.version,
            fact={"relation": "other", "outcome": "unverified"},
        )
        self.submit(
            self.sentence(candidate_id=str(c.pk), fields={"relation": "prognostic"})
        )
        first = self.state["revision"]
        self.submit(
            self.body("coverage", evidence_type="prognostic", reference_ids=[first])
        )
        self.submit(
            self.sentence(
                "missed_finding",
                statement="Second prognosis",
                fields={"relation": "prognostic"},
            )
        )
        self.assertFalse(self.client.get(self.export).json()["results"][0]["coverage"])
        c.refresh_from_db()
        self.assertEqual(
            (c.ai_status, c.human_status, c.publication_status),
            ("pending", "unchecked", "draft"),
        )
        another = MaterialVersion.objects.create(
            material=self.material, sha256="b" * 64
        )
        other = KnowledgeCandidate.objects.create(
            source_run="r", group_id="B", version=another, fact={}
        )
        self.submit(self.sentence(candidate_id=str(other.pk)), 400)


class ConcurrentPassageAnnotationTests(TransactionTestCase):
    def test_only_one_event_can_succeed_for_an_observed_revision(self):
        material = Material.objects.create(
            title="Concurrency fixture", source_key="fixture:concurrency"
        )
        version = MaterialVersion.objects.create(material=material, sha256="c" * 64)
        passage = Passage.objects.create(
            version=version,
            parser_version="v1",
            ordinal=1,
            locator="results/p:1",
            text="Outcome.",
        )
        actor = get_user_model().objects.create_user("reviewer", is_superuser=True)
        barrier = Barrier(2)
        body = {
            "kind": "core_sentence",
            "previous_revision": None,
            "version_id": str(version.pk),
            "passage_sha256": hashlib.sha256(passage.text.encode()).hexdigest(),
            "start": 0,
            "end": len(passage.text),
            "quote": passage.text,
        }

        def submit():
            request = RequestFactory().post(
                "/",
                {**body, "request_id": str(uuid.uuid4())},
                content_type="application/json",
            )
            request.user = actor
            try:
                barrier.wait(timeout=10)
                return annotations(request, passage.pk).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(submit) for _ in range(2)]
            statuses = sorted(write.result(timeout=40) for write in writes)
        self.assertEqual(statuses, [201, 409])
        self.assertEqual(PassageAnnotation.objects.count(), 1)
