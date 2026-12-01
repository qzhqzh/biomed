import json
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.curation.decision import digest


@override_settings(BIOMED_ALL_AUTHENTICATED_CAN_REVIEW=False)
class OrganizerTableTests(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.enterContext(self.settings(RESULT_REVIEW_DIR=self.root))
        self.url = reverse("result-review-tables")
        self.user = get_user_model().objects.create_user("table-reader")

    def authorize(self):
        self.user.user_permissions.add(
            Permission.objects.get(codename="change_resultreview")
        )
        self.client.force_login(self.user)

    def freeze(self):
        study = self.root / "study"
        study.mkdir()
        (self.root / "audit").mkdir()
        public = {
            "pmid": "12",
            "pmcid": "PMC42",
            "title": "Source title",
            "version_id": "v1",
            "sha256": "a" * 64,
        }

        def cell(loc, value):
            return {"text": value, "locator": f"table-wrap:1/{loc}"}

        header, stub, val = (
            cell("r:1/c:2", "P"),
            cell("r:2/c:1", "Overall"),
            cell("r:2/c:2", "< 0.01"),
        )
        src = {
            **{k: public[k] for k in ("version_id", "sha256")},
            "locations": [{"kind": "table", **c} for c in (header, stub, val)],
        }
        (study / "12.json").write_text(json.dumps(src))
        private = {
            **public,
            "batch": "fixture",
            "stratum": "zero_candidates",
            "source_snapshot_sha256": "b" * 64,
            "proof_sha256": digest(src),
        }
        key = {
            "version": "blind-finding-study-v1",
            "seed": "fixture",
            "papers": [private],
        }
        identity = digest(key)
        (study / "catalog.json").write_text(
            json.dumps(
                {"version": key["version"], "study_id": identity, "papers": [public]}
            )
        )
        (study / "organizer.json").write_text(json.dumps({**key, "study_id": identity}))
        p = {
            "batch": "fixture",
            "stratum": "zero_candidates",
            "pmid": "12",
            "source_sha256": public["sha256"],
            "snapshot_sha256": private["source_snapshot_sha256"],
            "version_id": "v1",
            "tables": [
                {
                    "label": "Table 1",
                    "locator": "table-wrap:1",
                    "source_id": "tab1",
                    "caption": "<script>sample()</script>",
                    "footnotes": [],
                    "p_cells": [
                        {
                            "column_headers": [header],
                            "row_label": stub,
                            "cell": val,
                            "other_cells_on_source_row": [],
                            "magnitude_in_frozen_passages": False,
                        }
                    ],
                }
            ],
        }
        report = {
            "schema": "table-opportunity-audit-v1",
            "study_id": identity,
            "papers": [p],
            "separate_batch": {"papers": [{"pmid": "secret-other-batch"}]},
        }
        dest = self.root / "audit/table-opportunities-v1.json"
        dest.write_text(json.dumps(report))
        return dest, report

    def test_scope_access_and_html(self):
        self.freeze()
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.authorize()
        response = self.client.get(self.url)
        for expected in (
            "优先级 1",
            "Overall",
            "&lt; 0.01",
            "PMC42/#tab1",
            "&lt;script&gt;sample()&lt;/script&gt;",
        ):
            self.assertContains(response, expected)
        self.assertNotContains(response, "<script>sample()")
        self.assertNotContains(response, "secret-other-batch")
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)

    def test_study_and_raw_table_coordinates(self):
        self.authorize()
        self.assertContains(self.client.get(self.url), "尚未配置")
        dest, report = self.freeze()
        dest.write_text(json.dumps({**report, "study_id": "unrelated"}))
        self.assertEqual(self.client.get(self.url).status_code, 503)
        report["papers"][0]["tables"][0]["p_cells"][0]["cell"]["text"] = "0.1"
        dest.write_text(json.dumps(report))
        self.assertEqual(self.client.get(self.url).status_code, 503)
