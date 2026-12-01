import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from apps.curation.decision import digest
from apps.curation.jats_tables import project_tables
from scripts.audit_table_opportunities import (
    paragraph_numbers,
    processing_stratum,
    save_private,
    table_leads,
    verify_proof,
)


def projected(content):
    xml = f"<article><body><table-wrap><table>{content}</table></table-wrap></body></article>"
    return project_tables(xml.encode())[0]


class TableOpportunityTests(unittest.TestCase):
    def test_explicit_header_inherited_row_and_original_operator(self):
        table = projected("""
        <thead><tr><th rowspan="2">Group</th><th colspan="2">Outcome A</th></tr>
        <tr><th>Estimate</th><th>Adjusted P-value</th></tr></thead>
        <tbody><tr><td rowspan="2">Group A</td><td>0.2</td><td>&lt;.050</td></tr>
        <tr><td>0.1</td><td>0.038</td></tr></tbody>""")
        numbers = paragraph_numbers([{"text": "Results included P=5e-2 and 0.0381."}])
        results = table_leads(table, numbers)
        self.assertEqual(
            [r["magnitude_in_frozen_passages"] for r in results], [True, False]
        )
        self.assertEqual(results[0]["cell"]["text"], "<.050")
        neighbors = results[0]["other_cells_on_source_row"]
        self.assertEqual([n["cell"]["text"] for n in neighbors], ["0.2"])
        self.assertEqual(
            [h["text"] for h in neighbors[0]["column_headers"]],
            ["Outcome A", "Estimate"],
        )
        self.assertEqual(results[1]["cell"]["locator"], "table-wrap:1/r:4/c:3")
        self.assertEqual(results[1]["row_label"]["locator"], "table-wrap:1/r:3/c:1")
        self.assertEqual(
            [h["text"] for h in results[0]["column_headers"]],
            ["Outcome A", "Adjusted P-value"],
        )

    def test_reject_ambiguous_cells_stubs_and_statistics(self):
        table = projected("""
        <thead><tr><th>Outcome</th><th>P</th><th>P for trend</th></tr></thead>
        <tbody><tr><td>Group A</td><td>1.05</td><td>0.004</td></tr>
        <tr><td>Group B</td><td colspan="2">0.04</td></tr>
        <tr><td>Group C</td><td>n.s.</td><td>0.005</td></tr>
        <tr><td></td><td>.03</td><td></td></tr></tbody>""")
        self.assertEqual(table_leads(table, {Decimal("0.03")}), [])

    def test_proof_binding_and_processing_state(self):
        self.assertEqual(processing_stratum("partial", []), "partial")
        self.assertEqual(processing_stratum("completed", []), "zero_candidates")
        self.assertEqual(processing_stratum("excluded", []), "excluded")
        doc = {"passages": [{"id": "id1", "text": "original", "locator": "body/p:1"}]}
        proof = {
            "sha256": "sha",
            "version_id": "v1",
            "locations": [
                {
                    "kind": "passage",
                    "locator": "body/p:1",
                    "text": "original",
                    "passage_id": "id1",
                }
            ],
        }
        paper = {
            "pmid": "1",
            "version_id": "v1",
            "sha256": "sha",
            "tables": 0,
            "proof_sha256": digest(proof),
        }
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)
            (path / "1.json").write_text(json.dumps(proof))
            verify_proof(path, paper, doc, [])
            doc["passages"][0]["text"] = "altered"
            with self.assertRaises(ValueError):
                verify_proof(path, paper, doc, [])

    def test_private_immutable_output(self):
        with tempfile.TemporaryDirectory() as d:
            output = Path(d) / "organizer" / "report.json"
            save_private({"test": 1}, output)
            self.assertEqual(output.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                save_private({"test": 2}, output)
            self.assertEqual(json.loads(output.read_bytes()), {"test": 1})

    def test_queue_prioritizes_tables_and_keeps_distinct_model_headers(self):
        from scripts.table_review_queue import render_queue, review_groups

        table = projected("""
        <thead><tr><th rowspan="2">Group</th><th colspan="2">Model A</th><th colspan="2">Model B</th></tr>
        <tr><th>Estimate</th><th>P value</th><th>Estimate</th><th>P value</th></tr></thead>
        <tbody><tr><td>Group A</td><td>0.5</td><td>0.02</td><td>1.1</td><td>0.02</td></tr>
        <tr><td>Group B</td><td>0.7</td><td>0.038</td><td>1.2</td><td>0.02</td></tr></tbody>""")
        table["p_cells"] = table_leads(table, {Decimal("0.02")})
        table["source_id"] = "table1"
        shared = {"tables": [table], "version_id": "v", "pmcid": "PMC100"}
        papers = [
            {**shared, "pmid": pmid, "stratum": s}
            for pmid, s in (
                ("11", "complete_with_candidates"),
                ("22", "zero_candidates"),
                ("33", "excluded"),
            )
        ]
        groups = review_groups(papers)
        self.assertEqual([g["priority"] for g in groups], [1, 2, 3, 4, 5, 5])
        self.assertEqual((groups[0]["paper"]["pmid"], groups[0]["missing"]), ("22", 1))
        self.assertEqual([len(g["cells"]) for g in groups], [2] * 6)
        self.assertEqual(groups[0]["parent_headers"][0]["text"], "Model A")
        out = render_queue({"papers": papers})
        self.assertIn("6 个核读组", out)
        self.assertIn("(#review-1-1)", out)
        self.assertIn('<a id="review-1-1"></a>', out)
        self.assertIn("https://pmc.ncbi.nlm.nih.gov/articles/PMC100/#table1", out)
        self.assertIn("table-wrap:1/r:4/c:3", out)
        self.assertIn("Model A / Estimate = 0.7", out)
