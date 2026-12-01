"""Recovery at the queue, frozen bundle, and commit-before-receipt boundaries."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.curation.knowledge_export import digest
from apps.curation.knowledge_processing import Queue, atomic_json, identity, read
from scripts.knowledge_delivery import (
    CANDIDATES,
    REGISTRY,
    WEB_STOPPED,
    DeliveryUnavailable,
    checkpoint,
    complete_candidate_delivery,
    failed_write_stage,
)
from scripts.knowledge_worker import Worker
from scripts.prepare_knowledge_intake import sha
from scripts.run_literature_batch import VERSION


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        q = Queue(self.root)
        self.addCleanup(q.close)
        files = {"fixture": "method-sha"}
        self.method = {"version": "v1", "parser": "test", "files": files, "id": identity(files)}
        row = {"pmid": "101", "version_id": "1", "sha256": "a" * 64, "material_id": "m1",
               "title": "Cancer study", "created_at": "1", "has_knowledge": False, "priority": 1}
        q.discover([row], self.method["id"], now=1)
        self.batch = q.next_batch(self.method["id"], 1, None, None, now=2)
        self.folder = self.root / "batches" / self.batch["id"]
        source = {"source_run": self.folder.name, "records": []}
        final = self.folder / "final"
        atomic_json(self.folder / "delivery/bundle.json", source)
        source_hash = sha(self.folder / "delivery/bundle.json")
        bundle = {**source, "provenance": {"original_extraction_bundle_sha256": source_hash}}
        self.result = {"source_run": self.folder.name, "dry_run": False, "import_sha256": digest(bundle),
                       "candidate_count": 0, "entity_registry": {}}
        self.original = {
            "service-method.json": self.method, "extraction-result.json": {},
            "delivery/summary.json": {"article_outcomes": [], "state": "no_eligible_positive"},
            "sources/snapshot.json": {}, "source-selection.json": {}, "batch-manifest.json": {},
            "classification/selection.json": {"records": [{"pmid": "101"}]}, "final/knowledge.json": bundle,
            "final/source-manifest.json": {"version": VERSION, "bundle_sha256": source_hash},
            "final/entity-normalization.json": {"counts": {}}, "final/tumor-api-gaps.json": {},
            "final/tumor-api-export.json": {"source_run": self.folder.name, "source_bundle_sha256": digest(bundle),
                 "counts": {}, "entity_operations": [], "offline_ready_count": 0, "ready_after_entity_sync_count": 0}}
        for name, payload in self.original.items():
            atomic_json(self.folder / name, payload)
        self.receipt = final / "import-receipt.json"
        self.q = q

    def test_classification_excludes_stale_trace_and_other_failures(self):
        log = self.folder / "pipeline.log"
        trace = 'Traceback (most recent call last):\n  File "/project/scripts/run_literature_batch.py", line 1, in deliver_batch\n'
        for stage, line in ((REGISTRY, '  File "/project/scripts/normalize_knowledge_entities.py", line 2, in import_patch\n'),
                            (CANDIDATES, "")):
            log.write_text(trace + line + f"RuntimeError: {WEB_STOPPED}\n")
            self.assertEqual(failed_write_stage(log, 0), stage)
            offset = log.stat().st_size
            with log.open("a") as out:
                out.write("RuntimeError: validation conflict\n")
            self.assertIsNone(failed_write_stage(log, offset))
        log.write_text(f"RuntimeError: {WEB_STOPPED}\n")
        self.assertIsNone(failed_write_stage(log, 0))

    def test_wait_then_finish_exact_candidates_without_gpu_or_new_article(self):
        with patch("scripts.knowledge_worker.pipeline_method", return_value=self.method):
            w = Worker(self.root)
            self.addCleanup(w.queue.close)
            with patch.object(w, "prepare", return_value=(self.folder / "sources/snapshot.json",
                                                          self.folder / "source-selection.json")), \
                    patch.object(w, "child", side_effect=DeliveryUnavailable(CANDIDATES)):
                w.execute(self.batch)
            def batch_state():
                return tuple(self.q.db.execute("SELECT state,attempts FROM batches").fetchone())
            self.assertEqual(batch_state(), ("waiting_delivery", 0))
            with patch.object(w, "discover_source"), patch.object(w, "deliver_notifications"), \
                    patch("scripts.knowledge_worker.resources_ready", side_effect=AssertionError("model stage")), \
                    patch("scripts.knowledge_worker.storage_ready", return_value=("ready", "")), \
                    patch("scripts.knowledge_worker.web_running", side_effect=[False, True]), \
                    patch("scripts.knowledge_delivery.import_frozen_candidates", return_value=self.result) as submit:
                w.tick()
                self.assertEqual(batch_state(), ("waiting_delivery", 0))
                submit.assert_not_called()
                w.tick()
            self.assertEqual(batch_state(), ("completed", 1))
            self.assertEqual(self.q.db.execute("SELECT sum(articles) FROM usage").fetchone()[0], 1)
            self.assertEqual(submit.call_count, 1)
            self.assertEqual(read(self.receipt)["result"], self.result)
            self.assertEqual(self.q.get("consecutive_failures"), 0)

    def test_ambiguous_commit_handoff_and_repeated_receipt(self):
        self.q.start(self.batch["id"])
        with patch("scripts.knowledge_worker.pipeline_method", return_value=self.method):
            w = Worker(self.root)
        self.addCleanup(w.queue.close)
        self.assertTrue(w.recover())
        saved = self.q.delivery_checkpoint(self.batch["id"])
        self.assertEqual(saved, checkpoint(self.folder, CANDIDATES))
        with patch("scripts.knowledge_delivery.import_frozen_candidates", return_value={**self.result, "reused": True}) as submit:
            complete_candidate_delivery(self.folder, saved)
            complete_candidate_delivery(self.folder, saved)
        self.assertEqual(submit.call_count, 1)
        self.assertTrue(read(self.receipt)["result"]["reused"])

    def test_changed_payload_or_invalid_receipt_never_completes(self):
        saved = checkpoint(self.folder, CANDIDATES)
        with patch("scripts.knowledge_delivery.import_frozen_candidates", return_value={**self.result, "dry_run": True}):
            with self.assertRaisesRegex(ValueError, "receipt"):
                complete_candidate_delivery(self.folder, saved)
            self.assertFalse(self.receipt.exists())
        with (self.folder / "final/knowledge.json").open("a") as stream:
            stream.write("\n")
        with patch("scripts.knowledge_delivery.import_frozen_candidates") as submit, \
                self.assertRaisesRegex(ValueError, "checkpoint changed"):
            complete_candidate_delivery(self.folder, saved)
        submit.assert_not_called()

    def test_registry_handoff_reuses_frozen_sources_and_original_runner(self):
        self.q.start(self.batch["id"])
        self.q.wait_for_delivery(self.batch["id"], checkpoint(self.folder, REGISTRY), "web offline")
        with patch("scripts.knowledge_worker.pipeline_method", return_value=self.method):
            w = Worker(self.root)
            self.addCleanup(w.queue.close)
            report = {"articles": [{"pmid": "101", "queue_state": "partial"}]}
            with patch.object(w, "prepare", side_effect=AssertionError("source refreeze")), \
                    patch.object(w, "child") as command, patch("scripts.knowledge_worker.batch_report", return_value=report):
                w.execute(dict(self.q.db.execute("SELECT * FROM batches").fetchone()))
            args = command.call_args.args[0]
            self.assertIn("scripts/run_literature_batch.py", args)
            self.assertIn(str(self.folder / "sources/snapshot.json"), args)
            self.assertEqual(self.q.db.execute("SELECT state FROM papers").fetchone()[0], "partial")
