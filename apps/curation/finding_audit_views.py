"""Candidate-scoped read-only view of an installed audit; never serve the report itself."""

import json
import re
from pathlib import Path

from django.conf import settings
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET

from apps.curation.finding_audit import CONTEXT_FIELDS, STAGES, VERSION
from apps.curation.finding_restatements import OUTCOMES
from apps.curation.knowledge_storage import digest
from apps.curation.knowledge_target_readiness import MESSAGES
from apps.curation.knowledge_views import _response
from apps.curation.models import KnowledgeCandidate, Passage

DIFFERENCES = set(CONTEXT_FIELDS) | {"result_group", "reported_value", "statement"}


def _public_cross(article, candidate, members):
    links = article.get("cross_passage_suggestions", [])
    selected = [
        link
        for link in links
        if any(candidate.group_id in source["member_ids"] for source in link["sources"])
    ]
    passage_ids = {s["passage_id"] for link in selected for s in link["sources"]}
    passages = {
        str(p.pk): p
        for p in Passage.objects.filter(
            version_id=candidate.version_id, pk__in=passage_ids
        )
    }
    output = []
    for link in selected:
        a, b = link["sources"]
        if a["passage_id"] == b["passage_id"] or link["kind"] not in OUTCOMES:
            raise ValueError("Invalid cross-passage link")
        sources = []
        for ref in (a, b):
            passage = passages[ref["passage_id"]]
            start, end = ref["start"], ref["end"]
            if (
                passage.locator != ref["locator"]
                or type(start) is not int
                or type(end) is not int
                or not 0 <= start < end <= len(passage.text)
                or not set(ref["member_ids"]) <= members.keys()
                or digest(passage.text[start:end]) != ref["quote_sha256"]
            ):
                raise ValueError("Cross-passage source verification failed")
            sources.append(
                {
                    "locator": passage.locator,
                    "start": start,
                    "end": end,
                    "quote": passage.text[start:end],
                    "current": candidate.group_id in ref["member_ids"],
                }
            )
        others = []
        for pair in link["candidate_pairs"]:
            first, second = pair
            if (
                link["kind"] != "repeated_wording"
                or first == second
                or not (
                    (first in a["member_ids"] and second in b["member_ids"])
                    or (second in a["member_ids"] and first in b["member_ids"])
                )
            ):
                raise ValueError("Invalid cross-passage candidate pair")
            if candidate.group_id in pair:
                other = second if first == candidate.group_id else first
                others.append({"group_id": other, "id": members[other][0]})
        output.append(
            {
                "id": digest([link["kind"], link["statistic"], sources]),
                "kind": link["kind"],
                "sources": sources,
                "other_candidates": others,
            }
        )
    return output


def _public_audit(candidate, report):
    version = candidate.version
    ids = version.material.identifiers
    pmid = str(ids.get("pubmed") or ids.get("pmid") or "")
    if (
        report["schema_version"] != VERSION
        or report["source_run"] != candidate.source_run
        or report["bundle_sha256"] != candidate.import_sha256
        or version.integrity_status != "valid"
    ):
        raise ValueError("Incompatible report")
    articles = [
        a
        for a in report["articles"]
        if a["pmid"] == pmid
        and a["version_id"] == str(version.pk)
        and a["source_sha256"] == version.sha256
    ]
    if not articles:
        return {"status": "not_generated"}
    (article,) = articles
    records = {r["group_id"]: r for r in article["records"]}
    # Authenticate every displayed member against its exact version and import.
    members = {
        group: (str(pk), fact)
        for group, pk, fact in KnowledgeCandidate.objects.filter(
            source_run=candidate.source_run,
            version_id=version.pk,
            import_sha256=candidate.import_sha256,
        ).values_list("group_id", "pk", "fact")
    }
    if (
        len(records) != len(article["records"])
        or set(members) != set(records)
        or any(records[g]["candidate_id"] != pk for g, (pk, _) in members.items())
    ):
        raise ValueError("Inconsistent candidate list")
    current = records[candidate.group_id]
    stage = current["stage"]
    reason_code = current["readiness"]["reason_code"]
    reason = (
        MESSAGES.get(reason_code) if stage not in {"unknown", "not_extracted"} else None
    )
    issues = [
        code
        for code in current["reason_codes"]
        if isinstance(code, str) and re.fullmatch("[a-z_]{1,100}", code)
    ]
    suggestions = article["duplicate_suggestions"]
    selections = []
    for suggestion in suggestions:
        groups = suggestion["member_ids"]
        if candidate.group_id not in groups:
            continue
        key = suggestion["source_match"]
        if (
            key["version_id"] != str(version.pk)
            or key["source_run"] != candidate.source_run
            or len(groups) != len(set(groups))
        ):
            raise ValueError("Mismatched suggestion")
        passage = Passage.objects.get(
            pk=key["passage_id"], version_id=version.pk, locator=key["locator"]
        )
        start, end = key["start"], key["end"]
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start < end <= len(passage.text)
        ):
            raise ValueError("Invalid source range")
        comparison = []
        differences = [
            field for field in suggestion["differences"] if field in DIFFERENCES
        ]
        for group in groups:
            pk, fact = members[group]
            (result,) = fact["results"]
            values = {
                k: fact[k] for k in CONTEXT_FIELDS if k in fact and k in differences
            }
            comparison.append(
                {
                    "id": pk,
                    "group_id": group,
                    "context": values,
                    "result_group": result.get("group"),
                    "value": result.get("value"),
                }
            )
        selections.append(
            {
                "measure": members[candidate.group_id][1]["results"][0].get("measure"),
                "locator": passage.locator,
                "start": start,
                "end": end,
                "quote": passage.text[start:end],
                "differences": differences,
                "members": comparison,
            }
        )
    return {
        "status": "available",
        "stage": stage,
        "stage_label": STAGES[stage],
        "reason": reason,
        "reason_codes": issues,
        "candidate_count": len(records),
        "suggestion_count": len(suggestions),
        "suggestions": selections,
        "cross_passage": _public_cross(article, candidate, members),
    }


@require_GET
def finding_audit(request, pk):
    if not request.user.is_authenticated:
        return _response({"error": "请登录后查看核对结果。"}, status=401)
    candidate = get_object_or_404(
        KnowledgeCandidate.objects.select_related("version__material"), pk=pk
    )
    root = getattr(settings, "BIOMED_FINDING_AUDIT_DIR", None)
    if not root or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", candidate.source_run
    ):
        return _response({"status": "not_generated"})
    directory = Path(root).resolve()
    path = directory / (candidate.source_run + ".json")
    try:
        if path.is_symlink():
            raise ValueError("Invalid report file")
        with path.open(encoding="utf-8") as f:
            return _response(_public_audit(candidate, json.load(f)))
    except FileNotFoundError:
        return _response({"status": "not_generated"})
    except (
        OSError,
        KeyError,
        TypeError,
        ValueError,
        AttributeError,
        Passage.DoesNotExist,
    ):
        return _response({"status": "unavailable"})
