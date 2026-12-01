"""Organizer-only paired replay of the frozen English paragraphs with the local 9B model."""

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import zip_longest
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.curation.decision import digest
from apps.curation.prognostic_facts import DEFINITION, PROFILE, observation
from scripts.benchmark_knowledge_candidates import (
    CODE_FILES,
    GPU_UUID,
    completed_results,
)
from scripts.classify_literature import atomic_json
from scripts.extract_prognostic_observations import prepare
from scripts.knowledge_observation_report import batch_path, verified_batch
from scripts.light_entity_pilot import runner_row
from scripts.prepare_knowledge_intake import read, sha
from scripts.run_classification_batch_study import (
    SERVICES,
    halt_child,
    pressure,
    service_busy,
    start_gate,
)
from scripts.run_minimal_pipeline import MODEL_PYTHON

OPS = Path("/appdata/02_resource/apps/biomed/operations/knowledge-processing")
CANONICAL = Path("/data/06_project/biomed")
SHARED_LOCK = Path(
    "/appdata/02_resource/apps/biomed/research/artifacts/gpu-benchmark.lock"
)
METHOD = "prognostic-panel-v1"
MODEL = "Qwen/Qwen3.5-9B"
REVISION = "c202236235762e1c871ad0ccb60c8ee5ba337b9a"
METHOD_FILES = (
    *CODE_FILES,
    "scripts/extract_prognostic_observations.py",
    "apps/curation/prognostic_facts.py",
)


