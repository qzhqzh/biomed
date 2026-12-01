"""Extract source-bound prognostic and toxicity observations alongside a frozen literature batch."""

import argparse
import fcntl
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.curation.decision import digest
from apps.curation.prognostic_facts import DEFINITION, VERSION, observation
from scripts.benchmark_passage_screening import load_inputs
from scripts.light_entity_pilot import runner_row
from scripts.prepare_knowledge_intake import freeze, read, sha
from scripts.prepare_minimal_e2e import article_record
from scripts.run_minimal_pipeline import (
    MODEL_PYTHON,
    execute_command,
    require_model_completion,
)


def prepare(batch, output):
    plan = read(batch / "selection.json")
    inputs = batch / "screening/inputs.json"
    dataset = (
        load_inputs(inputs, plan["passages"]) if plan["passages"] else read(inputs)
    )
    if (
        digest(dataset) != plan["inputs_sha256"]
        or len(dataset["records"]) != plan["passages"]
    ):
        raise ValueError("Source paragraphs differ from the frozen selection")
    articles, windows, rows = {}, {}, []
    by_paper = defaultdict(list)
    for row in dataset["records"]:
        by_paper[row["pmid"]].append(row)
    for doc in dataset["documents"]:
        pmid = doc["pmid"]
        if not re.fullmatch(r"[1-9][0-9]{0,9}", pmid) or pmid in articles:
            raise ValueError("Invalid or duplicate source article")
        article = article_record(read(batch / f"screening/documents/{pmid}.json"))
        articles[pmid] = article
        passages = sorted(by_paper.pop(pmid, []), key=lambda p: p["ordinal"])
        if (
            len(passages) != doc["passage_count"]
            or article["pmid"] != pmid
            or any(
                article[k] != doc[k] for k in ("title", "version_id", "source_sha256")
            )
        ):
            raise ValueError(
                "Article identity or passage count differs from the frozen source"
            )
        for i, center in enumerate(passages):
            if any(center[k] != article[k] for k in ("version_id", "source_sha256")):
                raise ValueError("Passage belongs to a different source version")
            window = {"CENTER": center}
            if i:
                window["PREVIOUS"] = passages[i - 1]
            if i + 1 < len(passages):
                window["NEXT"] = passages[i + 1]
            windows[center["id"]] = window
            rows.append(
                runner_row(
                    center["id"],
                    "\n\n".join(
                        label + "\n" + source["text"]
                        for label, source in window.items()
                    ),
                )
            )
    if by_paper:
        raise ValueError("Source article metadata missing")
    # No dependence on the earlier treatment/diagnostic screening decision.
    freeze(output / "inputs.json", {"records": rows})
    freeze(output / "definition.json", DEFINITION)
    freeze(
        output / "sources.json",
        {
            "selection_sha256": sha(batch / "selection.json"),
            "assembly_sha256": sha(ROOT / "apps/curation/prognostic_facts.py"),
            "driver_sha256": sha(Path(__file__)),
            "articles": articles,
            "inputs_sha256": sha(inputs),
        },
    )
    return articles, windows


