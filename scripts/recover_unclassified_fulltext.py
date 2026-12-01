"""Prepare a failed full-text classification for passage-level literature-fact extraction.

List a frozen batch's oversized articles with --batch. Select one with --pmid
and --output to verify every paragraph and prepare the existing screening
pipeline in a separate directory. Add --extract to run or resume the local
models. This path does not reclassify the article or import any knowledge.
"""

import argparse
import fcntl
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from apps.curation.decision import digest
from scripts.prepare_knowledge_intake import freeze, read, sha
from scripts.prepare_minimal_e2e import freeze_snapshot_sources
from scripts.run_literature_batch import cached_fulltext_fallback
from scripts.run_minimal_pipeline import MODEL_PYTHON, run_pipeline, screen_pipeline


def oversized_articles(batch):
    batch = Path(batch)
    ledger = read(batch / "classification-routing-v2.json")
    fallback_path = batch / "fallback-fulltext-v1/routing.json"
    if (ledger["fallback_routing_sha256"] != sha(fallback_path)
            or ledger["original_selection_sha256"] != sha(batch / "classification/selection.json")):
        raise ValueError("Classification ledger differs from the original fallback")
    original = {row["pmid"]: row for row in read(fallback_path)["records"]}
    result = []
    for row in ledger["records"]:
        failure = row.get("fulltext_fallback", {})
        if failure != original[row["pmid"]]:
            raise ValueError("Article classification differs from its frozen fallback")
        if row.get("effective_status") == "unresolved" and failure["fallback_status"] == "input_too_long":
            result.append(failure)
    return result


def recovery_bundles(output, manifest):
    bundle = read(output / "delivery/bundle.json")
    provenance = {**manifest, "pipeline_manifest_sha256": sha(output / "pipeline-manifest.json"),
                  "delivery_sha256": sha(output / "delivery/bundle.json")}
    identity = f"passage-recovery-{manifest['pmid']}-{digest(provenance)[:24]}"
    paths = []
    # The standard importer accepts 1..200 records and identifies an immutable
    # import by source_run. Each part can be retried independently.
    for start in range(0, len(bundle["records"]), 200):
        part = start // 200 + 1
        path = output / f"recovered-knowledge-{part}.json"
        freeze(path, {**bundle, "source_run": f"{identity}-{part}",
                      "provenance": {**bundle["provenance"], "recovery": provenance},
                      "records": bundle["records"][start:start + 200]})
        paths.append(str(path))
    return paths


def recover(batch, pmid, output, *, extract=False, model_python=MODEL_PYTHON, per_document_limit=None):
    batch, output = Path(batch).resolve(strict=True), Path(output).resolve()
    if output.is_relative_to(batch) or batch.is_relative_to(output):
        raise ValueError("Use an output directory separate from the original batch")
    if per_document_limit is not None and (type(per_document_limit) is not int or per_document_limit < 1):
        raise ValueError("Per-document limit must be a positive integer")
    failed = next((article for article in oversized_articles(batch) if article["pmid"] == pmid), None)
    if not failed:
        raise ValueError("No unresolved input_too_long classification for this PMID")

    folder = batch / "fallback-fulltext-v1"
    selection = batch / "classification/selection.json"
    snapshots = [Path(path) for path in read(folder / "preparation.json")["sources"]]
    cached_fulltext_fallback(folder, snapshots, selection, read(selection))
    snapshot = Path(failed["source_snapshot"])
    if snapshot not in snapshots:
        raise ValueError("Article source is outside the frozen fallback inputs")
    manifest = {
        "method": "unresolved-fulltext-passage-recovery-v1", "pmid": pmid,
        "batch": batch.name, "classification_status": "unresolved",
        "fallback_status": failed["fallback_status"], "input_tokens": failed["model_input_tokens"],
        "version_id": failed["fulltext_version_id"], "source_sha256": failed["fulltext_source_sha256"],
        "routing_sha256": sha(batch / "classification-routing-v2.json"),
        "model_result_sha256": failed["model_result_sha256"],
    }
    output.mkdir(parents=True, exist_ok=True)
    with (output / "recovery.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest_path = output / "recovery-manifest.json"
        if not manifest_path.exists() and any(p.name != "recovery.lock" for p in output.iterdir()):
            raise ValueError("Recovery requires an empty output directory or its own previous run")
        freeze(manifest_path, manifest)
        plan = freeze_snapshot_sources(output, [snapshot], [pmid])
        if not plan["passages"]:
            return {"state": "source_unavailable", "pmid": pmid, "source_statuses": plan["source_statuses"]}
        document, = read(output / "screening/inputs.json")["documents"]
        if (document["version_id"] != manifest["version_id"]
                or document["source_sha256"] != manifest["source_sha256"]):
            raise ValueError("Passage source version differs from the failed article")
        result = {"state": "ready_for_screening", "title": document["title"], "pmid": pmid,
                  "passages": plan["passages"], "classification_status": "unresolved",
                  "inputs": str(output / "screening/inputs.json")}
        if extract:
            screen_pipeline(output, model_python=model_python)
            extraction = run_pipeline(output, model_python=model_python, import_to_local=False,
                                      per_document_limit=per_document_limit, pubtator=False)
            result.update(state=extraction["state"], extraction=extraction,
                          review_bundles=recovery_bundles(output, manifest))
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", type=Path, required=True, help="Original batch directory")
    parser.add_argument("--pmid")
    parser.add_argument("--output", type=Path, help="Separate recovery directory for this article")
    parser.add_argument("--extract", action="store_true", help="Run the existing paragraph models after preparation")
    parser.add_argument("--model-python", type=Path, default=MODEL_PYTHON)
    parser.add_argument("--per-document-limit", type=int, help="Limit extraction to the first N positive passages")
    args = parser.parse_args()
    if bool(args.pmid) != bool(args.output) or (args.extract and not args.pmid):
        parser.error("--pmid and --output must be supplied together when recovering an article")
    if args.per_document_limit is not None and (not args.extract or args.per_document_limit < 1):
        parser.error("--per-document-limit requires --extract and a positive integer")
    if args.pmid:
        result = recover(args.batch, args.pmid, args.output, extract=args.extract, model_python=args.model_python,
                         per_document_limit=args.per_document_limit)
    else:
        result = [{"pmid": r["pmid"], "status": r["fallback_status"], "input_tokens": r["model_input_tokens"],
                   "version_id": r["fulltext_version_id"]} for r in oversized_articles(args.batch)]
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
