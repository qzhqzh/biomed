"""Build a private result-review queue from named, locally delivered JATS batches."""

import argparse
import json
import os
import re
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlparse
from uuid import UUID

from apps.curation.decision import digest
from apps.curation.private_reports import save_private
from scripts.audit_table_opportunities import processing_stratum
from scripts.knowledge_observation_report import batch_path, verified_batch
from scripts.prepare_blind_finding_review import DEFAULT_ROOT, VERSION, read
from scripts.replay_quantitative_results import replay


def make_proof(doc):
    (version,) = [v for v in doc["versions"] if v["id"] == doc["fulltext_version_id"]]
    version_id = str(UUID(version["id"]))
    if (
        version["integrity_status"] != "valid"
        or version["media_type"] != "application/jats+xml"
        or not version["rights"]
        or not doc["passages"]
        or doc["passages_sha256"] != digest(doc["passages"])
        or any(str(UUID(p["version_id"])) != version_id for p in doc["passages"])
    ):
        raise ValueError(
            "Cannot verify a versioned PMC JATS source for every declared paper"
        )
    (identifier,) = parse_qs(urlparse(version["source_url"]).query)["identifier"]
    pmc = re.fullmatch(r"oai:pubmedcentral\.nih\.gov:([0-9]+)", identifier)
    if not pmc:
        raise ValueError("Missing PMC source identity")
    proof = {
        "version_id": version_id,
        "sha256": version["sha256"],
        "locations": [
            {
                "kind": "passage",
                "locator": p["locator"],
                "text": p["text"],
                "passage_id": p["id"],
            }
            for p in doc["passages"]
        ],
    }
    return proof, "PMC" + pmc[1], version["rights"]


def freeze_sources(pack, root, batches, reference_papers=()):
    if not batches or len(batches) != len(set(batches)):
        raise ValueError("Specify each delivered batch once")
    identity = {p["pmid"] for p in reference_papers}
    hashes = {p["sha256"] for p in reference_papers}
    inventory, ids = [], []
    for batch in sorted(batches, reverse=True):
        folder = batch_path(root, batch)
        snapshot = read(folder / "sources/snapshot.json")
        if snapshot["sha256"] != digest(snapshot["snapshot"]):
            raise ValueError("Archived snapshot mismatch")
        bundle = read(folder / "final/knowledge.json")
        if bundle.get("source_run") != batch:
            raise ValueError("Delivered bundle belongs to a different batch")
        result_file = folder / "batch-result.json"
        if (
            result_file.is_file()
            and read(result_file).get("state") == "no_solid_articles"
        ):
            raise ValueError("The batch did not produce a verified local delivery")
        records, _, _, _ = verified_batch(root, {"id": batch})
        article_states = read(folder / "processing-report.json")["articles"]
        outcomes = {str(a["pmid"]): a["queue_state"] for a in article_states}
        docs = snapshot["snapshot"]["documents"]
        if (
            len(outcomes) != len(article_states)
            or {str(d["pmid"]) for d in docs} != set(outcomes)
            or any(str(r["article"]["pmid"]) not in outcomes for r in records)
        ):
            raise ValueError("Whole batch and outcome inventories differ")
        count = Counter(str(r["article"]["pmid"]) for r in records)
        for doc in docs:
            pmid = str(doc["pmid"])
            proof, pmcid, rights = make_proof(doc)
            if (
                not re.fullmatch(r"[1-9]\d{0,9}", pmid)
                or pmid in identity
                or proof["sha256"] in hashes
            ):
                raise ValueError("Reused paper/source in reference or held-out batches")
            identity.add(pmid)
            hashes.add(proof["sha256"])
            save_private(proof, pack / f"{pmid}.json")
            ids.append(
                {
                    "pmid": pmid,
                    "title": doc["title"],
                    "rights": rights,
                    "pmcid": pmcid,
                    "batch": batch,
                    "stratum": processing_stratum(outcomes[pmid], count[pmid]),
                    "version_id": proof["version_id"],
                    "sha256": proof["sha256"],
                    "proof_sha256": digest(proof),
                    "source_snapshot_sha256": snapshot["sha256"],
                }
            )
        inventory.append(
            {
                "batch": batch,
                "papers": len(docs),
                "snapshot_sha256": snapshot["sha256"],
            }
        )
    seed = {"version": VERSION, "seed": "disjoint-whole-batches-v1", "papers": ids}
    study_id = digest(seed)
    save_private({**seed, "study_id": study_id}, pack / "organizer.json")
    fields = ("pmid", "pmcid", "title", "version_id", "sha256")
    save_private(
        {
            "version": VERSION,
            "study_id": study_id,
            "papers": [{k: p[k] for k in fields} for p in ids],
        },
        pack / "catalog.json",
    )
    return ids, inventory


def publish_queue(root, batches, output):
    if output.is_symlink() or output.exists():
        raise FileExistsError(f"Queue destination already exists: {output}")
    batches_root = (root / "batches").resolve()
    output = output.resolve()
    if output.is_relative_to(batches_root) or batches_root.is_relative_to(output):
        raise ValueError("Keep the queue destination outside the source batches")
    from apps.curation.result_review import load_queue

    output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        built = Path(temp) / "queue"
        study = built / "study"
        built.mkdir(mode=0o700)
        study.mkdir(mode=0o700)
        papers, inventory = freeze_sources(study, root, batches)
        report = replay(study, root)
        save_private(report, built / "audit/quantitative-results-v1.json")
        study_id, items = load_queue(built)
        summary = {
            "study_id": study_id,
            "rule": report["schema"],
            "batches": inventory,
            "papers": len(papers),
            "review_items": len(items),
            "papers_with_review_items": len({i["pmid"] for i in items.values()}),
        }
        # Reserve before the atomic directory move. A concurrent builder or a
        # retry cannot replace an empty or nonempty destination.
        output.mkdir(mode=0o700)
        try:
            built.rename(output)
        except OSError:
            output.rmdir()
            raise
    return summary


def main():
    import django

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--batch",
        required=True,
        action="append",
        help="Delivered source batch ID (repeatable)",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=DEFAULT_ROOT.parent,
        help="Knowledge processing root",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="New private BIOMED_RESULT_REVIEW_DIR",
    )
    args = parser.parse_args()
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    try:
        result = publish_queue(args.root, args.batch, args.output)
    except (KeyError, ValueError, OSError) as error:
        parser.error(str(error))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
