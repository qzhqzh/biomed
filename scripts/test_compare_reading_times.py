from collections import Counter, defaultdict
from copy import deepcopy
from unittest import TestCase

from scripts.compare_reading_times import (
    ASSISTED,
    build_plan,
    compare,
    digest,
    reader_sheet,
)


def inputs():
    papers = [
        {
            "pmid": str(100 + i),
            "pmcid": "PMC" + str(200 + i),
            "stratum": group,
            "private": "organizer-only-fixture",
        }
        for i, group in enumerate(["secret1"] * 3 + ["secret2"] * 3 + ["secret3"] * 2)
    ]
    identity = {
        "version": "blind-finding-study-v1",
        "seed": "fixture",
        "papers": papers,
    }
    source = {**identity, "study_id": digest(identity)}
    plan = build_plan(
        source, "alpha", "beta", "https://example.invalid", "https://example.invalid"
    )
    return source, plan


def submission(plan, assignment, role):
    return {
        "actor": plan[role],
        "pmid": assignment["pmid"],
        "revision": 1,
        "seconds": 20,
        "seen_model": assignment[role] == ASSISTED,
        "practice": False,
    }


class PairedReadingTests(TestCase):
    def test_balanced_repeatable_and_blind(self):
        source, plan = inputs()
        self.assertEqual(inputs()[1], plan)
        groups = {p["pmid"]: p["stratum"] for p in source["papers"]}
        counts = defaultdict(Counter)
        previous = None
        for a in plan["assignments"]:
            self.assertNotEqual(a["reader_a"], a["reader_b"])
            self.assertNotEqual(previous, a["reader_a"])
            previous = a["reader_a"]
            counts[groups[a["pmid"]]][a["reader_a"]] += 1
        for count in counts.values():
            self.assertLessEqual(abs(count["workbench"] - count["full_text"]), 1)
        text = reader_sheet(plan, "reader_a")
        for secret in ("secret1", "organizer-only-fixture", "beta"):
            self.assertNotIn(secret, text)
        for a in plan["assignments"]:
            self.assertIn(a["pmcid"], text)
            self.assertEqual(
                f"facts/?pmid={a['pmid']})" in text, a["reader_a"] == ASSISTED
            )

    def test_assisted_links_pin_the_frozen_batch_without_showing_it_to_the_fulltext_arm(
        self,
    ):
        source, _ = inputs()
        for paper in source["papers"]:
            paper["batch"] = "kp-fixture"
        source["study_id"] = digest(
            {k: source[k] for k in ("version", "seed", "papers")}
        )
        plan = build_plan(
            source,
            "alpha",
            "beta",
            "https://example.invalid",
            "https://example.invalid",
        )
        sheet = reader_sheet(plan, "reader_a")
        for a in plan["assignments"]:
            link = f"pmid={a['pmid']}&source_run=kp-fixture"
            self.assertEqual(link in sheet, a["reader_a"] == ASSISTED)

    def test_pairs_missing_mismatched_zero_and_practice(self):
        source, plan = inputs()
        out = {"study_id": source["study_id"], "readings": []}
        self.assertIsNone(compare(source, plan, out)["mean_difference_seconds"])
        for i, a in enumerate(plan["assignments"][:4]):
            for role in ("reader_a", "reader_b"):
                r = submission(plan, a, role)
                if i == 0:
                    r["seconds"] = 45 if not r["seen_model"] else 17
                elif role == "reader_a":
                    if i == 1:
                        r["seen_model"] = not r["seen_model"]
                    elif i == 2:
                        r["seconds"] = 0
                    elif i == 3:
                        r["practice"] = True
                out["readings"].append(r)
        res = compare(source, plan, out)
        self.assertEqual(res["complete_pairs"], 1)
        self.assertEqual(res["mean_difference_seconds"], 28)
        issues = {
            c
            for row in res["excluded_pairs"]
            for e in row["invalid_or_missing"]
            for c in e["reasons"]
        }
        self.assertEqual(
            issues,
            {
                "missing_submission",
                "reported_exposure_disagrees_with_assignment",
                "invalid_duration",
                "practice_submission",
            },
        )
        self.assertEqual(
            sum(v["complete"] for v in res["coverage_by_stratum"].values()), 1
        )

    def test_empty_workbench_pairs_and_known_prior_exposure(self):
        source, plan = inputs()
        assignment = plan["assignments"][0]
        rows = [submission(plan, assignment, r) for r in ("reader_a", "reader_b")]
        independent, assisted = sorted(rows, key=lambda r: r["seen_model"])
        independent.update(reading_method="full_text", seconds=28)
        assisted.update(reading_method="workbench_empty", seen_model=False, seconds=37)
        report = {"study_id": plan["study_id"], "readings": rows}
        self.assertEqual(compare(source, plan, report)["mean_difference_seconds"], -9)
        assisted.update(reading_method="prior_exposure", seen_model=True)
        self.assertEqual(compare(source, plan, report)["complete_pairs"], 0)

    def test_rejects_mixed_studies_edits_and_duplicate_revisions(self):
        source, plan = inputs()
        readings = {"study_id": source["study_id"], "readings": []}
        bad = deepcopy(plan)
        bad["reader_a"] = "another-researcher"
        bad_source = deepcopy(source)
        bad_source["papers"][0]["stratum"] = "changed"
        row = submission(plan, plan["assignments"][0], "reader_a")
        for s, p, r in [
            (bad_source, plan, readings),
            (source, bad, readings),
            (source, plan, {**readings, "study_id": "wrong"}),
            (source, plan, {**readings, "readings": [row, {**row, "revision": 2}]}),
        ]:
            with self.assertRaises(ValueError):
                compare(s, p, r)
        with self.assertRaises(ValueError):
            build_plan(
                source,
                "alpha",
                "alpha",
                "https://example.invalid",
                "https://example.invalid",
            )
