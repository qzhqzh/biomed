"""Resume the biomed write after an identified Web outage, with the same frozen batch."""

import fcntl
import json
import subprocess
from pathlib import Path

from apps.curation.knowledge_export import digest
from apps.curation.pubtator import atomic_json, read
from scripts.prepare_knowledge_intake import sha

ROOT = Path(__file__).resolve().parents[1]
WEB_STOPPED = 'service "web" is not running'
REGISTRY = "registry"
CANDIDATES = "candidates"


class DeliveryUnavailable(RuntimeError):
    def __init__(self, stage):
        self.stage = stage
        super().__init__("biomed Web 未运行，模型提取已完成，等待实体归一入库" if stage == REGISTRY
                         else "biomed Web 未运行，模型提取已完成，等待候选入库")


def failed_write_stage(log, offset):
    """Only classify the traceback of this attempt, not a previous appended log entry."""
    with log.open("rb") as stream:
        stream.seek(0, 2)
        stream.seek(max(offset, stream.tell() - 8192))
        lines = stream.read().decode(errors="replace").rstrip().splitlines()
    if not lines or lines[-1] != f"RuntimeError: {WEB_STOPPED}":
        return None
    frames = "\n".join(lines[:-1]).rsplit("Traceback (most recent call last):", 1)[-1]
    if "/scripts/run_literature_batch.py" not in frames or ", in deliver_batch" not in frames:
        return None
    return REGISTRY if ", in import_patch" in frames else CANDIDATES


def checkpoint(folder, stage):
    paths = ["service-method.json", "extraction-result.json", "delivery/bundle.json",
             "delivery/summary.json", "sources/snapshot.json", "source-selection.json",
             "batch-manifest.json"]
    if stage == CANDIDATES:
        paths.extend(f"final/{name}.json" for name in (
            "knowledge", "source-manifest", "entity-normalization", "tumor-api-export"))
        paths.append("classification/selection.json")
        paths.extend(name for name in ("classification-routing.json", "fallback-fulltext-v1/routing.json",
                                       "selection.json") if (folder / name).exists())
    elif stage != REGISTRY:
        raise ValueError("Unknown biomed delivery stage")
    bundle = read(folder / "delivery/bundle.json")
    if bundle.get("source_run") != folder.name:
        raise ValueError("Extraction bundle belongs to a different batch")
    return {"stage": stage, "files": {name: sha(folder / name) for name in paths}}


def web_running():
    result = subprocess.run(["docker", "compose", "ps", "--status", "running", "--quiet", "web"],
                            cwd=ROOT, capture_output=True, timeout=10, check=True)
    return bool(result.stdout.strip())


def import_frozen_candidates(path):
    with path.open("rb") as stream:
        result = subprocess.run(["docker", "compose", "exec", "-T", "web", "python", "manage.py",
                                 "import_knowledge_candidates", "--input", "/dev/stdin"],
                                cwd=ROOT, stdin=stream, capture_output=True, timeout=300, check=False)
    if result.returncode:
        if result.stderr.decode(errors="replace").strip() == WEB_STOPPED:
            raise DeliveryUnavailable(CANDIDATES)
        raise RuntimeError("Frozen biomed candidate import failed with exit code " + str(result.returncode))
    return json.loads(result.stdout)


def _save_once(path, value):
    if path.is_file():
        if read(path) != value:
            raise ValueError(f"Existing {path.name} differs from the frozen delivery")
    else:
        atomic_json(path, value)


def complete_candidate_delivery(folder, expected):
    """Finish only the receipt and batch summary, under the original batch lock."""
    from scripts.run_literature_batch import VERSION, delivery_classification

    with (folder / "batch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if expected != checkpoint(folder, CANDIDATES):
            raise ValueError("Frozen delivery checkpoint changed")
        final = folder / "final"
        knowledge = final / "knowledge.json"
        bundle = read(knowledge)
        package = read(final / "tumor-api-export.json")
        manifest = read(final / "source-manifest.json")
        bundle_digest = digest(bundle)
        original = expected["files"]["delivery/bundle.json"]
        if (manifest.get("version") != VERSION or manifest.get("bundle_sha256") != original
                or bundle.get("provenance", {}).get("original_extraction_bundle_sha256") != original
                or bundle.get("source_run") != folder.name or package.get("source_run") != folder.name
                or package.get("source_bundle_sha256") != bundle_digest):
            raise ValueError("Final payload differs from the extraction or offline package")
        extraction = read(folder / "delivery/summary.json")
        articles = {row["pmid"]: dict(row) for row in delivery_classification(folder)["records"]}
        for row in extraction["article_outcomes"]:
            articles[row["pmid"]]["extraction"] = row
        summary = {"version": VERSION, "state": extraction["state"], "articles": list(articles.values()),
                   "knowledge_records": len(bundle["records"]), "compatibility_counts": package["counts"],
                   "offline_ready_count": package["offline_ready_count"],
                   "quality": "unreviewed; independent of extraction",
                   "automatic_entity_operation_count": len(package["entity_operations"]),
                   "ready_after_entity_sync_count": package["ready_after_entity_sync_count"],
                   "entity_normalization": read(final / "entity-normalization.json")["counts"],
                   "target_written": False, "submit_ready": False}
        if (final / "summary.json").exists() and read(final / "summary.json") != summary:
            raise ValueError("Frozen summary conflicts with the final delivery")
        receipt_path = final / "import-receipt.json"
        file_hash = expected["files"]["final/knowledge.json"]
        if receipt_path.exists():
            receipt = read(receipt_path)
        else:
            receipt = {"bundle_sha256": file_hash, "result": import_frozen_candidates(knowledge),
                       "published": False, "target_written": False}
        result = receipt["result"]
        if (receipt.get("bundle_sha256") != file_hash or result.get("source_run") != folder.name
                or result.get("import_sha256") != bundle_digest or result.get("dry_run") is not False
                or result.get("candidate_count") != len(bundle["records"]) or "entity_registry" not in result):
            raise ValueError("Import receipt does not identify the exact frozen candidates")
        _save_once(receipt_path, receipt)
        _save_once(final / "summary.json", summary)
