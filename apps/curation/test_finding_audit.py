from copy import deepcopy
from unittest import TestCase

from apps.curation.decision import digest as snapshot_digest
from apps.curation.finding_audit import audit_bundle
from apps.curation.knowledge_storage import SCHEMA

VID = "1e280ea0-4554-4d7a-a1d7-25fb8a268153"
PID = "55c3bdea-2ee9-4a94-9dd0-07ca1ebcb148"
TEXT = "In group A, the pain score changed from 18 to 12 units. A second endpoint was recorded."
QUOTE = {
    "passage_id": PID,
    "purpose": "evidence",
    "parser_version": "test",
    "locator": "body/p:3",
    "start": 0,
    "end": len(TEXT),
    "quote": TEXT,
    "attributes": {"alias": "P3", "input_role": "anchor"},
}


def frozen(text=TEXT):
    passages = [
        {
            "id": PID,
            "version_id": VID,
            "parser_version": "test",
            "locator": "body/p:3",
            "ordinal": 2,
            "text": text,
        }
    ]
    doc = {
        "pmid": "1234",
        "title": "Fixture",
        "fulltext_version_id": VID,
        "versions": [{"id": VID, "sha256": "a" * 64, "integrity_status": "valid"}],
        "passages": passages,
        "passages_sha256": snapshot_digest(passages),
    }
    snapshot = {"documents": [doc]}
    return {"snapshot": snapshot, "sha256": snapshot_digest(snapshot)}


def row(group_id="g1"):
    return {
        "group_id": group_id,
        "article": {"pmid": "1234"},
        "version_id": VID,
        "source_sha256": "a" * 64,
        "entities": [],
        "fact": {
            "relation": "treatment_outcome",
            "population": "group A",
            "scope": "original-study",
            "results": [
                {
                    "measure": "pain score",
                    "group": "A",
                    "value": "18 to 12 units",
                    "passage": "P3",
                }
            ],
            "evidence": ["P3"],
        },
        "assessment": {
            "execution": {"status": "complete"},
            "compatibility": {"status": "not_representable"},
        },
        "anchors": [deepcopy(QUOTE)],
    }


def report(records, source=None):
    bundle = {
        "schema_version": SCHEMA,
        "source_run": "qa-synthetic",
        "records": records,
    }
    return audit_bundle(bundle, source or frozen(), ["1234"])["articles"][0]


class FindingAuditTests(TestCase):
    def test_link_returns_all_ids_and_source_span_without_changing_input(self):
        a, b = row(), row("g2")
        b["fact"]["population"] = "a subgroup"
        before = deepcopy([a, b])
        first = report([a, b])
        self.assertEqual([a, b], before)
        self.assertEqual(report([b, a]), first)
        (suggestion,) = first["duplicate_suggestions"]
        self.assertEqual(suggestion["member_ids"], ["g1", "g2"])
        self.assertEqual(suggestion["differences"], ["population"])
        match = suggestion["source_match"]
        self.assertEqual(TEXT[match["start"] : match["end"]], TEXT.split(". ")[0] + ".")
        self.assertEqual(len(first["records"]), 2)
        self.assertEqual(first["summary"]["stage_counts"], {"outside_target": 2})
        self.assertEqual(suggestion["status"], "context_differs")

    def test_shared_paragraph_alone_is_insufficient(self):
        for field, value in [
            ("measure", "unrelated score"),
            ("value", "21 to 12"),
            ("value", "18 only"),
        ]:
            with self.subTest(field=field, value=value):
                a, b = row(), row("g2")
                for candidate in (a, b):
                    candidate["fact"]["results"][0][field] = value
                self.assertEqual(report([a, b])["duplicate_suggestions"], [])
        a, b = row(), row("g2")
        b["fact"]["direction"] = "worse"
        self.assertEqual(report([a, b])["duplicate_suggestions"], [])
        b = row("g2")
        b["fact"]["results"].append({"measure": "another", "group": "A", "value": "2"})
        self.assertEqual(report([a, b])["duplicate_suggestions"], [])

    def test_ambiguous_sentence_or_numeric_inequality_rejected(self):
        duplicated = TEXT + " " + TEXT
        a, b = row(), row("g2")
        for item in (a, b):
            item["anchors"][0].update(end=len(duplicated), quote=duplicated)
        self.assertEqual(
            report([a, b], frozen(duplicated))["duplicate_suggestions"], []
        )
        a, b = row(), row("g2")
        for item in (a, b):
            item["fact"]["results"][0]["value"] = "18 to <12"
        self.assertEqual(report([a, b])["duplicate_suggestions"], [])

    def test_scope_requires_evidence_about_the_candidate_only(self):
        non_extracted = row("g1")
        non_extracted["fact"] = {}
        incomplete = row("g2")
        incomplete["fact"]["entity_roles"] = {}
        ready, entity, missing, preview = (row(g) for g in ("g3", "g4", "g5", "g6"))
        ready["assessment"]["compatibility"] = {
            "status": "offline_validated",
            "contract_validation": {"valid": True},
        }
        entity["assessment"]["compatibility"] = {"status": "ready_after_entity_sync"}
        missing["assessment"]["compatibility"] = {
            "status": "offline_validated",
            "contract_validation": {"valid": False},
        }
        preview["assessment"]["compatibility"] = {"status": "preview_validated"}
        entries = report([non_extracted, incomplete, ready, entity, missing, preview])[
            "records"
        ]
        self.assertEqual(
            [r["stage"] for r in entries],
            [
                "not_extracted",
                "extraction_incomplete",
                "offline_validated",
                "entity_resolution",
                "unknown",
                "needs_validation",
            ],
        )
        self.assertEqual(entries[2]["tier"], "strict")
        self.assertIn("inconsistent_offline_validation", entries[4]["reason_codes"])
        self.assertEqual(report([])["coverage"], "no_rows_in_bundle")
        self.assertEqual(report([])["summary"]["stage_counts"], {})

    def test_rejects_stale_mismatched_and_duplicate_inputs(self):
        cases = []
        old_snapshot = frozen()
        old_snapshot["snapshot"]["documents"][0]["passages"][0]["text"] = "different"
        cases.append(([row()], old_snapshot))
        for key, value in [
            ("quote", TEXT.upper()),
            ("start", 2),
            ("end", len(TEXT) + 1),
            ("locator", "body/p:29"),
        ]:
            a = row()
            a["anchors"][0][key] = value
            cases.append(([a], frozen()))
        a = row()
        a["source_sha256"] = "b" * 64
        cases.extend([([a], frozen()), ([row(), row()], frozen())])
        for records, snapshot in cases:
            with self.assertRaises(ValueError):
                report(records, snapshot)


