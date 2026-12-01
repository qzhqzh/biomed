import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import TestCase

from apps.curation.finding_audit import audit_bundle
from apps.curation.knowledge_storage import SCHEMA, digest
from apps.curation.models import KnowledgeCandidate, Material, MaterialVersion, Passage
from apps.curation.test_finding_audit import PID, TEXT, VID, frozen, row


class FindingAuditViewsTests(TestCase):
    def setUp(self):
        self.root = TemporaryDirectory()
        self.addCleanup(self.root.cleanup)
        self.enterContext(self.settings(BIOMED_FINDING_AUDIT_DIR=self.root.name))
        m = Material.objects.create(
            source_key="fixture:finding-audit",
            kind="paper",
            title="Fixture",
            identifiers={"pmid": "1234"},
        )
        v = MaterialVersion.objects.create(id=VID, material=m, sha256="a" * 64)
        Passage.objects.create(
            id=PID,
            version=v,
            parser_version="test",
            ordinal=2,
            locator="body/p:3",
            text=TEXT,
        )
        b = row("g2")
        b["fact"]["conditions"] = ["subgroup"]
        bundle = {"schema_version": SCHEMA, "source_run": "qa", "records": [row(), b]}
        self.report = audit_bundle(bundle, frozen())
        for record, projection in zip(
            bundle["records"], self.report["articles"][0]["records"], strict=True
        ):
            KnowledgeCandidate.objects.create(
                id=projection["candidate_id"],
                source_run="qa",
                group_id=record["group_id"],
                version=v,
                fact=record["fact"],
                assessment=record["assessment"],
                content_sha256=digest(record),
                import_sha256=digest(bundle),
            )
        self.path = Path(self.root.name) / "qa.json"
        self.url = f"/api/v1/curation/knowledge/facts/{self.report['articles'][0]['records'][0]['candidate_id']}/finding-audit/"
        self.user = get_user_model().objects.create_user("reviewer")

    def test_auth_and_minimal_payload(self):
        self.report["internal_path"] = "/private/never-returned"
        self.path.write_text(json.dumps(self.report))
        self.assertEqual(self.client.get(self.url).status_code, 401)
        self.client.force_login(self.user)
        result = self.client.get(self.url).json()
        self.assertEqual(result["status"], "available")
        self.assertEqual(result["stage"], "outside_target")
        self.assertEqual(result["suggestion_count"], 1)
        (group,) = result["suggestions"]
        self.assertEqual(len(group["members"]), 2)
        self.assertEqual(group["quote"], TEXT[: group["end"]])
        self.assertNotIn("internal_path", result)
        self.assertNotIn("bundle_sha256", result)
        self.assertEqual(self.client.post(self.url).status_code, 405)

    def test_missing_changed_or_wrong_article_members(self):
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).json(), {"status": "not_generated"})
        self.path.write_text(json.dumps({**self.report, "bundle_sha256": "0" * 64}))
        self.assertEqual(self.client.get(self.url).json(), {"status": "unavailable"})
        self.report["articles"][0]["records"][0]["candidate_id"] = VID
        self.path.write_text(json.dumps(self.report))
        self.assertEqual(self.client.get(self.url).json(), {"status": "unavailable"})

    def test_cross_passage_uses_current_version_text_and_rejects_stale_span(self):
        from apps.curation.test_finding_audit import CrossPassageTests

        second = "However, in group A, the pain score changed from 18 to 12 units."
        source = CrossPassageTests.sources(TEXT, second)
        (other,) = source["snapshot"]["documents"][0]["passages"][1:]
        Passage.objects.create(
            id=other["id"],
            version_id=VID,
            parser_version="test",
            ordinal=other["ordinal"],
            locator=other["locator"],
            text=other["text"],
        )
        b = row("g2")
        b["fact"]["conditions"] = ["subgroup"]
        bundle = {"schema_version": SCHEMA, "source_run": "qa", "records": [row(), b]}
        report = audit_bundle(bundle, source)
        self.client.force_login(self.user)
        self.path.write_text(json.dumps(report))
        response = self.client.get(self.url).json()
        (link,) = response["cross_passage"]
        self.assertEqual(link["kind"], "repeated_wording")
        self.assertEqual([s["current"] for s in link["sources"]], [True, False])
        self.assertEqual(link["sources"][1]["quote"], second)
        self.assertEqual(link["other_candidates"], [])
        report["articles"][0]["cross_passage_suggestions"][0]["sources"][1][
            "quote_sha256"
        ] = "bad"
        self.path.write_text(json.dumps(report))
        self.assertEqual(self.client.get(self.url).json(), {"status": "unavailable"})
        del report["articles"][0]["cross_passage_suggestions"]
        self.path.write_text(json.dumps(report))
        self.assertEqual(self.client.get(self.url).json()["cross_passage"], [])
