import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase

from apps.curation.blind_reading import read_pack
from apps.curation.decision import digest
from apps.curation.management.commands.report_blind_readings import summarize, trace
from apps.curation.models import BlindReading


class BlindReadingTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.enterContext(self.settings(BLIND_READING_DIR=self.root))
        self.url = "/api/v1/curation/knowledge/blind-reading/"
        self.user = get_user_model().objects.create_user("named-reader")
        self.user.user_permissions.add(
            Permission.objects.get(codename="change_evidence")
        )
        self.client.force_login(self.user)
        self.pid = uuid4().hex
        self.public = {
            "pmid": "112",
            "pmcid": "PMC112",
            "title": "Test reading form",
            "sha256": "a" * 64,
            "version_id": str(uuid4()),
        }
        proof = {
            "sha256": self.public["sha256"],
            "version_id": self.public["version_id"],
            "locations": [
                {
                    "kind": "passage",
                    "locator": "body/p:2",
                    "text": "one value per group",
                    "passage_id": self.pid,
                },
                {"kind": "table", "locator": "table-wrap:1/r:4/c:2", "text": "8"},
                {"kind": "table", "locator": "table-wrap:1/r:4/c:3", "text": "8"},
                {"kind": "table", "locator": "table-wrap:1/r:4/c:4", "text": "18.0"},
            ],
        }
        private = {
            **self.public,
            "stratum": "partial",
            "batch": "kp-test",
            "proof_sha256": digest(proof),
            "tables": 1,
        }
        key = {"version": "test", "seed": "seed", "papers": [private]}
        self.study = digest(key)
        for filename, payload in [
            ("112.json", proof),
            (
                "catalog.json",
                {"study_id": self.study, "version": "test", "papers": [self.public]},
            ),
            ("organizer.json", {**key, "study_id": self.study}),
        ]:
            (self.root / filename).write_text(json.dumps(payload))
        self.f = {
            "kind": "passage",
            "statement": "Test finding",
            "quote": "one value",
            "relation": "prognostic",
        }
        self.body = {
            "pmid": "112",
            "study_id": self.study,
            "previous_revision": 0,
            "request_id": str(uuid4()),
            "findings": [self.f],
            "seen_model": False,
            "finished": True,
        }

    def post(self, **changes):
        return self.client.post(
            self.url, {**self.body, **changes}, content_type="application/json"
        )

    def test_blind_catalog_and_immutable_named_reading(self):
        catalog = self.client.get(self.url).json()
        self.assertEqual(catalog["papers"], [self.public])
        self.assertNotIn("partial", str(catalog))
        saved = self.post()
        self.assertEqual(saved.status_code, 201)
        finding = saved.json()["outcome"]["findings"][0]
        self.assertEqual(
            (finding["locator"], finding["start"], finding["end"]), ("body/p:2", 0, 9)
        )
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(self.post(request_id=str(uuid4())).status_code, 409)
        self.assertEqual(BlindReading.objects.get().actor, self.user)
        second = self.post(
            previous_revision=1,
            request_id=str(uuid4()),
            seen_model=True,
            explicit_zero=True,
            findings=[],
        )
        self.assertEqual(second.status_code, 201)
        self.assertEqual(
            self.post(previous_revision=2, request_id=str(uuid4())).status_code, 400
        )
        self.assertEqual(summarize(Path("/missing"))["independent_reader_papers"], 0)

    def test_simulation_summary_is_practice_only_and_aggregate_only(self):
        path = self.root / "simulation.json"
        summary = {
            "version": "blind-reading-simulation-v1",
            "simulated": True,
            "study_id": self.study,
            "papers": 1,
            "simulated_reader_papers": 2,
            "method_counts": {"full_text": 1, "workbench_empty": 1},
            "verified_locations_by_kind": {"passage": 2},
            "receipts": [{"secret": "organizer-only"}],
        }
        path.write_text(json.dumps(summary))
        with self.settings(BLIND_READING_SIMULATION_REPORT=path):
            self.assertNotIn("simulation", self.client.get(self.url).json())
            with self.settings(BLIND_READING_PRACTICE=True):
                result = self.client.get(self.url).json()
                self.assertEqual(result["simulation"]["without_candidates"], 1)
                self.assertNotIn("organizer-only", str(result))
                path.write_text(json.dumps({**summary, "study_id": "another-panel"}))
                self.assertEqual(self.client.get(self.url).status_code, 503)

    def test_empty_workbench_is_assisted_and_not_independent_gold(self):
        self.assertEqual(
            self.post(reading_method="workbench_candidates").status_code, 400
        )
        response = self.post(reading_method="workbench_empty")
        self.assertEqual(response.status_code, 201)
        report = summarize(Path("/unused"))
        self.assertEqual(report["readings"][0]["reading_method"], "workbench_empty")
        self.assertEqual(report["independent_reader_papers"], 0)
        for update in ({"reading_method": "full_text"}, {}):
            self.assertEqual(
                self.post(
                    previous_revision=1, request_id=str(uuid4()), **update
                ).status_code,
                400,
            )

    def test_ambiguous_table_and_honest_zero(self):
        duplicate = {"kind": "table", "statement": "fixture", "quote": "8"}
        self.assertEqual(self.post(findings=[duplicate]).status_code, 400)
        self.assertEqual(self.post(findings=[]).status_code, 400)
        self.assertEqual(
            self.post(finished=False, explicit_zero=True, findings=[]).status_code, 400
        )
        saved = self.post(findings=[{**duplicate, "locator": "table-wrap:1/r:4/c:3"}])
        self.assertEqual(saved.status_code, 201)
        self.assertEqual(
            trace(saved.json()["outcome"]["findings"][0], {}, {}, [])["stage"],
            "table_outside_frozen_paragraph_inputs",
        )
        self.assertEqual(
            self.post(
                findings=[],
                explicit_zero=True,
                previous_revision=1,
                request_id=str(uuid4()),
            ).status_code,
            201,
        )
        report = summarize(Path("/missing"))
        self.assertEqual(report["independent_unique_papers"], 1)
        self.assertIsNone(report["semantic_recall"])
        self.assertEqual(report["readings"][0]["findings"], [])

    def test_access_integrity_and_unparsed_source(self):
        self.assertEqual(
            self.post(findings=[{**self.f, "quote": "not in paper"}]).status_code, 400
        )
        saved = self.post(
            findings=[
                {
                    **self.f,
                    "kind": "other",
                    "locator": "Figure 2",
                    "quote": "visual estimate",
                }
            ]
        )
        self.assertEqual(
            saved.json()["outcome"]["findings"][0]["source_check"], "pending"
        )
        self.client.logout()
        self.assertIn(self.client.get(self.url).status_code, (401, 403))
        key = self.root / "organizer.json"
        data = json.loads(key.read_bytes())
        data["papers"][0]["proof_sha256"] = "b" * 64
        key.write_text(json.dumps(data))
        with self.assertRaises(ValueError):
            read_pack()

    def test_practice_and_partial_cell_are_excluded(self):
        self.assertEqual(
            self.post(
                findings=[
                    {
                        "kind": "table",
                        "statement": "fixture",
                        "quote": "8.0",
                        "locator": "table-wrap:1/r:4/c:4",
                    }
                ]
            ).status_code,
            400,
        )
        with self.settings(BLIND_READING_PRACTICE=True):
            response = self.post()
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["outcome"]["practice"])
        self.assertEqual(
            self.post(previous_revision=1, request_id=str(uuid4())).status_code, 400
        )
        report = summarize(Path("/missing"))
        self.assertEqual(report["independent_reader_papers"], 0)
        self.assertEqual(report["reader_finding_counts_by_stage"], {})

    def test_source_overlap_is_only_a_lead(self):
        anchor = {
            "purpose": "evidence",
            "locator": "body/p:2",
            "passage_id": self.pid,
            "start": 0,
            "end": 10,
        }
        f = {
            **self.f,
            "start": 1,
            "end": 3,
            "locator": "body/p:2",
            "passage_id": self.pid,
            "source_check": "verified",
        }
        r = trace(f, {}, {}, [{"group_id": "E1", "anchors": [anchor]}])
        self.assertEqual(r["stage"], "candidate_at_source_requires_semantic_comparison")
        self.assertEqual(r["screening"], "missing_input")
