"""Read-only organizer view of the frozen study's verified table groups."""

import json
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required, permission_required
from django.http import HttpResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from apps.curation.blind_reading import read_pack
from apps.curation.decision import digest
from apps.curation.table_review_groups import (
    PRIORITIES,
    group_rows,
    review_groups,
    table_url,
)


def verify_cell(ref, source_cells, table_locator):
    if (
        not ref["locator"].startswith(table_locator + "/")
        or source_cells.get(ref["locator"]) != ref["text"]
    ):
        raise ValueError("A table cell differs from the frozen proof")


def verified_papers(report, root, papers):
    seen = set()
    for p in report["papers"]:
        pmid = p["pmid"]
        paper = papers[pmid]
        if (
            not re.fullmatch(r"[1-9][0-9]{0,9}", pmid)
            or pmid in seen
            or (
                p["source_sha256"],
                p["snapshot_sha256"],
                p["version_id"],
                p["batch"],
                p["stratum"],
            )
            != (
                paper["sha256"],
                paper["source_snapshot_sha256"],
                paper["version_id"],
                paper["batch"],
                paper["stratum"],
            )
        ):
            raise ValueError("Paper identity mismatch")
        seen.add(pmid)
        if not any(t["p_cells"] for t in p["tables"]):
            continue
        proof = json.loads((root / f"{pmid}.json").read_bytes())
        if (proof["version_id"], proof["sha256"], digest(proof)) != (
            paper["version_id"],
            paper["sha256"],
            paper["proof_sha256"],
        ):
            raise ValueError("Invalid frozen table proof")
        source_cells = {
            v["locator"]: v["text"] for v in proof["locations"] if v["kind"] == "table"
        }
        for t in p["tables"]:
            for cell in t["p_cells"]:
                verify_cell(cell["row_label"], source_cells, t["locator"])
                for field in [cell, *cell["other_cells_on_source_row"]]:
                    for ref in [field["cell"], *field["column_headers"]]:
                        verify_cell(ref, source_cells, t["locator"])
        yield {**p, "pmcid": paper["pmcid"], "title": paper["title"]}
    if seen != set(papers):
        raise ValueError("Incomplete study panel")


def table_context(root):
    directory, catalog, papers = read_pack(root / "study")
    report = json.loads((root / "audit/table-opportunities-v1.json").read_bytes())
    if (
        report["schema"] != "table-opportunity-audit-v1"
        or report["study_id"] != catalog["study_id"]
    ):
        raise ValueError("No matching table audit for this study")
    groups = review_groups(verified_papers(report, directory, papers))
    for group in groups:
        group["reason"] = PRIORITIES[group["priority"]]
        group["url"] = table_url(group["paper"]["pmcid"], group["table"])
        group["rows"] = group_rows(group)
    return {
        "configured": True,
        "paper_count": len(papers),
        "group_count": len(groups),
        "groups": groups,
    }


@never_cache
@login_required
@permission_required("curation.change_resultreview", raise_exception=True)
@require_safe
def result_review_tables(request):
    configured = getattr(settings, "RESULT_REVIEW_DIR", None)
    try:
        if (
            configured
            and (Path(configured) / "audit/table-opportunities-v1.json").is_file()
        ):
            ctx = table_context(Path(configured))
        else:
            ctx = {"configured": False}
    except (OSError, TypeError, ValueError, KeyError, IndexError):
        return HttpResponse("本次冻结原表核对未通过。", status=503)
    return render(request, "portal/result_review_tables.html", ctx)