class CrossPassageTests(TestCase):
    @staticmethod
    def sources(first, second):
        import uuid

        snapshot = frozen(first)
        doc = snapshot["snapshot"]["documents"][0]
        doc["passages"].append(
            {
                **doc["passages"][0],
                "id": str(uuid.UUID(int=2)),
                "ordinal": 3,
                "locator": "front/article-meta/abstract/p:1",
                "text": second,
            }
        )
        doc["passages_sha256"] = snapshot_digest(doc["passages"])
        snapshot["sha256"] = snapshot_digest(snapshot["snapshot"])
        return snapshot

    @staticmethod
    def candidate(group, passage):
        result = row(group)
        result["anchors"][0].update(
            passage_id=passage["id"],
            locator=passage["locator"],
            end=len(passage["text"]),
            quote=passage["text"],
        )
        return result

    def test_distinct_spans_anchor_pairs_and_context(self):
        sentence = "In group A, the pain score changed from 18 to 12 units."
        source = self.sources(
            sentence, "However, in group A, the pain score changed from 18 to 12 units."
        )
        a, b = [
            self.candidate(g, p)
            for g, p in zip(
                ["g1", "g2"], source["snapshot"]["documents"][0]["passages"]
            )
        ]
        article = report([a, b], source)
        self.assertEqual(article["duplicate_suggestions"], [])
        (link,) = article["cross_passage_suggestions"]
        self.assertEqual(link["kind"], "repeated_wording")
        self.assertEqual(link["candidate_pairs"], [["g1", "g2"]])
        self.assertEqual([s["member_ids"] for s in link["sources"]], [["g1"], ["g2"]])
        for field in [
            "population",
            "comparator",
            "treatment",
            "conditions",
            "direction",
            "significance",
            "timepoint",
            "drug_names",
            "conclusion",
        ]:
            with self.subTest(field=field):
                changed = deepcopy(b)
                changed["fact"][field] = "different"
                self.assertEqual(
                    report([a, changed], source)["cross_passage_suggestions"][0][
                        "candidate_pairs"
                    ],
                    [],
                )
        only = report([a], source)["cross_passage_suggestions"][0]
        self.assertEqual(only["candidate_pairs"], [])
        self.assertEqual(only["sources"][1]["member_ids"], [])

    def test_distinct_population_endpoint_units_values_and_time_do_not_merge(self):
        text = "At 6 weeks, adults in group A had a pain score of 18 versus 12 mm in group B."
        for other in [
            text.replace("6 weeks", "6 months"),
            text.replace("adults", "children"),
            text.replace("group A", "group B", 1),
            text.replace("pain score", "response score"),
            text.replace("18 versus 12", "12 versus 18"),
            text.replace("12 mm", "12 mM"),
            "Previously, " + text.lower(),
            text.replace("12 mm", "<12 mm"),
        ]:
            with self.subTest(other=other):
                source = self.sources(text, other)
                a = self.candidate(
                    "g1", source["snapshot"]["documents"][0]["passages"][0]
                )
                self.assertEqual(report([a], source)["cross_passage_suggestions"], [])

    def test_shared_estimate_and_interval_difference_are_only_source_clues(self):
        text = "At 6 months, adults with marker expression had higher pain score (OR = 2.34; 95% CI: 1.23–4.80)."
        body = "Pain score was higher at 6 months in adults with marker expression (odds ratio 2.34, 95% confidence interval 1.23–4.80)."
        controls = [
            (body, "shared_estimate"),
            (body.replace("4.80", "4.81"), "interval_difference"),
            (body.replace("6 months", "12 months"), None),
            (
                body.replace("pain score", "response").replace(
                    "Pain score", "Response"
                ),
                None,
            ),
            (body.replace("2.34", "2.35"), None),
            (body.replace("95%", "90%"), None),
            (body.replace("odds ratio", "hazard ratio"), None),
            (body.replace("was higher", "was not higher"), None),
            (body.replace("marker expression", "obesity"), None),
            (body.replace("1.23–4.80", "1.21–4.81"), None),
            ("Prior studies reported that " + body, None),
        ]
        for other, expected in controls:
            with self.subTest(other=other):
                source = self.sources(text, other)
                a = self.candidate(
                    "g1", source["snapshot"]["documents"][0]["passages"][0]
                )
                a["fact"]["results"][0].update(
                    group="adults with marker expression",
                    value="OR = 2.34; 95% CI: 1.23–4.80",
                )
                self.assertEqual(
                    [
                        s["kind"]
                        for s in report([a], source)["cross_passage_suggestions"]
                    ],
                    [expected] if expected else [],
                )
