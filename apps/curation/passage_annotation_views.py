"""Passage review is separate from AI publication, candidate acceptance and target export."""

import json
import sqlite3

from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Exists, OuterRef, Prefetch
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET, require_http_methods

from apps.curation.knowledge_storage import digest
from apps.curation.knowledge_views import _response, article_data
from apps.curation.models import (
    KnowledgeCandidate,
    MaterialVersion,
    Passage,
    PassageAnnotation,
)
from apps.curation.passage_annotations import (
    project,
    source_identity,
    task_references,
    uuid_string,
    validate_label,
)

CONFLICT = "此段的来源版本或人工标注已变化，请刷新后重新核对。"


def _events():
    return PassageAnnotation.objects.select_related("actor").order_by("sequence")


def _snapshot(passage):
    return project(passage, _events().filter(passage=passage))


def _error(message, status):
    return _response({"error": message}, status=status)


def _write(request, pk):
    if not request.user.is_authenticated:
        return _error("请先登录后核读。", 401)
    if not request.user.has_perm("curation.change_evidence"):
        return _error("当前账号没有证据核读权限。", 403)
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict) or "previous_revision" not in body:
            raise ValueError("请提交有效标注及前一版本。")
        event_id = uuid_string(body.get("request_id"))
        version_id = uuid_string(body.get("version_id"))
        previous = body["previous_revision"]
        if previous is not None:
            previous = uuid_string(previous)
        fingerprint = digest(body)
        with transaction.atomic():
            # SQLite uses BEGIN IMMEDIATE; lock only this passage on row-locking databases.
            passage = get_object_or_404(
                Passage.objects.select_for_update().select_related("version"),
                pk=pk,
                version__integrity_status="valid",
            )
            source = source_identity(passage)
            if (
                version_id != source["version_id"]
                or body.get("passage_sha256") != source["passage_sha256"]
            ):
                return _error(CONFLICT, 409)
            snapshot = _snapshot(passage)
            existing = PassageAnnotation.objects.filter(pk=event_id).first()
            if existing is not None:
                if (
                    existing.passage_id == pk
                    and existing.actor_id == request.user.pk
                    and existing.request_sha256 == fingerprint
                ):
                    return _response(snapshot)
                return _error("此请求编号已被不同的标注使用。", 409)
            if previous != snapshot["revision"]:
                return _error(CONFLICT, 409)
            kind, label, candidate_id = validate_label(body, passage, snapshot)
            if (
                candidate_id
                and not KnowledgeCandidate.objects.filter(
                    pk=candidate_id, version_id=passage.version_id
                ).exists()
            ):
                raise ValueError("关联的候选必须来自同一原文版本。")
            PassageAnnotation.objects.create(
                id=event_id,
                passage=passage,
                sequence=len(snapshot["history"]) + 1,
                candidate_id=candidate_id,
                actor=request.user,
                kind=kind,
                source=source,
                label=label,
                request_sha256=fingerprint,
            )
            return _response(_snapshot(passage), status=201)
    except (ValueError, TypeError, UnicodeError, RecursionError) as exc:
        return _error(
            str(exc) if isinstance(exc, ValueError) else "标注格式无效。", 400
        )
    except IntegrityError:
        return _error(CONFLICT, 409)
    except OperationalError as exc:
        # Shared-cache SQLite can reject a simultaneous writer before its normal busy timeout.
        code = getattr(exc.__cause__, "sqlite_errorcode", 0) or 0
        if code & 0xFF not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise
        return _error("此段正在保存其他核读，请刷新后重试。", 409)


@require_http_methods(["GET", "POST"])
def annotations(request, pk):
    if request.method == "POST":
        return _write(request, pk)
    passage = get_object_or_404(
        Passage.objects.select_related("version"),
        pk=pk,
        version__integrity_status="valid",
    )
    return _response(_snapshot(passage))


def _version_page(request, pk, *, references):
    version = get_object_or_404(
        MaterialVersion.objects.select_related("material"),
        pk=pk,
        integrity_status="valid",
    )
    try:
        limit = int(request.GET.get("limit", 20))
        offset = int(request.GET.get("offset", 0))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError
    except ValueError:
        return _error("limit 须为 1–100，offset 须为非负整数。", 400)
    passages = Passage.objects.filter(version=version).order_by(
        "ordinal", "parser_version", "id"
    )
    if references:
        passages = passages.filter(
            Exists(PassageAnnotation.objects.filter(passage=OuterRef("pk")))
        )
        passages = passages.prefetch_related(
            Prefetch(
                "human_annotations", queryset=_events(), to_attr="annotation_events"
            )
        )
    total = passages.count()
    items = list(passages[offset : offset + limit])
    if references:
        results = []
        for passage in items:
            passage.version = version
            results.append(task_references(project(passage, passage.annotation_events)))
    else:
        results = [
            {
                "id": str(p.pk),
                "ordinal": p.ordinal,
                "locator": p.locator,
                "parser_version": p.parser_version,
                "text": p.text,
            }
            for p in items
        ]
    data = {
        "article": article_data(version),
        "count": total,
        "limit": limit,
        "offset": offset,
        "results": results,
    }
    if references:
        # Count denotes pages with an audit history, even when all labels were retracted.
        data["schema_version"] = "human-passage-references-v1"
    return _response(data)


@require_GET
def version_passages(request, pk):
    return _version_page(request, pk, references=False)


@require_GET
def version_references(request, pk):
    return _version_page(request, pk, references=True)
