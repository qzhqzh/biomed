"""Replay frozen candidate runs for the organizer's fixed study manifest (offline)."""

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")


def replay(study, batches):
    from apps.curation.decision import digest
    from apps.curation.finding_audit import audit_bundle
    from apps.curation.finding_restatements import RULE_VERSION

    if (
        digest({k: study[k] for k in ("version", "seed", "papers")})
        != study["study_id"]
    ):
        raise ValueError("Study manifest digest mismatch")
    by_batch = defaultdict(list)
    pmids = set()
    for paper in study["papers"]:
        pmid = str(paper["pmid"])
        if pmid in pmids or Path(paper["batch"]).name != paper["batch"]:
            raise ValueError("Repeated article or invalid batch")
        pmids.add(pmid)
        by_batch[paper["batch"]].append(paper)
    totals = Counter()
    articles = []
    for batch, papers in sorted(by_batch.items()):
        folder = batches / batch
        snapshot = json.loads((folder / "sources/snapshot.json").read_text())
        bundle = json.loads((folder / "final/knowledge.json").read_text())
        manifest = {str(p["pmid"]): p for p in papers}
        audit = audit_bundle(bundle, snapshot, list(manifest))
        for article in audit["articles"]:
            paper = manifest[article["pmid"]]
            if (
                article["version_id"] != paper["version_id"]
                or article["source_sha256"] != paper["sha256"]
                or snapshot["sha256"] != paper["source_snapshot_sha256"]
            ):
                raise ValueError("Study and frozen source disagree")
            summary = article["summary"]
            keyed = article["original_study_quantitative_sentence_anchors"]
            totals.update(
                {
                    "papers": 1,
                    "tiered_candidates": sum(
                        v
                        for k, v in summary["tier_counts"].items()
                        if k != "not_in_tiers"
                    ),
                    "original_study_quantitative_sentence_anchors": keyed,
                    "records": summary["records"],
                    "same_sentence_groups": summary["suggestion_groups"],
                    "candidate_pairs": summary["cross_passage_candidate_pairs"],
                    **summary["cross_passage_counts"],
                }
            )
            articles.append(
                {
                    "pmid": article["pmid"],
                    "version_id": article["version_id"],
                    "bundle_sha256": audit["bundle_sha256"],
                    "batch": batch,
                    "summary": summary,
                    "original_study_quantitative_sentence_anchors": keyed,
                    "cross_passage_suggestions": article["cross_passage_suggestions"],
                }
            )
    return {
        "study_id": study["study_id"],
        "rule": RULE_VERSION,
        "summary": dict(totals),
        "articles": sorted(articles, key=lambda a: a["pmid"]),
    }


if __name__ == "__main__":
    import django

    django.setup()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--study", type=Path, required=True, help="Frozen organizer.json"
    )
    parser.add_argument("--batches", type=Path, required=True)
    parser.add_argument(
        "--output", type=Path, required=True, help="New organizer-only JSON file"
    )
    args = parser.parse_args()
    output = replay(json.loads(args.study.read_text()), args.batches)
    with os.fdopen(
        os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600),
        "w",
        encoding="utf-8",
    ) as stream:
        json.dump(output, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(json.dumps(output["summary"]))
