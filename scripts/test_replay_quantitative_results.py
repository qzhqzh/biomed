import unittest
from uuid import uuid4

from scripts.replay_quantitative_results import result_ranges, select


def select_in_sections(source):
    sections = result_ranges(source.encode())
    locations = [
        {"kind": "passage", "passage_id": str(uuid4()), "locator": key, "text": value}
        for key, (value, _) in sections.items()
    ]
    return select({"locations": locations}, sections)


class QuantitativeReplayTests(unittest.TestCase):
    def test_reject_background_methods_captions_prior_reports_and_thresholds(self):
        xml = """<article><body>
        <sec><title>Introduction</title><p>Previous cohorts showed 40% total remission.</p></sec>
        <sec><title>Methods</title><p>The control cohort was assigned a 20% lower target.</p></sec>
        <sec><title>Results</title><p>Reid et al. reported a 30% rate in their cohort.</p>
        <p>P &lt; 0.05 was considered statistically significant for all comparisons.</p>
        <fig><caption><p>The median age was 23 years in the diagram.</p></caption></fig>
        <p>In our cohort the endpoint was reached in 40% of participants.</p></sec>
        </body></article>"""
        results = select_in_sections(xml)
        self.assertEqual([f["locator"] for f in results], ["body/p:6"])
        self.assertEqual(
            results[0]["quote"],
            "In our cohort the endpoint was reached in 40% of participants.",
        )

    def test_labelled_abstract_offsets_and_true_negative_comparisons(self):
        xml = """<article><front><article-meta><abstract><p>Background: Response was 75% in earlier trials. Methods: The study target was 15%. Results: Groups did not differ in the primary comparison (p = 0.57). Conclusions: Response was 40% higher historically.</p></abstract></article-meta></front></article>"""
        (item,) = select_in_sections(xml)
        self.assertTrue(item["explicit_null_wording"])
        self.assertEqual(
            item["quote"], "Groups did not differ in the primary comparison (p = 0.57)."
        )
        self.assertEqual(
            item["quote"],
            result_ranges(xml.encode())[item["locator"]][0][
                item["start"] : item["end"]
            ],
        )

    def test_source_order_paper_limit_and_negative_slot(self):
        contents = [
            f"<p>The measured response was {value}% higher in the first group.</p>"
            for value in [12, 18, 15]
        ]
        contents.append(
            "<p>No significant difference was observed in the primary comparison (p=0.20).</p>"
        )
        xml = (
            "<article><body><sec sec-type='results'>"
            + "".join(contents)
            + "</sec></body></article>"
        )
        results = select_in_sections(xml)
        self.assertEqual(
            [f["locator"] for f in results], ["body/p:4", "body/p:1", "body/p:2"]
        )
        self.assertIn("12%", results[1]["quote"])
