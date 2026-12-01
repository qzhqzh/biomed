import json
import sqlite3
import tempfile
from pathlib import Path

from django.test import SimpleTestCase

from apps.curation.knowledge_unprocessed_views import _partial_reason


class UnprocessedPaperTests(SimpleTestCase):
    path = "/api/v1/curation/knowledge/facts/unprocessed/"

    def test_partial_reason_uses_recorded_article_outcomes(self):
        extraction = {"screening": {"unresolved_passage_ids": ["p"], "positive_packets": 7},
                      "failed_extractions": 2}
        reason = _partial_reason({"extraction": extraction})
        self.assertIn("1 段筛选未决", reason)
        self.assertIn("2 条抽取失败", reason)
        self.assertNotIn("未执行抽取", reason)
        extraction["selected_packets"] = 5
        self.assertIn("2 个入选片段未执行抽取", _partial_reason({"extraction": extraction}))

    def test_ledger_missing_does_not_create_a_database(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            self.settings(KNOWLEDGE_PROCESSING_ROOT=directory),
        ):
            self.assertEqual(self.client.get(self.path).status_code, 503)
            self.assertFalse((Path(directory) / "queue.sqlite3").exists())
            self.assertEqual(
                self.client.get(self.path, {"page": "-1"}).status_code, 400
            )

    def test_failed_and_partial_attempts_preserve_article_and_reason(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            self.settings(KNOWLEDGE_PROCESSING_ROOT=directory),
        ):
            db = sqlite3.connect(Path(directory) / "queue.sqlite3")
            db.execute(
                "CREATE TABLE papers (id,pmid,material_id,batch_id,state,source,outcome,updated)"
            )
            for i, state in enumerate(
                ("failed", "partial", "excluded", "completed"), 1
            ):
                db.execute(
                    "INSERT INTO papers VALUES (?,?,?,?,?,?,?,?)",
                    (
                        str(i),
                        str(i),
                        "a" * 32,
                        "original-batch",
                        state,
                        json.dumps({"title": "Source", "passages": 89}),
                        json.dumps(
                            {"fulltext_fallback": {"fallback_status": "input_too_long"}}
                        )
                        if state == "failed"
                        else "{}",
                        i,
                    ),
                )
            db.commit()
            db.close()
            result = self.client.get(self.path).json()
            self.assertEqual((result["count"], result["next_page"]), (2, None))
            partial, failed = result["results"]
            self.assertIn("部分", partial["reason"])
            self.assertIn("输入长度", failed["reason"])
            self.assertEqual(failed["passage_count"], 89)
            self.assertIn("/evidence/sources/papers/?material=", failed["source_url"])
            self.assertEqual(
                self.client.get(self.path, {"page": 2}).json()["results"], []
            )
