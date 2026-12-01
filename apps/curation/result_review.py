"""Verified review queue for quantitative result sentences skipped by archived screening."""

import json
import re
import sqlite3
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.views.decorators.http import require_http_methods

from apps.curation.blind_reading import read_pack
from apps.curation.decision import digest
from apps.curation.knowledge_views import _response
from apps.curation.models import ResultReview

RULE = "english-results-sentence-v1"
LIST_FIELDS = (
    "key",
    "pmid",
    "pmcid",
    "title",
    "quote",
    "locator",
    "zero_candidates",
    "explicit_null_wording",
)
HISTORY_FIELDS = ("decision", "statement", "note", "revision", "reviewed_at")


def source_items(study_dir, paper, article):
    pmid = paper["pmid"]
    if not re.fullmatch(r"[1-9]\d{0,9}", pmid) or (
        article["pmcid"],
        article["batch"],
        article["version_id"],
        article["source_sha256"],
        article["stratum"],
    ) != (
        paper["pmcid"],
        paper["batch"],
        paper["version_id"],
        paper["sha256"],
        paper["stratum"],
    ):
        raise ValueError("Frozen article identity mismatch")
    if paper["stratum"] not in {
        "zero_candidates",
        "complete_with_candidates",
        "partial",
    }:
        return
    proof = json.loads((study_dir / (pmid + ".json")).read_bytes())
    if (proof["version_id"], proof["sha256"], digest(proof)) != (
        paper["version_id"],
        paper["sha256"],
        paper["proof_sha256"],
    ):
        raise ValueError("Frozen source version mismatch")
    locations = {}
    for loc in proof["locations"]:
        if loc["kind"] == "passage":
            pid = UUID(loc["passage_id"]).hex
            if pid in locations:
                raise ValueError("Duplicate passage in frozen source")
            locations[pid] = loc

    for f in article["findings"]:
        if f["stage"] != "source_not_selected":
            continue
        if (
            f["screening"] != "not_selected"
            or f["overlapping_candidate_ids"] != []
            or f["source_check"] != "verified"
            or f["kind"] != "passage"
        ):
            raise ValueError("Inconsistent screening or source status")
        pid = UUID(f["passage_id"]).hex
        loc = locations[pid]
        paragraph = loc["text"]
        start, end = f["start"], f["end"]
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start < end <= len(paragraph)
            or paragraph[start:end] != f["quote"]
            or f["locator"] != loc["locator"]
            or type(f["explicit_null_wording"]) is not bool
        ):
            raise ValueError("Source span mismatch")
        source = {
            "rule": RULE,
            "pmid": pmid,
            "pmcid": paper["pmcid"],
            "title": paper["title"],
            "version_id": paper["version_id"],
            "source_sha256": paper["sha256"],
            "batch": paper["batch"],
            "passage_id": pid,
            "locator": loc["locator"],
            "start": start,
            "end": end,
            "quote": f["quote"],
            "paragraph_sha256": sha256(paragraph.encode()).hexdigest(),
            "stage": f["stage"],
            "zero_candidates": paper["stratum"] == "zero_candidates",
            "explicit_null_wording": f["explicit_null_wording"],
            "rights": paper["rights"],
        }
        yield {**source, "key": digest(source), "paragraph": paragraph}


def load_queue(root):
    """Read the frozen source and historical screening report, without production DB access."""
    root = Path(root)
    study_dir, catalog, papers = read_pack(root / "study")
    report = json.loads((root / "audit" / "quantitative-results-v1.json").read_bytes())
    if (
        catalog["version"] != "blind-finding-study-v1"
        or report["schema"] != RULE
        or report["study_id"] != catalog["study_id"]
        or report["source"] != "deterministic_rule_simulation"
        or report["human_gold"] is not False
    ):
        raise ValueError("Unsupported or mismatched study and rule versions")
    articles = {p["pmid"]: p for p in report["articles"]}
    if (
        len(papers) != len(catalog["papers"])
        or len(articles) != len(report["articles"])
        or articles.keys() != papers.keys()
    ):
        raise ValueError("Mismatched paper lists")
    items = {}
    for pmid, p in papers.items():
        for item in source_items(study_dir, p, articles[pmid]):
            if item["key"] in items:
                raise ValueError("Duplicate source span")
            items[item["key"]] = item
    return catalog["study_id"], items


def detail_payload(study, practice, item, reviews):
    history = [
        {
            **{name: getattr(row, name) for name in HISTORY_FIELDS},
            "statements": row.reviewed_statements,
        }
        for row in reviews.order_by("-revision").only(*HISTORY_FIELDS, "statements")
    ]
    latest = (
        history[0]
        if history
        else {
            "decision": None,
            "revision": 0,
            "statement": "",
            "statements": [],
            "note": "",
        }
    )
    return {
        "study_id": study,
        "rule": RULE,
        "practice": practice,
        "item": {**item, **latest},
        "history": history,
    }


