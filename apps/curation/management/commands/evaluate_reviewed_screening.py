"""Replay frozen 9B passage decisions against explicitly typed human sentence labels."""

import json
from collections import Counter
from pathlib import Path
from uuid import UUID

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Prefetch

from apps.curation.decision import digest
from apps.curation.models import MaterialVersion, PassageAnnotation
from apps.curation.passage_annotations import RELATIONS, project
from scripts.benchmark_passage_screening import (
    VERSION,
    completed_results,
    load_inputs,
    read_json,
)


def _frozen(output):
    manifest = read_json(output / "manifest.json")
    config = manifest["config"]
    if (
        config.get("version") != VERSION
        or config.get("model_id") != "Qwen/Qwen3.5-9B"
        or config.get("backend") != "qwen35"
        or not config.get("revision")
        or not config["definition"].get("prompt")
        or digest(config) != manifest["config_sha256"]
        or digest(config["definition"]) != manifest["definition_sha256"]
        or type(manifest["records"]) is not int
    ):
        raise ValueError("筛选运行的模型、提示词或配置指纹不符。")
    dataset = load_inputs(output / "inputs.json", manifest["records"])
    if digest(dataset) != manifest["input_sha256"]:
        raise ValueError("冻结筛选输入的指纹不符。")
    completed = completed_results(output, dataset["records"], manifest["config_sha256"])
    return manifest, dataset, completed


def _model_decision(row, completed):
    if row is None:
        return "missing_input"
    result = completed.get(row["id"])
    if result is None:
        return "missing_checkpoint"
    if result["status"] != "classified":
        return "unresolved"
    return "selected" if result["relevant"] else "not_selected"


def evaluate(version, relation, output):
    manifest, dataset, completed = _frozen(output)
    pmid = str(
        version.material.identifiers.get("pubmed")
        or version.material.identifiers.get("pmid")
    )
    docs = [d for d in dataset["documents"] if UUID(d["version_id"]) == version.pk]
    if (
        len(docs) != 1
        or str(docs[0]["pmid"]) != pmid
        or docs[0]["source_sha256"] != version.sha256
    ):
        raise ValueError("目标文献版本、PMID 或来源指纹与冻结样本不一致。")
    records = [
        row for row in dataset["records"] if UUID(row["version_id"]) == version.pk
    ]
    by_passage = {UUID(row["id"]): row for row in records}
    if (
        not records
        or len(by_passage) != len(records)
        or len(records) != docs[0]["passage_count"]
    ):
        raise ValueError("冻结文献的段落数、段落身份或版本不符。")

    totals = Counter()
    observations = []
    model_gaps = []
    history_fingerprints = []
    passages = version.passages.prefetch_related(
        Prefetch(
            "human_annotations",
            queryset=PassageAnnotation.objects.select_related("actor").order_by(
                "sequence"
            ),
            to_attr="annotation_events",
        )
    ).order_by("ordinal", "id")
    for passage in passages.iterator(chunk_size=100):
        row = by_passage.pop(passage.pk, None)
        if row and (
            str(row["pmid"]) != pmid
            or row["source_sha256"] != version.sha256
            or (row["parser_version"], row["ordinal"], row["locator"], row["text"])
            != (passage.parser_version, passage.ordinal, passage.locator, passage.text)
        ):
            raise ValueError(f"冻结筛选段落与本库原文或出处不一致：{passage.pk}")
        annotations = project(passage, passage.annotation_events)["annotations"]
        positives = [
            a["id"] for a in annotations if a["fields"].get("relation") == relation
        ]
        empty = [
            a["id"]
            for a in annotations
            if a["kind"] == "coverage"
            and a["evidence_type"] == relation
            and not a["reference_ids"]
        ]
        decision = _model_decision(row, completed)
        if row and decision in {"missing_checkpoint", "unresolved"}:
            model_gaps.append(
                {
                    "passage_id": str(passage.pk),
                    "locator": passage.locator,
                    "decision": decision,
                    "status": (completed.get(row["id"]) or {}).get("status"),
                }
            )
        if passage.annotation_events:
            history_fingerprints.append(
                (str(passage.pk), str(passage.annotation_events[-1].pk))
            )
        if positives:
            totals["positive"] += 1
            totals[decision] += 1
            label = "reviewed_positive"
        elif empty:
            totals["type_empty"] += 1
            label = "reviewed_empty_for_type"
        else:
            if row:
                totals["unknown_among_inputs"] += 1
            continue
        observations.append(
            {
                "passage_id": str(passage.pk),
                "locator": passage.locator,
                "human_scope": label,
                "reference_ids": positives or empty,
                "screening": decision,
            }
        )
    if by_passage:
        raise ValueError("冻结输入包含本库版本不存在的段落。")
    denominator = totals["positive"]
    return {
        "schema_version": "reviewed-passage-screening-v1",
        "pmid": pmid,
        "version_id": str(version.pk),
        "source_sha256": version.sha256,
        "evidence_type": relation,
        "model_id": manifest["config"]["model_id"],
        "model_revision": manifest["config"]["revision"],
        "config_sha256": manifest["config_sha256"],
        "inputs_sha256": manifest["input_sha256"],
        "human_revision_sha256": digest(history_fingerprints),
        "model_input_passages": len(records),
        "human_positive_passages": denominator,
        "selected_human_positive": totals["selected"],
        "not_selected_human_positive": totals["not_selected"],
        "unresolved_human_positive": totals["unresolved"],
        "missing_input_human_positive": totals["missing_input"],
        "missing_checkpoint_human_positive": totals["missing_checkpoint"],
        "selected_per_human_positive": totals["selected"] / denominator
        if denominator
        else None,
        "reviewed_empty_for_type": totals["type_empty"],
        "unknown_among_inputs": totals["unknown_among_inputs"],
        "observations": observations,
        "model_gaps": model_gaps,
        "metric": "记录 9B 通用筛选是否选中人工确认含此类型证据的段落，包括未筛到和未决。按类型核全且无发现只记范围内为空。未核段落不作负例，选中亦不证明已识别具体关系或抽全证据。",
    }


class Command(BaseCommand):
    help = "按文献版本重放已冻结的 9B 段落筛选，核对明确标注该证据类型的人工参照。"

    def create_parser(self, prog_name, subcommand, **kwargs):
        # In this subcommand --version identifies the paper's immutable material version.
        return super().create_parser(
            prog_name, subcommand, conflict_handler="resolve", **kwargs
        )

    def add_arguments(self, parser):
        parser.add_argument("--version", required=True, type=UUID)
        parser.add_argument("--evidence-type", required=True, choices=sorted(RELATIONS))
        parser.add_argument("--model-output", required=True, type=Path)

    def handle(self, *args, **options):
        try:
            version = MaterialVersion.objects.select_related("material").get(
                pk=options["version"], integrity_status="valid"
            )
            report = evaluate(
                version, options["evidence_type"], Path(options["model_output"])
            )
        except (
            MaterialVersion.DoesNotExist,
            ValueError,
            KeyError,
            TypeError,
            OSError,
            AttributeError,
        ) as exc:
            raise CommandError(f"无法比较筛选运行与人工参照：{exc}") from exc
        self.stdout.write(json.dumps(report, ensure_ascii=False, indent=2))
