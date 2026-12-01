"""Export retained source-grounded statements from the current result-review queue."""

from collections import Counter, defaultdict
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.curation.decision import digest
from apps.curation.models import ResultReview
from apps.curation.private_reports import save_private
from apps.curation.result_review import load_queue


def export_examples(study, queue, *, practice):
    labels = defaultdict(dict)
    ordered = ResultReview.objects.filter(study=study, practice=practice).order_by(
        "key", "actor_id", "-revision"
    )
    for review in ordered.iterator():
        labels[review.key].setdefault(review.actor_id, review)

    dispositions = Counter()
    examples = []
    for key, by_reviewer in labels.items():
        rows = list(by_reviewer.values())
        current = queue.get(key)
        if not current:
            raise ValueError("已核读记录在当前冻结队列中缺失。")
        for row in rows:
            if digest(row.source) != key or any(
                name not in current or current[name] != value
                for name, value in row.source.items()
            ):
                raise ValueError("审核保存的出处与当前冻结原文不一致。")
        decisions = {row.decision for row in rows}
        disposition = next(iter(decisions)) if len(decisions) == 1 else "mixed"
        dispositions[disposition] += 1
        if disposition != "retain":
            continue
        examples.append(
            {
                "key": key,
                "source": rows[0].source,
                # A single sentence can support different statements. Each submitted
                # statement retains its own reviewer and revision, even when all retain.
                "labels": [
                    {
                        "review_id": str(row.pk),
                        "reviewer_id": str(row.actor_id),
                        "revision": row.revision,
                        "statement_index": index,
                        "statement": statement,
                        "note": row.note,
                    }
                    for row in rows
                    for index, statement in enumerate(row.reviewed_statements, start=1)
                ],
            }
        )
    return {
        "schema": "reviewed-result-examples-v1",
        "study_id": study,
        "practice": practice,
        "purpose": "extraction_reference",
        "independent_gold": False,
        "summary": {
            "queue_candidates": len(queue),
            "reviewed_candidates": len(labels),
            "pending_candidates": len(queue) - len(labels),
            "latest_dispositions": dict(sorted(dispositions.items())),
            "retained_candidates": len(examples),
            "retained_statements": sum(len(e["labels"]) for e in examples),
        },
        "examples": examples,
    }


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--output",
            type=Path,
            required=True,
            help="New private organizer JSON, outside the frozen input.",
        )
        parser.add_argument(
            "--practice",
            action="store_true",
            help="Export only clearly marked practice decisions.",
        )

    def handle(self, *args, **options):
        root = getattr(settings, "RESULT_REVIEW_DIR", None)
        if not root:
            raise CommandError("尚未配置结果句复核目录。")
        root = Path(root)
        output = options["output"]
        if any(
            output.resolve().is_relative_to(root.resolve() / child)
            for child in ("study", "audit")
        ):
            raise CommandError("请将审核结果导出到冻结输入之外。")
        try:
            study, queue = load_queue(root)
            report = export_examples(study, queue, practice=options["practice"])
            save_private(report, output)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            raise CommandError(str(exc)) from exc
        summary = report["summary"]
        self.stdout.write(
            f"队列 {summary['queue_candidates']} 条，已复核 {summary['reviewed_candidates']} 条，"
            f"导出 {summary['retained_statements']} 条保留陈述。"
        )
