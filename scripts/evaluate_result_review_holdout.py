"""Replay frozen result-sentence selection on explicitly named, disjoint whole batches."""

import argparse
import json
import os
from collections import Counter
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

from apps.curation.decision import digest
from apps.curation.private_reports import save_private
from scripts.freeze_result_review_queue import freeze_sources
from scripts.prepare_blind_finding_review import DEFAULT_ROOT, VERSION, read
from scripts.replay_quantitative_results import LIMIT, RULE, STAGES, replay


def workload(articles):
    """Count entries admitted by the application, including papers with empty queues."""
    papers = len(articles)
    loads = [len(p["queue"]) for p in articles]
    stages = Counter(f["stage"] for p in articles for f in p["findings"])
    negative = sum(q["explicit_null_wording"] for p in articles for q in p["queue"])
    return {
        "papers": papers,
        "selected_sentences": sum(stages.values()),
        "papers_with_selected_sentences": sum(bool(p["findings"]) for p in articles),
        "stage_counts": {s: stages[s] for s in STAGES},
        "queue_sentences": sum(loads),
        "queue_papers": sum(n > 0 for n in loads),
        "mean_per_paper": sum(loads) / papers if papers else None,
        "median_per_paper": median(loads) if papers else None,
        "papers_by_queue_size": {str(n): loads.count(n) for n in range(LIMIT + 1)},
        "queue_explicit_null_wording": negative,
    }


def with_application_queue(study_dir, papers, articles):
    from apps.curation.result_review import source_items

    by_pmid = {p["pmid"]: p for p in papers}
    if (
        len(by_pmid) != len(papers)
        or set(by_pmid) != {a["pmid"] for a in articles}
        or len(articles) != len(papers)
    ):
        raise ValueError(
            "The replay inventory differs from the frozen source inventory"
        )
    return [
        {
            **a,
            "queue": [
                {
                    "key": item["key"],
                    "explicit_null_wording": item["explicit_null_wording"],
                }
                for item in source_items(study_dir, by_pmid[a["pmid"]], a)
            ],
        }
        for a in articles
    ]


def evaluate(reference, root, batches):
    original = read(reference / "study/organizer.json")
    original_id = digest({k: original[k] for k in ("version", "seed", "papers")})
    if original["version"] != VERSION or original["study_id"] != original_id:
        raise ValueError("Invalid reference study")
    previous = read(reference / "audit/quantitative-results-v1.json")
    if previous["study_id"] != original_id or previous["schema"] != RULE:
        raise ValueError("Previous replay uses another rule or study")
    previous_latest = max(p["batch"] for p in original["papers"])
    with TemporaryDirectory() as private_dir:
        pack = Path(private_dir)
        ids, inventory = freeze_sources(pack, root, batches, original["papers"])
        held = replay(pack, root)
        articles = with_application_queue(pack, ids, held["articles"])
    return {
        "schema": "result-review-whole-batch-holdout-v1",
        "rule": RULE,
        "reference_report_sha256": digest(previous),
        "reference_study_id": original_id,
        "holdout_study_id": held["study_id"],
        "reference_latest_source_batch": previous_latest,
        "batches": inventory,
        "selection": "Predeclared whole delivered batches; every paper included, no condition on old screening or candidate production. Unique PMIDs and JATS hashes across both panels.",
        "denominator": "Per-paper workload includes all batch articles. The queue requires eligible source study strata, archived not_selected screening and no overlapping candidate evidence.",
        "reference": workload(
            with_application_queue(
                reference / "study", original["papers"], previous["articles"]
            )
        ),
        "held_out": workload(articles),
        "later_than_reference_source_batches": workload(
            [p for p in articles if p["batch"] > previous_latest]
        ),
        "contemporaneous_batches": workload(
            [p for p in articles if p["batch"] <= previous_latest]
        ),
        "by_stratum": {
            s: workload([p for p in articles if p["stratum"] == s])
            for s in sorted({p["stratum"] for p in articles})
        },
        "by_batch": {
            b: workload([p for p in articles if p["batch"] == b]) for b in batches
        },
        "articles": articles,
        "human_gold": False,
        "human_seconds": None,
        "semantic_recall": None,
    }


def main():
    import django

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--reference",
        type=Path,
        required=True,
        help="Organizer directory with study/ and audit/",
    )
    parser.add_argument(
        "--batch",
        action="append",
        required=True,
        help="Preselected complete source batch (repeatable)",
    )
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT.parent)
    parser.add_argument(
        "--selection-note",
        help="Describe the sampling frame fixed before viewing the replay",
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to((args.reference / "study").resolve()):
        parser.error("Store the organizer report outside the readers' study directory")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    report = evaluate(args.reference, args.root, args.batch)
    if args.selection_note:
        report["sampling_frame"] = args.selection_note
    save_private(report, args.output)
    print(
        json.dumps(
            {
                k: v
                for k, v in report.items()
                if k not in {"articles", "batches", "by_batch"}
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
