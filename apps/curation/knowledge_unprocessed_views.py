"""Surface incomplete paper attempts from the knowledge worker's own ledger."""

import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.http import require_GET

PAGE_SIZE = 20


def _partial_reason(outcome):
    extraction = outcome.get("extraction") or {}
    screening = extraction.get("screening") or {}
    positive, selected = screening.get("positive_packets"), extraction.get("selected_packets")
    unselected = max(0, positive - selected) if type(positive) is int and type(selected) is int else 0
    counts = (
        ("段筛选未决", len(screening.get("unresolved_passage_ids") or [])),
        ("个片段超过上下文预算", len(screening.get("over_budget_packet_ids") or [])),
        ("条抽取失败", extraction.get("failed_extractions", 0)),
        ("项抽取不完整", extraction.get("partial_extractions", 0)),
        ("个入选片段未执行抽取", unselected),
        ("项补抽未决", (outcome.get("prognostic_observations") or {}).get("unresolved_items", 0)),
    )
    details = "、".join(f"{count} {label}" for label, count in counts if count)
    return f"部分完成，{details}" if details else "仅完成部分提取，已有候选可单独核读"


def _paper(row):
    source = json.loads(row["source"])
    outcome = json.loads(row["outcome"])
    fallback = outcome.get("fulltext_fallback") or {}
    if fallback.get("fallback_status") == "input_too_long":
        reason = "全文超过分类模型的输入长度，提取尚未完成"
    elif outcome.get("effective_status") == "unresolved":
        reason = "分类未决，尚未完成提取"
    elif row["state"] == "partial":
        reason = _partial_reason(outcome)
    else:
        reason = "本次处理失败，可按批次查看工作流记录"
    pmid = row["pmid"]
    try:
        source_url = (
            f"/evidence/sources/papers/?material={UUID(str(row['material_id']))}"
        )
    except ValueError:
        source_url = (
            f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
            if re.fullmatch(r"[0-9]+", pmid)
            else ""
        )
    return {
        "pmid": pmid,
        "title": source.get("title") or pmid,
        "batch_id": row["batch_id"],
        "reason": reason,
        "passage_count": source.get("passages"),
        "source_url": source_url,
    }


@require_GET
def unprocessed_facts(request):
    page = request.GET.get("page", "1")
    if not re.fullmatch(r"[1-9][0-9]{0,6}", page):
        return JsonResponse({"detail": "页码无效"}, status=400)
    page = int(page)
    root = Path(
        getattr(settings, "KNOWLEDGE_PROCESSING_ROOT", "/app/knowledge-processing")
    )
    ledger = (root / "queue.sqlite3").resolve().as_uri() + "?mode=ro"
    # The bounded page and count use the worker's state index. No article
    # text, running process or Django production data is read by this view.
    states = "FROM papers WHERE state IN ('failed', 'partial')"
    try:
        with closing(sqlite3.connect(ledger, uri=True, timeout=0.4)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            total = db.execute("SELECT COUNT(*) " + states).fetchone()[0]
            rows = db.execute(
                "SELECT pmid, material_id, batch_id, state, source, outcome "
                + states
                + " ORDER BY updated DESC, id LIMIT ? OFFSET ?",
                (PAGE_SIZE, (page - 1) * PAGE_SIZE),
            )
            results = [_paper(row) for row in rows]
    except (sqlite3.Error, ValueError, TypeError):
        return JsonResponse(
            {"detail": "知识处理账本暂时无法读取，请稍后重试。"}, status=503
        )
    return JsonResponse(
        {
            "count": total,
            "next_page": page + 1 if page * PAGE_SIZE < total else None,
            "results": results,
        }
    )
