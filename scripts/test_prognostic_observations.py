import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from apps.curation.prognostic_facts import PROFILE, observation
from scripts.extract_prognostic_observations import deliver
from scripts.knowledge_worker import Worker
from scripts.prepare_knowledge_intake import freeze


class PrognosticObservationTests(unittest.TestCase):
    def setUp(self):
        sentence = "The index had no significant association with toxicity or survival."
        self.window = {
            "CENTER": {
                "id": "p2",
                "locator": "body/p:2",
                "parser_version": "1",
                "text": "Results. " + sentence,
                "pmid": "1",
            },
            "PREVIOUS": {
                "id": "p1",
                "locator": "body/p:1",
                "parser_version": "1",
                "text": "We enrolled older adults.",
                "pmid": "1",
            },
        }
        self.article = {"pmid": "1", "version_id": "v", "source_sha256": "sha"}
        self.sample = {
            "relation": "prognostic",
            "subject": "index",
            "endpoint": "survival",
            "value": "no significant association",
            "quote": sentence,
            "direction": "unspecified",
            "significance": "not_significant",
            "population": {"passage": "PREVIOUS", "text": "older adults"},
            "comparator": None,
            "conditions": [],
        }

    def test_distinct_endpoints_share_source_and_qualifiers(self):
        first = observation(self.sample, self.window, self.article)
        second = observation(
            {**self.sample, "relation": "toxicity", "endpoint": "toxicity"},
            self.window,
            self.article,
        )
        self.assertNotEqual(first["group_id"], second["group_id"])
        self.assertEqual(first["anchors"], second["anchors"])
        for anchor, source in zip(first["anchors"], self.window.values(), strict=True):
            self.assertEqual(
                source["text"][anchor["start"] : anchor["end"]], anchor["quote"]
            )
        self.assertEqual(
            first["fact"]["results"][0]["value"], "no significant association"
        )
        self.assertEqual(first["fact"]["observed_feature"], "index")
        self.assertIsNone(first["fact"]["scope"])
        self.assertIsNone(first["fact"]["treatment"])
        self.assertEqual(
            first["assessment"]["compatibility"]["status"], "not_evaluated"
        )

    def test_no_guessing_or_cross_passage_result(self):
        for changes in (
            {"quote": self.window["PREVIOUS"]["text"]},
            {"endpoint": "disease-free survival"},
            {"value": "HR 2.2"},
            {"population": {"passage": "NEXT", "text": "lung cancer"}},
            {"relation": "treatment_outcome"},
            {"conditions": "all patients"},
        ):
            with (
                self.subTest(changes=changes),
                self.assertRaises((TypeError, ValueError)),
            ):
                observation({**self.sample, **changes}, self.window, self.article)
        duplicate = dict(
            self.window,
            CENTER={**self.window["CENTER"], "text": self.sample["quote"] * 2},
        )
        with self.assertRaisesRegex(ValueError, "unique verbatim"):
            observation(self.sample, duplicate, self.article)

    def test_failed_items_do_not_discard_valid_siblings_or_become_negatives(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for f in (
                "inputs.json",
                "definition.json",
                "sources.json",
                "model/manifest.json",
            ):
                freeze(root / f, {})
            model = {
                "p2": {
                    "status": "classified",
                    "payload": {
                        "facts": [
                            self.sample,
                            {**self.sample, "endpoint": "wrong"},
                            self.sample,
                        ]
                    },
                }
            }
            args = (root, {"1": self.article}, {"p2": self.window}, model)
            summary, bundles = deliver(*args)
            self.assertEqual(
                (summary["records"], summary["state"], len(summary["unresolved"])),
                (1, "partial", 1),
            )
            self.assertEqual(len(bundles), 1)
            self.assertEqual(deliver(*args), (summary, bundles))
            with self.assertRaisesRegex(ValueError, "coverage"):
                deliver(root, {}, {"p2": self.window}, {})

    def test_worker_profile_is_additive_and_old_batches_do_not_run_supplement(self):
        for profile in ("target-clinical-focus-v1", PROFILE):
            with (
                self.subTest(profile=profile),
                tempfile.TemporaryDirectory() as directory,
            ):
                worker = Mock(
                    root=Path(directory),
                    method={"id": "method", "clinical_profile": profile},
                    cfg={"dictionary": "dictionary.json"},
                )
                worker.prepare.return_value = ("source", "selection")
                folder = worker.root / "batches" / "B"

                def stage(command, *args, folder=folder):
                    if "scripts/extract_prognostic_observations.py" in command:
                        freeze(
                            folder / "prognostic-observations/summary.json",
                            {"records": 1},
                        )

                worker.child.side_effect = stage
                with patch(
                    "scripts.knowledge_worker.batch_report",
                    return_value={"articles": []},
                ):
                    Worker.execute(worker, {"id": "B", "method": "method"})
                commands = [c.args[0] for c in worker.child.call_args_list]
                self.assertIn("target-clinical-focus-v1", commands[0])
                self.assertEqual(len(commands), 2 if profile == PROFILE else 1)
                worker.queue.complete.assert_called_once()
                self.assertEqual(
                    "prognostic_observations"
                    in worker.queue.complete.call_args.args[1],
                    profile == PROFILE,
                )