def deliver(output, articles, windows, results):
    if set(windows) != set(results):
        raise ValueError("Source paragraph coverage is incomplete")
    facts, unresolved = {}, []
    for rid, model in results.items():
        payload = model.get("payload")
        if (
            model["status"] != "classified"
            or not isinstance(payload, dict)
            or set(payload) != {"facts"}
            or not isinstance(payload["facts"], list)
        ):
            unresolved.append(
                {
                    "passage_id": rid,
                    "reason": model["status"]
                    if model["status"] != "classified"
                    else "invalid_payload",
                }
            )
            continue
        window = windows[rid]
        for n, item in enumerate(payload["facts"]):
            try:
                record = observation(item, window, articles[window["CENTER"]["pmid"]])
            except (TypeError, ValueError) as exc:
                unresolved.append(
                    {"passage_id": rid, "fact_index": n, "reason": str(exc)}
                )
                continue
            facts[record["group_id"]] = record
    metadata = {
        "method": VERSION,
        "inputs_sha256": sha(output / "inputs.json"),
        "sources_sha256": sha(output / "sources.json"),
        "definition_sha256": sha(output / "definition.json"),
        "model_manifest_sha256": sha(output / "model/manifest.json")
        if results
        else None,
    }
    # Include model output in the identity as an independently rerun sample can actually differ.
    run = "prognostic-" + digest([metadata, list(facts)])[:24]
    records = list(facts.values())
    bundles = []
    for i in range(0, len(records), 200):
        path = output / f"knowledge-{1 + i // 200}.json"
        freeze(
            path,
            {
                "schema_version": "knowledge-candidates-v1",
                "source_run": run + f"-{1 + i // 200}",
                "records": records[i : i + 200],
                "provenance": metadata,
            },
        )
        bundles.append(path)
    source_counts = Counter(w["CENTER"]["pmid"] for w in windows.values())
    record_counts = Counter(record["article"]["pmid"] for record in records)
    unresolved_counts = Counter(
        windows[item["passage_id"]]["CENTER"]["pmid"] for item in unresolved
    )
    summary = {
        "method": VERSION,
        "articles": {
            pmid: {
                "paragraphs": source_counts[pmid],
                "records": record_counts[pmid],
                "unresolved_items": unresolved_counts[pmid],
            }
            for pmid in articles
        },
        "paragraphs": len(windows),
        "records": len(facts),
        "unresolved": unresolved,
        "state": "partial" if unresolved else "completed",
        "bundles": [p.name for p in bundles],
        "target_written": False,
    }
    freeze(output / "summary.json", summary)
    return summary, bundles


def import_bundles(paths):
    for path in paths:
        receipt = path.with_suffix(".receipt.json")
        bundle_sha = sha(path)
        if receipt.exists():
            if read(receipt)["bundle_sha256"] != bundle_sha:
                raise ValueError("Import receipt is for a different bundle")
            continue
        with path.open("rb") as stream:
            proc = subprocess.run(
                [
                    "docker",
                    "compose",
                    "exec",
                    "-T",
                    "web",
                    "python",
                    "manage.py",
                    "import_knowledge_candidates",
                    "--input",
                    "/dev/stdin",
                ],
                cwd=ROOT,
                stdin=stream,
                check=True,
                capture_output=True,
            )
        result = json.loads(proc.stdout)
        if (
            result.get("source_run") != read(path)["source_run"]
            or result.get("dry_run") is not False
        ):
            raise ValueError("Import did not confirm the frozen source run")
        freeze(receipt, {"bundle_sha256": bundle_sha, "result": result})


def run(
    batch,
    output,
    *,
    prepare_only=False,
    model_python=MODEL_PYTHON,
    import_to_local=False,
):
    batch, output = batch.resolve(), output.resolve()
    if output == batch:
        raise ValueError("Use a separate output directory")
    output.mkdir(parents=True, exist_ok=True)
    with (output / "prognosis.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (
            not (batch / "selection.json").is_file()
            and (batch / "batch-result.json").is_file()
            and read(batch / "batch-result.json").get("state") == "no_solid_articles"
        ):
            summary = {
                "method": VERSION,
                "state": "no_selected_articles",
                "paragraphs": 0,
                "records": 0,
                "target_written": False,
            }
            freeze(output / "summary.json", summary)
            return summary
        articles, windows = prepare(batch, output)
        if prepare_only:
            return {"state": "prepared", "paragraphs": len(windows), "method": VERSION}
        results = {}
        if windows:
            command = [
                str(model_python),
                "scripts/benchmark_knowledge_candidates.py",
                "--inputs",
                str(output / "inputs.json"),
                "--definition",
                str(output / "definition.json"),
                "--output",
                str(output / "model"),
                "--max-input-tokens",
                "6144",
                "--max-new-tokens",
                "2048",
                "--resume",
            ]
            execute_command(command, output / "model.log")
            results = require_model_completion(
                output / "model",
                output / "inputs.json",
                output / "definition.json",
                allow_input_too_long=True,
            )
        summary, bundles = deliver(output, articles, windows, results)
        if import_to_local:
            import_bundles(bundles)
        return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--model-python", type=Path, default=MODEL_PYTHON)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--import-to-local", action="store_true")
    args = parser.parse_args()
    print(
        json.dumps(
            run(
                args.batch,
                args.output,
                model_python=args.model_python,
                prepare_only=args.prepare_only,
                import_to_local=args.import_to_local,
            )
        )
    )
