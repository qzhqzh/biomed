"""Audit frozen findings, source-backed repeat suggestions and offline target routing."""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.curation.finding_audit import audit_bundle


class Command(BaseCommand):
    help = "只读核对冻结候选的目标分流及篇内疑似重复。仅输出建议，不改候选或人工参考。"
    requires_system_checks = ()

    def add_arguments(self, parser):
        parser.add_argument("--bundle", required=True, type=Path)
        parser.add_argument("--snapshot", required=True, type=Path)
        parser.add_argument("--pmid", action="append", default=[])
        parser.add_argument("--output", type=Path, help="输出到新文件；省略则打印 JSON")

    def handle(self, *args, **options):
        try:
            report = audit_bundle(
                json.loads(options["bundle"].read_text(encoding="utf-8")),
                json.loads(options["snapshot"].read_text(encoding="utf-8")),
                options["pmid"],
            )
            document = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False)
            if path := options["output"]:
                with path.open("x", encoding="utf-8") as out:
                    out.write(document + "\n")
            else:
                self.stdout.write(document)
        except (OSError, KeyError, TypeError, ValueError) as error:
            raise CommandError(str(error)) from error