def review_values(body):
    choice = body.get("decision")
    if choice not in ("retain", "dismiss", "defer"):
        raise ValueError("请选择保留、排除或待定。")
    legacy, note = body.get("statement", ""), body.get("note", "")
    if (
        not isinstance(note, str)
        or len(note) > 1000
        or not isinstance(legacy, str)
        or len(legacy) > 2000
    ):
        raise ValueError("陈述或备注无效，每项陈述最多 2000 字，备注最多 1000 字。")
    statements = body.get("statements", [legacy] if legacy.strip() else [])
    if (
        not isinstance(statements, list)
        or len(statements) > 20
        or any(
            not isinstance(v, str) or not v.strip() or len(v) > 2000 for v in statements
        )
    ):
        raise ValueError("每项发现须填写独立陈述，最多 20 项，每项最多 2000 字。")
    statements = [v.strip() for v in statements]
    if len({" ".join(v.split()) for v in statements}) != len(statements):
        raise ValueError("同一条来源下的发现不能重复。")
    first = statements[0] if statements else ""
    if "statements" in body and "statement" in body and legacy.strip() != first:
        raise ValueError("单条陈述字段与第一项发现不一致。")
    if choice == "retain" and not statements:
        raise ValueError("保留观察时请填写核实后的发现。")
    return {
        "decision": choice,
        "statement": first,
        "statements": statements,
        "note": note.strip(),
    }


@require_http_methods(["GET", "POST"])
def result_review(request, key=None):
    if not request.user.is_authenticated:
        return _response({"error": "请先登录。"}, status=401)
    if not request.user.has_perm("curation.change_resultreview"):
        return _response({"error": "当前账号没有结果句复核权限。"}, status=403)
    root = getattr(settings, "RESULT_REVIEW_DIR", None)
    if not root:
        if key is None and request.method == "GET":
            return _response({"configured": False, "items": []})
        return _response({"error": "尚未配置结果句复核。"}, status=409)
    try:
        study, items = load_queue(root)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return _response({"error": "无法核对结果句清单与冻结原文。"}, status=503)
    practice = bool(getattr(settings, "BLIND_READING_PRACTICE", False))
    reviews = ResultReview.objects.filter(
        study=study, practice=practice, actor=request.user
    )
    if key is None:
        if request.method != "GET":
            return _response({"error": "请选择要复核的结果句。"}, status=405)
        latest = {}
        for value in reviews.order_by("key", "-revision").values(
            "key", "revision", "decision"
        ):
            latest.setdefault(value["key"], value)
        rows = [
            {
                **{field: row[field] for field in LIST_FIELDS},
                **latest.get(row["key"], {"decision": None, "revision": 0}),
            }
            for row in items.values()
        ]
        rows.sort(
            key=lambda row: (not row["zero_candidates"], row["pmid"], row["locator"])
        )
        return _response(
            {
                "configured": True,
                "practice": practice,
                "study_id": study,
                "rule": RULE,
                "items": rows,
                "has_table_queue": (
                    Path(root) / "audit" / "table-opportunities-v1.json"
                ).is_file(),
            }
        )
    item = items.get(key)
    if item is None:
        return _response({"error": "此结果句不在当前冻结清单。"}, status=404)
    reviews = reviews.filter(key=key)
    if request.method == "GET":
        return _response(detail_payload(study, practice, item, reviews))
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict) or body.get("study_id") != study:
            raise ValueError("核读版本不一致，请刷新。")
        if "practice" in body and body["practice"] is not practice:
            raise ValueError("练习与正式核读环境已切换，请刷新。")
        previous = body.get("previous_revision")
        if type(previous) is not int or previous < 0:
            raise ValueError("缺少有效的核读修订版本。")
        event_id = UUID(str(body.get("request_id")))
        outcome = review_values(body)
        # Keep retry identities compatible with previously accepted single-statement requests.
        identity = dict(outcome)
        if len(identity["statements"]) <= 1:
            del identity["statements"]
        fingerprint = digest([study, key, practice, previous, identity])
        with transaction.atomic():
            prior = ResultReview.objects.filter(pk=event_id).first()
            if prior:
                if (
                    prior.actor_id != request.user.pk
                    or prior.request_hash != fingerprint
                ):
                    return _response({"error": "此请求编号已经使用。"}, status=409)
                return _response(detail_payload(study, practice, item, reviews))
            last = (
                reviews.order_by("-revision").values_list("revision", flat=True).first()
                or 0
            )
            if previous != last:
                return _response({"error": "核读记录已更新，请刷新重试。"}, status=409)
            ResultReview.objects.create(
                pk=event_id,
                study=study,
                key=key,
                practice=practice,
                actor=request.user,
                revision=previous + 1,
                request_hash=fingerprint,
                source={k: v for k, v in item.items() if k not in {"key", "paragraph"}},
                **outcome,
            )
            return _response(detail_payload(study, practice, item, reviews), status=201)
    except (ValueError, TypeError, UnicodeError, RecursionError) as error:
        return _response({"error": str(error)}, status=400)
    except IntegrityError:
        return _response({"error": "有同时提交的核读，请刷新重试。"}, status=409)
    except OperationalError as error:
        code = getattr(error.__cause__, "sqlite_errorcode", 0) or 0
        if code & 0xFF not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise
        return _response({"error": "有同时提交的核读，请刷新重试。"}, status=409)
