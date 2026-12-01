import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from scripts import follow_prognostic_panel as scheduler
from scripts import run_prognostic_panel as panel


class PanelTests(unittest.TestCase):
    def test_first_shard_has_each_stratum_and_no_passage_repeats(self):
        papers = [
            {"pmid": str(i), "stratum": x}
            for i, x in enumerate(("partial", "zero", "positive", "zero"))
        ]
        passages = {
            p["pmid"]: [
                {"id": p["pmid"] + str(i), "locator": loc}
                for i, loc in enumerate(("abstract/1", "Results/p:2", "body/p:3"))
            ]
            for p in papers
        }
        shards = panel.shard_order(papers, passages, "study", size=3)
        self.assertEqual(
            {papers[int(r[0])]["stratum"] for r in shards[0]},
            {"partial", "zero", "positive"},
        )
        self.assertTrue(all(r.endswith("1") for r in shards[0]))
        all_rows = [r for s in shards for r in s]
        self.assertEqual(len(set(all_rows)), len(all_rows))
        self.assertEqual(len(all_rows), 12)

    def test_unrun_partial_and_tampered_checkpoints(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp)
            rows = [panel.runner_row(x, "Test fixture") for x in ("one", "two")]
            data = {"records": rows}
            sha = panel.digest(data)
            meta = {
                "study_id": "test",
                "papers": 1,
                "strata": {"partial": 1},
                "paragraphs": 2,
                "historical_candidates": 1,
                "papers_with_historical_candidates": 1,
                "shard_input_sha256": [sha],
                "definition_sha256": panel.digest(panel.DEFINITION),
                "code_sha256": dict.fromkeys(panel.CODE_FILES, "test"),
            }
            sentence = "Feature F was associated with shorter survival."
            sources = {
                "articles": {
                    "1": {"pmid": "1", "version_id": "v", "source_sha256": "s"}
                },
                "passages": {
                    "1": [
                        {
                            "id": x,
                            "pmid": "1",
                            "text": sentence,
                            "parser_version": "1",
                            "locator": "body/" + x,
                        }
                        for x in ("one", "two")
                    ]
                },
                "historical_candidates": [{"anchors": ["one"]}],
            }
            part = out / "part-000"
            panel.freeze(part / "inputs.json", data)
            with patch.object(panel, "load_panel", return_value=(meta, sources)):
                before = panel.report(out)
                self.assertIsNone(before["model_measurements"])
                self.assertEqual(before["pending_paragraphs"], 2)
                config = {
                    "definition": panel.DEFINITION,
                    "model_id": panel.MODEL,
                    "revision": panel.REVISION,
                    "gpu_uuid": panel.GPU_UUID,
                    "max_input_tokens": 6144,
                    "max_new_tokens": 2048,
                    "code_sha256": meta["code_sha256"],
                }
                model = part / "model"
                panel.freeze(model / "inputs.json", data)
                panel.freeze(
                    model / "manifest.json",
                    {
                        "config": config,
                        "definition_sha256": meta["definition_sha256"],
                        "input_sha256": sha,
                        "config_sha256": panel.digest(config),
                    },
                )
                item = {
                    "quote": sentence,
                    "subject": "Feature F",
                    "endpoint": "survival",
                    "value": "shorter",
                    "relation": "prognostic",
                    "direction": "lower",
                    "significance": "not_reported",
                    "population": None,
                    "comparator": None,
                    "conditions": [],
                }
                payload = {"facts": [item, {**item, "quote": "invented"}]}
                checkpoint = {
                    "id": "one",
                    "raw_output": json.dumps(payload),
                    "payload": payload,
                    "config_sha256": panel.digest(config),
                    "status": "classified",
                    "input_tokens": 10,
                    "output_tokens": 20,
                    "seconds": 12.25,
                    "input_sha256": rows[0]["input_sha256"],
                }
                panel.freeze(model / "result-one.json", checkpoint)
                after = panel.report(out)
                self.assertEqual(after["pending_paragraphs"], 1)
                self.assertFalse(after["completed_shards"])
                self.assertIsNone(after["human_confirmed_increment"])
                metrics = after["model_measurements"]
                self.assertEqual(metrics["source_verified_candidate_observations"], 1)
                self.assertEqual(
                    metrics["with_historical_evidence_in_same_paragraph"], 1
                )
                self.assertEqual(metrics["unresolved_items"], 1)
                self.assertEqual(metrics["inference_seconds"], 12.25)
                panel.atomic_json(
                    model / "result-one.json", {**checkpoint, "input_sha256": "drift"}
                )
                with self.assertRaisesRegex(ValueError, "Checkpoint"):
                    panel.report(out)

    def test_scheduled_opportunity_waits_without_spending_gpu_then_only_finishes_original_prefix(
        self,
    ):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            panel.freeze(root / "panel.json", {"shard_sizes": [3, 32, 32]})
            panel.freeze(root / "comparison.json", {"completed_shards": [0]})
            deadline = datetime(2050, 1, 1, tzinfo=timezone.utc)
            with (
                patch.object(panel, "start_gate", side_effect=["busy", ""]),
                patch.object(scheduler.time, "sleep") as sleep,
                patch.object(panel, "run", return_value={"state": "partial"}) as run,
                patch.object(
                    panel,
                    "report",
                    side_effect=[
                        {"completed_shards": [0]},
                        {"completed_shards": [0, 1]},
                    ],
                ) as report,
            ):
                result = scheduler.follow(root, 2, 2400, deadline)
            self.assertEqual(result["state"], "completed")
            self.assertEqual(result["processed_prefix_paragraphs"], 35)
            self.assertEqual(sleep.call_args.args, (120,))
            self.assertLess(result["used_seconds"], 1)
            self.assertEqual(report.call_count, 2)
            self.assertEqual(run.call_args.args[2], 1)
            panel.atomic_json(root / "comparison.json", {"completed_shards": [0, 1]})
            with (
                patch.object(panel, "start_gate") as gate,
                patch.object(panel, "run") as run,
                patch.object(
                    panel, "report", return_value={"completed_shards": [0, 1]}
                ),
            ):
                self.assertEqual(
                    scheduler.follow(root, 2, 2400, deadline)["state"], "completed"
                )
            run.assert_not_called()
            gate.assert_not_called()

    def test_scheduler_stops_at_deadline_without_model(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(panel, "run") as run:
            past = datetime(2000, 1, 1, tzinfo=timezone.utc)
            self.assertEqual(
                scheduler.follow(Path(tmp), 2, 2400, past)["state"], "deadline_reached"
            )
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
