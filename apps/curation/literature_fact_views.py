"""Batch-scoped literature facts and independent, named desk-review decisions."""

import json
from collections import defaultdict

from django.db.models import Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.views.decorators.http import require_GET, require_POST

from apps.curation.knowledge_storage import digest
from apps.curation.knowledge_views import _response, article_data, public_json
from apps.curation.literature_fact_payloads import offline_payload
from apps.curation.literature_facts import group_facts
from apps.curation.models import (
    KnowledgeAnchor,
    KnowledgeCandidate,
    KnowledgeReview,
    MaterialVersion,
)

REVIEW_KIND = "fact_check"
REVIEW_POLICY = "literature-fact-review-v1"
DECISIONS = {"confirmed", "revised", "rejected"}


def _records(query):
    # import_candidates validates at most 200 candidates per immutable run.
    # Restrict all joins, text reads and review queries to the selected run.
    candidates = list(
        query.select_related("version__material")
        .order_by("group_id")
        .only(
            "id",
            "group_id",
            "source_run",
            "fact",
            "assessment",
            "content_sha256",
            "import_sha256",
            "human_status",
            "ai_status",
            "publication_status",
            "version__id",
            "version__sha256",
            "version__integrity_status",
            "version__source_url",
            "version__rights",
            "version__material__id",
            "version__material__title",
            "version__material__identifiers",
        )
    )
    sources = defaultdict(list)
    identities = defaultdict(dict)
    ids = [c.pk for c in candidates]
    versions = {c.pk: c.version_id for c in candidates}
    anchors = KnowledgeAnchor.objects.filter(candidate_id__in=ids).order_by()
    for a in (
        anchors.filter(purpose="evidence")
        .select_related("passage")
        .only(
            "candidate_id",
            "start",
            "end",
            "quote",
            "attributes",
            "passage__id",
            "passage__version_id",
            "passage__text",
            "passage__locator",
            "passage__ordinal",
        )
    ):
        p = a.passage
        if (
            p.version_id != versions[a.candidate_id]
            or not p.locator
            or not a.quote
            or p.text[a.start : a.end] != a.quote
        ):
            continue
        sources[a.candidate_id].append(
            {
                "alias": (a.attributes or {}).get("alias"),
                "passage_id": str(p.pk),
                "locator": p.locator,
                "ordinal": p.ordinal,
                "quote": a.quote,
                "text": p.text,
                "start": a.start,
                "end": a.end,
                "input_role": (a.attributes or {}).get("input_role"),
                "ancestor_tags": (a.attributes or {}).get("ancestor_tags", []),
            }
        )
    for cid, ref, kind, subtype, label in (
        anchors.exclude(entity_id=None)
        .values_list(
            "candidate_id",
            "entity_ref",
            "entity__kind",
            "entity__subtype",
            "entity__label",
        )
        .distinct()
    ):
        identities[cid][ref] = digest([kind, subtype, label])
    records = []
    for c in candidates:
        source = sources[c.pk] if c.version.integrity_status == "valid" else []
        article = article_data(c.version)
        records.append(
            {
                "id": str(c.pk),
                "group_id": c.group_id,
                "source_run": c.source_run,
                "article": article,
                "pmid": str(article["pmid"] or ""),
                "version_id": str(c.version_id),
                "fact": c.fact,
                "content_sha256": c.content_sha256,
                "import_sha256": c.import_sha256,
                "human_status": c.human_status,
                "ai_status": c.ai_status,
                "publication_status": c.publication_status,
                "assessment": c.assessment,
                "sources": source,
                "entity_identities": identities[c.pk],
                "anchors": [
                    {"attributes": s} for s in source if s["input_role"] == "anchor"
                ],
            }
        )
    return records


def _histories(groups):
    by_candidate = defaultdict(list)
    ids = [g["members"][0]["id"] for g in groups]
    reviews = (
        KnowledgeReview.objects.filter(candidate_id__in=ids, kind=REVIEW_KIND)
        .select_related("actor")
        .order_by("-created_at", "-id")
    )
    for review in reviews:
        by_candidate[str(review.candidate_id)].append(review)
    for group in groups:
        group["reviews"] = [
            r
            for r in by_candidate[group["members"][0]["id"]]
            if r.input_sha256 == group["key"]
        ]


