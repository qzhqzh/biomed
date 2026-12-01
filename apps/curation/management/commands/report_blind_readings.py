"""Compare independent readers' locations with frozen screening and candidate anchors."""

import json
from collections import Counter
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.curation.blind_reading import read_pack
from apps.curation.management.commands.evaluate_reviewed_screening import (
    _frozen,
    _model_decision,
)
from apps.curation.models import BlindReading
from scripts.knowledge_observation_report import verified_batch


def trace(finding, inputs, predictions, records):
    row = inputs.get(finding.get("passage_id"))
    if finding["source_check"] != "verified":
        return {"stage": "source_position_pending"}
    if finding["kind"] == "table":
        return {"stage": "table_outside_frozen_paragraph_inputs"}
    linked = []
    for r in records:
        for a in r["anchors"]:
            if (
                a["purpose"] == "evidence"
                and a["locator"] == finding["locator"]
                and str(UUID(a["passage_id"])) == str(UUID(finding["passage_id"]))
                and a["start"] < finding["end"]
                and finding["start"] < a["end"]
            ):
                linked.append(r["group_id"])
                break
    decision = _model_decision(row, predictions)
    if linked:
        stage = "candidate_at_source_requires_semantic_comparison"
    elif decision == "selected":
        stage = "selected_without_overlapping_evidence"
    elif decision == "not_selected":
        stage = "source_not_selected"
    else:
        stage = "screening_unknown"
    return {"stage": stage, "screening": decision, "overlapping_candidate_ids": linked}


def independent_outcome(outcome):
    return (
        not outcome["seen_model"]
        and not outcome.get("practice")
        and outcome.get("reading_method", "full_text") == "full_text"
    )


def summarize(root):
    pack = read_pack()
    if not pack:
        raise ValueError("尚未配置盲评。")
    _, catalog, key = pack
    latest = {}
    qs = (
        BlindReading.objects.filter(study=catalog["study_id"])
        .select_related("actor")
        .order_by("actor_id", "pmid", "-revision")
    )
    for row in qs:
        latest.setdefault((row.actor_id, row.pmid), row)
    readings = []
    counts = Counter()
    cache = {}
    for row in latest.values():
        paper = key[row.pmid]
        outcome = row.outcome
        if (outcome["source_sha256"], outcome["version_id"]) != (
            paper["sha256"],
            paper["version_id"],
        ):
            raise ValueError("核读与冻结论文不一致。")
        entry = {
            "actor": row.actor.get_username(),
            "pmid": row.pmid,
            "revision": row.revision,
            "seen_model": outcome["seen_model"],
            **(
                {"reading_method": outcome["reading_method"]}
                if "reading_method" in outcome
                else {}
            ),
            "practice": bool(outcome.get("practice")),
            "seconds": outcome["seconds"],
            "explicit_zero": outcome["explicit_zero"],
            "findings": [],
        }
        readings.append(entry)
        if not independent_outcome(outcome):
            continue
        if outcome["findings"] and paper["batch"] not in cache:
            folder = root / "batches" / paper["batch"]
            records, _, _, _ = verified_batch(root, {"id": paper["batch"]})
            _, dataset, predictions = _frozen(folder / "screening/qwen35-9b")
            cache[paper["batch"]] = (records, dataset, predictions)
        for f in outcome["findings"]:
            records, dataset, predictions = cache[paper["batch"]]
            docs = [d for d in dataset["documents"] if str(d["pmid"]) == row.pmid]
            if docs and (
                len(docs) != 1
                or str(UUID(docs[0]["version_id"])) != paper["version_id"]
                or docs[0]["source_sha256"] != paper["sha256"]
            ):
                raise ValueError("模型输入与冻结论文不一致。")
            inputs = {
                str(UUID(r["id"])).replace("-", ""): r
                for r in dataset["records"]
                if str(r["pmid"]) == row.pmid
            }
            per_paper = [r for r in records if str(r["article"]["pmid"]) == row.pmid]
            if any(
                r["source_sha256"] != paper["sha256"]
                or str(UUID(r["version_id"])) != paper["version_id"]
                for r in per_paper
            ):
                raise ValueError("模型输出与冻结论文不一致。")
            observation = trace(f, inputs, predictions, per_paper)
            counts[observation["stage"]] += 1
            entry["findings"].append({**f, **observation})
    independent = [v for v in latest.values() if independent_outcome(v.outcome)]
    return {
        "study_id": catalog["study_id"],
        "assigned_papers": len(key),
        "submitted_reader_papers": len(latest),
        "independent_reader_papers": len(independent),
        "independent_unique_papers": len({v.pmid for v in independent}),
        "reader_finding_counts_by_stage": dict(counts),
        "readings": readings,
        "semantic_recall": None,
        "time_saved": None,
    }


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--root", type=Path)

    def handle(self, *args, **opts):
        try:
            result = summarize(
                opts["root"]
                or Path(
                    getattr(
                        settings,
                        "KNOWLEDGE_PROCESSING_ROOT",
                        "/app/knowledge-processing",
                    )
                )
            )
        except (KeyError, ValueError, OSError) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False, indent=2))
