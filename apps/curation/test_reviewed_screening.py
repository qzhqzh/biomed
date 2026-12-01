import io
import json
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase

from apps.curation.decision import digest
from apps.curation.models import Material, MaterialVersion, Passage
from scripts.benchmark_passage_screening import IDENTITY_FIELDS, VERSION


class ReviewedScreeningTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        material = Material.objects.create(
            source_key="fixture:replay", title="Fixture", identifiers={"pubmed": "123"}
        )
        self.version = MaterialVersion.objects.create(
            material=material, sha256="a" * 64
        )
        self.passages = [
            Passage.objects.create(
                version=self.version,
                parser_version="v1",
                ordinal=i,
                locator=f"results:{i}",
                text=f"Fixture sentence {i}.",
            )
            for i in range(6)
        ]
        self.client.force_login(
            get_user_model().objects.create_user("qa-reviewer", is_superuser=True)
        )
        self.rows = []
        for p in self.passages[:5]:
            row = {
                "id": p.pk.hex,
                "pmid": "123",
                "version_id": self.version.pk.hex,
                "source_sha256": self.version.sha256,
                "parser_version": "v1",
                "ordinal": p.ordinal,
                "locator": p.locator,
                "text": p.text,
                "title": "Fixture",
                "previous_text": "",
                "next_text": "",
            }
            row["input_sha256"] = digest(row)
            self.rows.append(row)
        config = {
            "version": VERSION,
            "model_id": "Qwen/Qwen3.5-9B",
            "backend": "qwen35",
            "revision": "fixture",
            "definition": {"prompt": "Frozen test definition.", "version": "test"},
        }
        dataset = {
            "documents": [
                {
                    "pmid": "123",
                    "version_id": self.version.pk.hex,
                    "source_sha256": self.version.sha256,
                    "passage_count": 5,
                }
            ],
            "records": self.rows,
        }
        self.manifest = {
            "config": config,
            "config_sha256": digest(config),
            "records": 5,
            "definition_sha256": digest(config["definition"]),
            "input_sha256": digest(dataset),
        }
        self.write("manifest.json", self.manifest)
        self.write("inputs.json", dataset)
        for row, decision in zip(self.rows, [True, False, None, True], strict=False):
            record = {k: row[k] for k in IDENTITY_FIELDS}
            record.update(
                config_sha256=digest(config),
                status="abstained" if decision is None else "classified",
                relevant=decision,
                raw_output=json.dumps({"relevant": decision}),
                seconds=1,
                input_tokens=10,
                output_tokens=1,
            )
            self.write(f"result-{row['id']}.json", record)

    def write(self, name, value):
        (self.root / name).write_text(json.dumps(value))

    def run_command(self, relation="prognostic"):
        output = io.StringIO()
        call_command(
            "evaluate_reviewed_screening",
            "--version",
            str(self.version.pk),
            "--evidence-type",
            relation,
            "--model-output",
            str(self.root),
            stdout=output,
        )
        return json.loads(output.getvalue())

    def annotate(self, index, relation, *, empty=False):
        p = self.passages[index]
        url = f"/api/v1/curation/knowledge/passages/{p.pk}/annotations/"
        state = self.client.get(url).json()
        body = {
            "request_id": str(uuid.uuid4()),
            "previous_revision": state["revision"],
            "version_id": str(self.version.pk),
            "passage_sha256": state["passage"]["sha256"],
        }
        if empty:
            body.update(kind="coverage", evidence_type=relation, reference_ids=[])
        else:
            body.update(
                kind="missed_finding",
                start=0,
                end=len(p.text),
                quote=p.text,
                statement="No significant relationship.",
                fields={"relation": relation},
            )
        response = self.client.post(url, body, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)

    def test_no_reference_no_rate_and_scope_is_never_a_binary_negative(self):
        result = self.run_command()
        self.assertIsNone(result["selected_per_human_positive"])
        self.assertEqual(result["unknown_among_inputs"], 5)
        self.annotate(0, "diagnostic")
        self.annotate(1, "prognostic", empty=True)
        result = self.run_command()
        self.assertEqual(result["reviewed_empty_for_type"], 1)
        self.assertEqual(result["human_positive_passages"], 0)
        self.assertIsNone(result["selected_per_human_positive"])
        self.assertEqual(result["unknown_among_inputs"], 4)

    def test_classified_unresolved_and_missing_use_identical_human_denominator(self):
        for i in (0, 1, 2, 4, 5):
            self.annotate(i, "prognostic")
        # Scientific null result is still human-positive for selection of a relevant paragraph.
        report = self.run_command()
        self.assertEqual(report["human_positive_passages"], 5)
        for key in (
            "selected",
            "not_selected",
            "unresolved",
            "missing_checkpoint",
            "missing_input",
        ):
            self.assertEqual(report[key + "_human_positive"], 1)
        self.assertEqual(report["selected_per_human_positive"], 0.2)
        self.assertEqual(report["unknown_among_inputs"], 1)
        self.assertEqual(len(report["model_gaps"]), 2)

    def test_tampering_version_mismatch_and_raw_checkpoint_fail_closed(self):
        Passage.objects.filter(pk=self.passages[0].pk).update(text="Changed.")
        with self.assertRaises(CommandError):
            self.run_command()
        Passage.objects.filter(pk=self.passages[0].pk).update(
            text=self.passages[0].text
        )
        name = f"result-{self.rows[0]['id']}.json"
        row = json.loads((self.root / name).read_text())
        self.write(name, {**row, "raw_output": '{"relevant": false}'})
        with self.assertRaises(CommandError):
            self.run_command()
        self.write(name, row)
        self.version.sha256 = "c" * 64
        self.version.save()
        with self.assertRaises(CommandError):
            self.run_command()
        self.write("manifest.json", {**self.manifest, "config_sha256": "0" * 64})
        with self.assertRaises(CommandError):
            self.run_command()