def _review_data(r):
    return {
        "id": str(r.pk),
        "decision": r.decision,
        "reason": r.reason,
        "revision": r.result.get("revision", ""),
        "actor": r.actor.get_username() if r.actor_id else None,
        "created_at": r.created_at.isoformat(),
    }


def _data(group, *, detail=False):
    main = group["members"][0]
    latest = group["reviews"][0] if group["reviews"] else None
    data = {
        k: group[k]
        for k in (
            "statement",
            "tier",
            "source_locator",
            "same_passage_count",
            "observed_feature",
            "direction",
            "significance",
            "population",
            "treatment",
            "comparator",
            "conditions",
            "relation",
            "scope",
            "results",
        )
    }
    data.update(
        id=main["id"],
        group_id=main["group_id"],
        source_run=main["source_run"],
        article=main["article"],
        member_count=len(group["members"]),
        source_review_blocked=group["source_review_blocked"],
        review_status=latest.decision if latest else "pending",
        current_revision=(latest.result.get("revision") or None) if latest else None,
        latest_review=_review_data(latest) if latest else None,
    )
    if detail:
        compat = main["assessment"].get("compatibility")
        compat = compat if isinstance(compat, dict) else {}
        status = compat.get("status")
        reasons = {
            "offline_validated": "本次导出通过目标离线校验。",
            "not_representable": "本条事实超出当前目标数据结构的表达范围。",
            "pending_mapping": "分子条件、关系或实体仍有待适配的字段。",
            "ready_after_entity_sync": "目标实体尚待同步。",
            "preview_validated": "已验证隔离预览，尚未达到正式离线对接条件。",
        }
        data.update(
            payload_download_url=f"/api/v1/curation/knowledge/facts/{main['id']}/payload/"
            if offline_payload(group) is not None
            else None,
            members=[
                {
                    k: m[k]
                    for k in (
                        "id",
                        "group_id",
                        "ai_status",
                        "human_status",
                        "publication_status",
                    )
                }
                for m in group["members"]
            ],
            sources=[
                {
                    k: s[k]
                    for k in (
                        "passage_id",
                        "locator",
                        "quote",
                        "text",
                        "start",
                        "end",
                        "alias",
                    )
                }
                for s in group["sources"]
            ],
            target_reason=reasons.get(status, "未记录通过目标离线校验的结果。")
            if status != "offline_validated" or group["tier"] == "strict"
            else "离线验证缺少有效的合同校验记录。",
            target_issues=public_json(compat.get("issues") or []),
            reviews=[_review_data(r) for r in group["reviews"]],
            related=[
                {
                    "id": other["members"][0]["id"],
                    "group_id": other["members"][0]["group_id"],
                    "statement": other["statement"],
                    "population": other["population"],
                    "conditions": other["conditions"],
                    "results": other["results"],
                    "review_status": other["reviews"][0].decision
                    if other["reviews"]
                    else "pending",
                }
                for other in group["related"]
            ],
        )
    return data


def _for_candidate(pk):
    candidate = get_object_or_404(
        KnowledgeCandidate.objects.only("source_run", "version_id"), pk=pk
    )
    query = KnowledgeCandidate.objects.filter(
        source_run=candidate.source_run, version_id=candidate.version_id
    )
    groups = group_facts(_records(query))
    _histories(groups)
    for g in groups:
        if any(m["id"] == str(pk) for m in g["members"]):
            passage_id = g["sources"][0]["passage_id"]
            g["related"] = [
                other
                for other in groups
                if other is not g and other["sources"][0]["passage_id"] == passage_id
            ]
            return g
    raise Http404("没有可复核的原文事实")


@require_GET
def download_payload(request, pk):
    payload = offline_payload(_for_candidate(pk))
    if payload is None:
        return _response(
            {"error": "没有与此事实版本匹配的可下载离线载荷。"}, status=404
        )
    response = _response(payload)
    response["Content-Disposition"] = f'attachment; filename="tumor-api-{pk}.json"'
    return response