def freeze(path, data):
    # The command owns panel.lock. A stopped prepare can restart at the next file.
    if path.exists():
        if read(path) != data:
            raise ValueError(f"Frozen file changed: {path.name}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path, data)


def shard_order(papers, passages, study_id, size=32):
    """One passage from each stratum first, then round robin across all papers."""
    strata = defaultdict(list)
    for paper in papers:
        strata[paper["stratum"]].append(paper["pmid"])
    first = []
    for group, pmids in sorted(strata.items()):
        pmid = min(pmids, key=lambda p: digest([study_id, group, p]))
        ranks = {}
        for row in passages[pmid]:
            loc = str(row["locator"]).lower()
            # Mechanical location priority, independent of any extraction finding.
            rank = 0 if "result" in loc else 1 if "abstract" in loc else 2
            ranks[row["id"]] = (rank, digest([study_id, row["id"]]))
        first.append(min(ranks, key=ranks.get))
    selected = set(first)
    remaining = [
        [r["id"] for r in passages[p["pmid"]] if r["id"] not in selected]
        for p in papers
    ]
    order = [
        rid for group in zip_longest(*remaining) for rid in group if rid is not None
    ]
    return [first, *(order[i : i + size] for i in range(0, len(order), size))]


def prepare_panel(study, output, operations=OPS):
    study, output = study.resolve(), output.resolve()
    if output.is_relative_to(study) or study.is_relative_to(output):
        raise ValueError(
            "Keep organizer outputs in a directory separate from the reader pack"
        )
    output.mkdir(parents=True, mode=0o700, exist_ok=True)
    if output.stat().st_mode & 0o077:
        raise ValueError("Organizer output directory must be private (0700)")
    key = read(study / "organizer.json")
    papers = key["papers"]
    study_id = digest({k: key[k] for k in ("version", "seed", "papers")})
    if study_id != key["study_id"] or len({p["pmid"] for p in papers}) != len(papers):
        raise ValueError("Invalid frozen panel identity")
    groups = defaultdict(list)
    for paper in papers:
        groups[paper["batch"]].append(paper)
    passages, articles, old, old_bundles = {}, {}, [], {}
    for batch_id, selected in groups.items():
        batch = batch_path(operations, batch_id)
        records, _, _, _ = verified_batch(operations, {"id": batch_id})
        old_bundles[batch_id] = sha(batch / "final/knowledge.json")
        with tempfile.TemporaryDirectory(dir=output) as temp:
            batch_articles, windows = prepare(batch, Path(temp))
        for paper in selected:
            pmid = paper["pmid"]
            article = batch_articles[pmid]
            proof = read(study / f"{pmid}.json")
            if (
                digest(proof) != paper["proof_sha256"]
                or str(UUID(article["version_id"])) != paper["version_id"]
                or article["source_sha256"] != paper["sha256"]
                or not paper["rights"]
            ):
                raise ValueError("Historical article differs from frozen reader source")
            rows = [
                w["CENTER"] for w in windows.values() if w["CENTER"]["pmid"] == pmid
            ]
            projections = [
                {
                    "kind": "passage",
                    "locator": r["locator"],
                    "text": r["text"],
                    "passage_id": r["id"],
                }
                for r in rows
            ]
            sources = [p for p in proof["locations"] if p["kind"] == "passage"]
            if not rows or sorted(projections, key=lambda r: r["passage_id"]) != sorted(
                sources, key=lambda r: r["passage_id"]
            ):
                raise ValueError(
                    "Reader and extraction paragraph identities or text differ"
                )
            articles[pmid] = article
            passages[pmid] = [
                {k: row[k] for k in ("id", "pmid", "text", "locator", "parser_version")}
                for row in rows
            ]
            for record in records:
                if str(record["article"]["pmid"]) != pmid:
                    continue
                if (
                    str(UUID(record["version_id"])) != paper["version_id"]
                    or record["source_sha256"] != paper["sha256"]
                ):
                    raise ValueError(
                        "Historical candidate uses another article version"
                    )
                old.append(
                    {
                        "pmid": pmid,
                        "id": record["group_id"],
                        "relation": record["fact"].get("relation"),
                        "anchors": [
                            a["passage_id"]
                            for a in record["anchors"]
                            if a["purpose"] == "evidence"
                        ],
                    }
                )
    shards = shard_order(papers, passages, study_id)
    sources = {"articles": articles, "passages": passages, "historical_candidates": old}
    freeze(output / "sources.json", sources)
    index = window_index(sources)
    if len(index) != sum(map(len, shards)) or len(
        {x for ids in shards for x in ids}
    ) != len(index):
        raise ValueError("Shard coverage differs from source paragraphs")
    input_hashes = []
    freeze(output / "definition.json", DEFINITION)
    for n, ids in enumerate(shards):
        inputs = {
            "records": [
                runner_row(
                    rid,
                    "\n\n".join(
                        f"{label}\n{r['text']}" for label, r in index[rid].items()
                    ),
                )
                for rid in ids
            ]
        }
        freeze(output / f"part-{n:03}/inputs.json", inputs)
        input_hashes.append(digest(inputs))
    meta = {
        "method": METHOD,
        "profile": PROFILE,
        "study_id": study_id,
        "papers": len(papers),
        "strata": dict(Counter(p["stratum"] for p in papers)),
        "paragraphs": len(index),
        "historical_candidates": len(old),
        "papers_with_historical_candidates": len({r["pmid"] for r in old}),
        "historical_bundle_file_sha256": old_bundles,
        "source_file_sha256": sha(output / "sources.json"),
        "definition_sha256": digest(DEFINITION),
        "shard_input_sha256": input_hashes,
        "shard_sizes": list(map(len, shards)),
        "code_sha256": {name: sha(ROOT / name) for name in METHOD_FILES},
    }
    freeze(output / "panel.json", meta)
    freeze(
        output / "pilot-code.json",
        {"runner_sha256": sha(__file__), "panel_sha256": sha(output / "panel.json")},
    )
    return meta


def window_index(sources):
    index = {}
    for paragraphs in sources["passages"].values():
        for i, row in enumerate(paragraphs):
            window = {"CENTER": row}
            if i:
                window["PREVIOUS"] = paragraphs[i - 1]
            if i + 1 < len(paragraphs):
                window["NEXT"] = paragraphs[i + 1]
            if row["id"] in index:
                raise ValueError("Duplicate passage across panel")
            index[row["id"]] = window
    return index


def load_panel(output):
    if read(output / "pilot-code.json") != {
        "runner_sha256": sha(__file__),
        "panel_sha256": sha(output / "panel.json"),
    }:
        raise ValueError("Frozen pilot code or manifest changed")
    meta = read(output / "panel.json")
    if (
        meta["source_file_sha256"] != sha(output / "sources.json")
        or meta["definition_sha256"] != digest(read(output / "definition.json"))
        or meta["definition_sha256"] != digest(DEFINITION)
        or meta["code_sha256"] != {name: sha(ROOT / name) for name in METHOD_FILES}
    ):
        raise ValueError("Frozen panel source, assembly or prompt changed")
    return meta, read(output / "sources.json")


def report(output):
    meta, sources = load_panel(output)
    windows = window_index(sources)
    occupied = {
        rid for old in sources["historical_candidates"] for rid in old["anchors"]
    }
    facts, unresolved, statuses, processed = {}, Counter(), Counter(), set()
    seconds = 0
    finished = []
    for n, input_hash in enumerate(meta["shard_input_sha256"]):
        part = output / f"part-{n:03}"
        data = read(part / "inputs.json")
        if digest(data) != input_hash:
            raise ValueError("Shard input changed")
        model = part / "model"
        if not (model / "manifest.json").exists():
            if list(model.glob("result-*.json")):
                raise ValueError("Unverifiable model checkpoints")
            continue
        m = read(model / "manifest.json")
        config = m["config"]
        if (
            m["input_sha256"] != input_hash
            or read(model / "inputs.json") != data
            or m["definition_sha256"] != meta["definition_sha256"]
            or config["definition"] != DEFINITION
            or m["config_sha256"] != digest(config)
            or config["model_id"] != MODEL
            or config["revision"] != REVISION
            or config["gpu_uuid"] != GPU_UUID
            or (config["max_input_tokens"], config["max_new_tokens"]) != (6144, 2048)
            or config["code_sha256"]
            != {name: meta["code_sha256"][name] for name in CODE_FILES}
        ):
            raise ValueError("Model checkpoints use another input, model or prompt")
        results = completed_results(model, data["records"], m["config_sha256"])
        if (
            len(results) == len(data["records"])
            and (model / "summary.json").exists()
            and read(model / "summary.json").get("state") == "completed"
        ):
            finished.append(n)
        for rid, result in results.items():
            processed.add(rid)
            statuses[result["status"]] += 1
            seconds += result["seconds"]
            payload = result.get("payload")
            if (
                result["status"] != "classified"
                or not isinstance(payload, dict)
                or set(payload) != {"facts"}
                or not isinstance(payload["facts"], list)
            ):
                unresolved[rid] += 1
                continue
            window = windows[rid]
            for item in payload["facts"]:
                try:
                    fact = observation(
                        item, window, sources["articles"][window["CENTER"]["pmid"]]
                    )
                except (TypeError, ValueError):
                    unresolved[rid] += 1
                    continue
                facts[fact["group_id"]] = fact
    if not occupied <= windows.keys():
        raise ValueError("Historical evidence belongs to another panel")
    metrics = None
    if processed:
        overlap = sum(f["anchors"][0]["passage_id"] in occupied for f in facts.values())
        metrics = {
            "source_verified_candidate_observations": len(facts),
            "with_historical_evidence_in_same_paragraph": overlap,
            "without_historical_evidence_in_same_paragraph": len(facts) - overlap,
            "unresolved_items": sum(unresolved.values()),
            "unresolved_paragraphs": len(unresolved),
            "candidate_relations": dict(
                Counter(v["fact"]["relation"] for v in facts.values())
            ),
            "paragraph_statuses": dict(statuses),
            "inference_seconds": round(seconds, 3),
        }
    atomic_json(
        output / "candidate-observations.json",
        {"study_id": meta["study_id"], "records": list(facts.values())},
    )
    summary = {
        k: meta[k]
        for k in (
            "study_id",
            "papers",
            "strata",
            "paragraphs",
            "historical_candidates",
            "papers_with_historical_candidates",
        )
    }
    summary.update(
        completed_shards=finished,
        processed_paragraphs=len(processed),
        pending_paragraphs=len(windows) - len(processed),
        historical_evidence_paragraphs=len(occupied),
        historical_candidates_without_evidence_anchor=sum(
            not row["anchors"] for row in sources["historical_candidates"]
        ),
        model_measurements=metrics,
        human_confirmed_increment=None,
        production_written=False,
    )
    atomic_json(output / "comparison.json", summary)
    return summary


def current_guard():
    if not 8 <= datetime.now(ZoneInfo("Asia/Shanghai")).hour < 22:
        return "本次研究时段已结束"
    if any(service_busy(unit) for unit in SERVICES):
        return "已有后台处理服务启动"
    metrics = pressure()
    if (
        metrics["available_gib"] < 6
        or metrics["memory_some_60"] >= 5
        or metrics["io_full_60"] >= 20
    ):
        return "共享主机内存或磁盘压力过高"
    return ""


def run(output, runner_root, max_parts, budget, wait_seconds):
    if min(max_parts, budget) <= 0 or wait_seconds < 0:
        raise ValueError("Provide positive run budgets")
    if (runner_root / "var/experiments/gpu-benchmark.lock").resolve(
        strict=True
    ) != SHARED_LOCK.resolve(strict=True):
        raise ValueError("Runner must share the existing benchmark GPU lock")
    if any(sha(ROOT / name) != sha(runner_root / name) for name in CODE_FILES):
        raise ValueError("Canonical inference runner differs from the frozen version")

    def status(state, reason="", **extra):
        payload = {
            "state": state,
            "reason": reason,
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "max_parts": max_parts,
            "budget_seconds": budget,
            "max_wait_seconds": wait_seconds,
            **extra,
        }
        atomic_json(output / "status.json", payload)
        return payload

    summary = report(output)
    meta = read(output / "panel.json")
    pending = [
        n
        for n in range(len(meta["shard_sizes"]))
        if n not in summary["completed_shards"]
    ]
    if not pending:
        return status("completed")
    wait_deadline = time.monotonic() + wait_seconds
    run_deadline = None
    for n in pending[:max_parts]:
        while reason := start_gate():
            state = status("waiting_resources", reason, part=n)
            if time.monotonic() >= wait_deadline or run_deadline is not None:
                return state
            time.sleep(min(60, max(0, wait_deadline - time.monotonic())))
        if run_deadline is None:
            run_deadline = time.monotonic() + budget
        if run_deadline <= time.monotonic():
            return status("budget_reached", part=n)
        part = output / f"part-{n:03}"
        status("running", part=n)
        command = [
            str(MODEL_PYTHON),
            "-B",
            str(runner_root / CODE_FILES[0]),
            "--inputs",
            str(part / "inputs.json"),
            "--definition",
            str(output / "definition.json"),
            "--output",
            str(part / "model"),
            "--resume",
            "--max-input-tokens",
            "6144",
            "--max-new-tokens",
            "2048",
        ]
        with (part / "runner.log").open("a") as log:
            child = subprocess.Popen(
                command,
                cwd=runner_root,
                env={**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                while child.poll() is None:
                    if time.monotonic() >= run_deadline or (reason := current_guard()):
                        halt_child(child)
                        report(output)
                        return status("paused", reason or "达到本次运行预算", part=n)
                    time.sleep(min(5, max(0, run_deadline - time.monotonic())))
            finally:
                halt_child(child)
        summary = report(output)
        if child.returncode or n not in summary["completed_shards"]:
            return status(
                "failed",
                "正式推理进程未完成，诊断和断点见分片目录",
                part=n,
                exit_code=child.returncode,
            )
    return status(
        "completed" if not summary["pending_paragraphs"] else "partial",
        processed_paragraphs=summary["processed_paragraphs"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "report", "run"))
    parser.add_argument("--study", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--operations", type=Path, default=OPS)
    parser.add_argument("--runner-root", type=Path, default=CANONICAL)
    parser.add_argument("--max-parts", type=int, default=1)
    parser.add_argument("--budget-seconds", type=int, default=1800)
    parser.add_argument("--wait-seconds", type=int, default=0)
    args = parser.parse_args()
    os.umask(0o077)
    output = args.output.resolve()
    if args.action == "prepare" and args.study is None:
        parser.error("prepare requires --study")
    if args.action == "prepare" and (
        output.is_relative_to(args.study.resolve())
        or args.study.resolve().is_relative_to(output)
    ):
        parser.error("Use a private directory separate from the reader pack")
    output.mkdir(parents=True, exist_ok=True, mode=0o700)
    if output.stat().st_mode & 0o077:
        parser.error("Output must be a private directory (0700)")
    with (output / "panel.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "prepare":
            prepare_panel(args.study, output, args.operations)
            value = report(output)
        elif args.action == "run":
            value = run(
                output,
                args.runner_root.resolve(),
                args.max_parts,
                args.budget_seconds,
                args.wait_seconds,
            )
        else:
            value = report(output)
    print(json.dumps(value, ensure_ascii=False))
    return int(value.get("state") == "failed")


if __name__ == "__main__":
    sys.exit(main())
