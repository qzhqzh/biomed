import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from apps.curation.knowledge_storage import digest
from apps.curation.models import (
    KnowledgeAnchor,
    KnowledgeCandidate,
    KnowledgeReview,
    Material,
    MaterialVersion,
    Passage,
)


class LiteratureFactTests(TestCase):
    path = "/api/v1/curation/knowledge/facts/"

    def setUp(self):
        self.material = Material.objects.create(
            title="Example cohort",
            source_key="paper:fixture",
            identifiers={"pmid": "123"},
        )
        self.version = MaterialVersion.objects.create(
            material=self.material, sha256="a" * 64
        )
        self.passage = Passage.objects.create(
            version=self.version,
            parser_version="v1",
            ordinal=3,
            locator="abstract/p:3",
            text="Marker X was associated with survival in cohort A.",
        )
        self.base = {
            "relation": "biomarker_association",
            "population": "cohort A",
            "conditions": ["pretreatment"],
            "results": [
                {
                    "measure": "survival",
                    "group": "A",
                    "value": "associated",
                    "passage": "P1",
                }
            ],
            "evidence": ["P1"],
        }
        self.candidate = self.add("A")
        self.duplicate = self.add("B")
        self.other = self.add("C", conditions=["post-treatment"])
        self.strict = self.add("D", status="offline_validated")
        self.add(
            "E",
            status="preview_validated",
            results=[{"value": "different result", "passage": "P1"}],
        )
        self.add(
            "F", alias="P2"
        )  # Has an anchor, but it is not the one cited by the fact.
        self.add("G", results=[])  # A label with no reported finding.
        self.detail = f"{self.path}{self.candidate.pk}/"

    def add(self, group, status="pending_mapping", alias="P1", **fact_fields):
        fact = {**copy.deepcopy(self.base), **fact_fields}
        c = KnowledgeCandidate.objects.create(
            source_run="run-1",
            group_id=group,
            version=self.version,
            content_sha256="0" * 64,
            import_sha256="1" * 64,
            fact=fact,
            assessment={
                "compatibility": {
                    "status": status,
                    "contract_validation": {"valid": status == "offline_validated"},
                }
            },
        )
        KnowledgeAnchor.objects.create(
            candidate=c,
            passage=self.passage,
            quote=self.passage.text,
            purpose="evidence",
            start=0,
            end=len(self.passage.text),
            content_sha256="2" * 64,
            attributes={"alias": alias},
        )
        return c

    def test_legacy_pmid_two_tiers_and_distinct_conditions(self):
        response = self.client.get(self.path, {"pmid": "123", "limit": "2"}).json()
        self.assertEqual(
            response["summary"], {"candidates": 7, "broad": 4, "strict": 1, "merged": 1}
        )
        self.assertEqual((response["count"], len(response["results"])), (4, 2))
        self.assertEqual(
            self.client.get(self.path, {"tier": "strict"}).json()["results"][0]["id"],
            str(self.strict.pk),
        )
        detail = self.client.get(self.detail).json()
        self.assertEqual(detail["sources"][0]["text"], self.passage.text)
        self.assertEqual(detail["member_count"], 2)
        self.assertEqual(len(detail["related"]), 3)
        self.assertEqual(
            self.client.get(f"{self.path}{self.duplicate.pk}/").json()["id"],
            str(self.candidate.pk),
        )
        self.assertEqual(self.client.get(self.path, {"pmid": "456"}).json()["count"], 0)
        self.version.integrity_status = "quarantined"
        self.version.save(update_fields=["integrity_status"])
        self.assertEqual(self.client.get(self.detail).status_code, 404)

    def test_review_replay_conflict_revision_and_isolation_from_publication(self):
        url = self.detail + "review/"
        payload = {"decision": "confirmed", "previous_review_id": None}
        self.assertEqual(
            self.client.post(url, payload, content_type="application/json").status_code,
            401,
        )
        user = get_user_model().objects.create_user("curator")
        self.client.force_login(user)
        self.assertEqual(
            self.client.post(url, payload, content_type="application/json").status_code,
            403,
        )
        user.user_permissions.add(
            Permission.objects.get(
                content_type__app_label="curation", codename="change_evidence"
            )
        )
        saved = self.client.post(url, payload, content_type="application/json").json()
        previous = saved["latest_review"]["id"]
        self.assertEqual(saved["latest_review"]["actor"], "curator")
        self.assertEqual(
            self.client.post(url, payload, content_type="application/json").json()[
                "latest_review"
            ]["id"],
            previous,
        )
        stale = {**payload, "decision": "rejected", "reason": "An omitted condition"}
        self.assertEqual(
            self.client.post(url, stale, content_type="application/json").status_code,
            409,
        )
        revision = {
            "decision": "revised",
            "previous_review_id": previous,
            "revision": "Cohort A only.",
        }
        saved = self.client.post(url, revision, content_type="application/json").json()
        self.assertEqual(
            (saved["statement"], saved["latest_review"]["revision"]),
            ("associated", "Cohort A only."),
        )
        self.assertEqual(
            self.client.get(self.path, {"review_status": "revised"}).json()["count"], 1
        )
        reconfirm = {
            "decision": "confirmed",
            "previous_review_id": saved["latest_review"]["id"],
        }
        saved = self.client.post(url, reconfirm, content_type="application/json").json()
        self.assertEqual(saved["latest_review"]["revision"], "Cohort A only.")
        self.assertEqual(KnowledgeReview.objects.count(), 3)
        self.candidate.refresh_from_db()
        self.assertEqual(self.candidate.fact, self.base)
        self.assertEqual(
            (
                self.candidate.publication_status,
                self.candidate.human_status,
                self.candidate.ai_status,
            ),
            ("draft", "unchecked", "pending"),
        )

    def test_legacy_fields_remain_renderable_and_invalid_sources_are_excluded(self):
        c = self.add(
            "legacy",
            conditions="pretreatment",
            population={"cohort": "A"},
            relation={"type": "association"},
            scope=["human"],
            results=[
                None,
                "legacy note",
                {"group": {"sample": 1}, "value": "associated", "passage": "P1"},
            ],
        )
        data = self.client.get(f"{self.path}{c.pk}/").json()
        self.assertEqual(data["conditions"], ["pretreatment"])
        self.assertEqual(data["population"], '{"cohort": "A"}')
        self.assertEqual(data["scope"], '["human"]')
        self.assertEqual(data["results"][1]["group"], '{"sample": 1}')
        self.assertTrue(all(isinstance(r, dict) for r in data["results"]))
        c.assessment = {"compatibility": {"status": "invalid_source"}}
        c.save(update_fields=["assessment"])
        self.assertEqual(self.client.get(f"{self.path}{c.pk}/").status_code, 404)
        c = self.add("metadata", conditions="legacy scalar")
        c.anchors.update(attributes={"alias": "P1", "ancestor_tags": ["ref-list"]})
        self.assertEqual(self.client.get(f"{self.path}{c.pk}/").status_code, 404)
        c = self.add(
            "empty-statement",
            conclusion="N/A",
            results=["unknown", {"value": "not reported"}],
        )
        self.assertEqual(self.client.get(f"{self.path}{c.pk}/").status_code, 404)

    def test_verified_frozen_payload_only(self):
        c = self.strict
        url = f"{self.path}{c.pk}/payload/"
        companion = {
            "group_id": c.group_id,
            "source_sha256": self.version.sha256,
            "fact": c.fact,
            "version_id": self.version.pk.hex,
        }
        c.content_sha256 = digest(companion)
        c.save(update_fields=["content_sha256"])
        target = {
            "evidence_description": "Cohort A",
            "evidence_source": "PMID:123; biomed:run-1/D",
            "is_active": False,
            "conclusion_inputs": [
                {
                    "trigger_inputs": [
                        {
                            "trigger_type": "direct",
                            "event_type": "mutation",
                            "gene_symbol": "TEST",
                            "target_key": "V1A",
                        }
                    ]
                }
            ],
        }
        row = {
            "group_id": c.group_id,
            "biomed_companion": companion,
            "target_payload": target,
            "offline_ready": True,
            "contract_validation": {"valid": True},
            "preview_only": False,
            "compatibility_status": "offline_validated",
        }
        package = {
            "schema_version": "biomed.tumor-api-export.v1",
            "source_run": c.source_run,
            "records": [row],
        }
        with (
            TemporaryDirectory() as root,
            self.settings(KNOWLEDGE_PROCESSING_ROOT=root),
        ):
            self.assertIsNone(
                self.client.get(f"{self.path}{c.pk}/").json()["payload_download_url"]
            )
            folder = Path(root) / "batches" / c.source_run / "final"
            folder.mkdir(parents=True)
            file = folder / "tumor-api-offline-ready.json"
            file.write_text(json.dumps(package))
            self.assertEqual(
                self.client.get(f"{self.path}{c.pk}/").json()["payload_download_url"],
                url,
            )
            response = self.client.get(url)
            self.assertEqual(response.json(), target)
            self.assertIn("attachment", response["Content-Disposition"])
            other = self.add("D2", status="offline_validated")
            for field, decision in (
                ("human_status", "flagged"),
                ("publication_status", "withdrawn"),
                ("ai_status", "fail"),
            ):
                old = getattr(other, field)
                setattr(other, field, decision)
                other.save(update_fields=[field])
                blocked = self.client.get(f"{self.path}{c.pk}/").json()
                self.assertTrue(blocked["source_review_blocked"])
                self.assertEqual(blocked["tier"], "strict")
                self.assertIsNone(blocked["payload_download_url"])
                self.assertEqual(
                    next(m for m in blocked["members"] if m["id"] == str(other.pk))[
                        field
                    ],
                    decision,
                )
                self.assertEqual(self.client.get(url).status_code, 404)
                setattr(other, field, old)
                other.save(update_fields=[field])
            for field, value in (
                ("version_id", "00000000000000000000000000000000"),
                ("fact", {}),
                ("source_sha256", "9" * 64),
                ("group_id", "wrong"),
            ):
                forged = copy.deepcopy(package)
                forged["records"][0]["biomed_companion"][field] = value
                file.write_text(json.dumps(forged))
                self.assertEqual(self.client.get(url).status_code, 404)
            row["preview_only"] = True
            file.write_text(json.dumps(package))
            self.assertEqual(self.client.get(url).status_code, 404)