@require_GET
def facts(request, pk=None):
    if pk is not None:
        return _response(_data(_for_candidate(pk), detail=True))
    try:
        limit = int(request.GET.get("limit", "20"))
        offset = int(request.GET.get("offset", "0"))
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError
    except ValueError:
        return _response(
            {"error": "limit 须为 1–100，offset 须为非负整数。"}, status=400
        )
    tier = request.GET.get("tier", "broad")
    state = request.GET.get("review_status", "")
    pmid = request.GET.get("pmid", "").strip()
    if (
        tier not in {"broad", "strict"}
        or state not in DECISIONS | {"pending", ""}
        or (pmid and (not pmid.isdecimal() or len(pmid) > 12))
    ):
        return _response({"error": "知识层级、审核状态或 PMID 无效。"}, status=400)
    query = KnowledgeCandidate.objects.all()
    if pmid:
        # Imported articles may use either identifier key; candidate-side
        # subquery avoids scanning the much larger unprocessed paper catalog.
        versions = KnowledgeCandidate.objects.order_by().values("version_id").distinct()
        matching = MaterialVersion.objects.filter(id__in=versions).filter(
            Q(material__identifiers__pubmed__in=[pmid, int(pmid)])
            | Q(material__identifiers__pmid__in=[pmid, int(pmid)])
        )
        query = query.filter(version_id__in=matching.values("id"))
    runs = list(
        query.values("source_run")
        .annotate(last_import=Max("created_at"))
        .order_by("-last_import", "source_run")
        .values_list("source_run", flat=True)
    )
    selected = request.GET.get("source_run") or (runs[0] if runs else "")
    records = _records(query.filter(source_run=selected)) if selected in runs else []
    groups = group_facts(records)
    _histories(groups)
    summary = {
        "candidates": len(records),
        "broad": len(groups),
        "strict": sum(g["tier"] == "strict" for g in groups),
        "merged": sum(len(g["members"]) - 1 for g in groups),
    }
    filtered = [
        g
        for g in groups
        if (tier != "strict" or g["tier"] == "strict")
        and (
            not state
            or state == (g["reviews"][0].decision if g["reviews"] else "pending")
        )
    ]
    return _response(
        {
            "source_run": selected,
            "runs": runs,
            "summary": summary,
            "count": len(filtered),
            "limit": limit,
            "offset": offset,
            "results": [_data(g) for g in filtered[offset : offset + limit]],
        }
    )


@require_POST
def review(request, pk):
    if not request.user.is_authenticated:
        return _response({"error": "请先登录后审核。"}, status=401)
    if not request.user.has_perm("curation.change_evidence"):
        return _response({"error": "当前账号没有证据审核权限。"}, status=403)
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict) or "previous_review_id" not in body:
            raise ValueError
        decision = body.get("decision")
        reason = body.get("reason", "").strip()
        revision = body.get("revision", "").strip()
        previous = body["previous_review_id"]
        if (
            decision not in DECISIONS
            or max(len(reason), len(revision)) > 10000
            or (decision == "rejected" and not reason)
            or ((decision == "revised") != bool(revision))
            or (previous is not None and not isinstance(previous, str))
        ):
            raise ValueError
    except (ValueError, TypeError, AttributeError, UnicodeError):
        return _response(
            {"error": "请提交有效的审核决定。修订需填写修订文本，驳回需填写原因。"},
            status=400,
        )
    group = _for_candidate(pk)
    main = group["members"][0]
    if decision != "revised":
        predecessor = next((r for r in group["reviews"] if str(r.pk) == previous), None)
        revision = predecessor.result.get("revision", "") if predecessor else ""
    # One successor per immutable predecessor. The unique review key prevents
    # concurrent reviewers from silently overwriting each other on SQLite too.
    key = digest([REVIEW_POLICY, main["id"], group["key"], previous])
    defaults = {
        "candidate_id": main["id"],
        "kind": REVIEW_KIND,
        "actor": request.user,
        "decision": decision,
        "reason": reason,
        "result": {"revision": revision},
        "review_run": REVIEW_POLICY,
        "policy_version": REVIEW_POLICY,
        "input_sha256": group["key"],
        "input_snapshot": {
            "members": [m["id"] for m in group["members"]],
            "previous_review_id": previous,
        },
    }
    latest = group["reviews"][0] if group["reviews"] else None
    if previous != (str(latest.pk) if latest else None):
        saved = KnowledgeReview.objects.filter(review_key=key).first()
    else:
        saved, _ = KnowledgeReview.objects.get_or_create(
            review_key=key, defaults=defaults
        )
    if (
        saved is None
        or saved.actor_id != request.user.pk
        or saved.decision != decision
        or saved.reason != reason
        or saved.result != defaults["result"]
    ):
        return _response(
            {"error": "此事实已有新的审核记录，请刷新后再判断。"}, status=409
        )
    _histories([group])
    return _response(_data(group, detail=True))
