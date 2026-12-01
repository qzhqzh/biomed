"""Article-level independent reading. Model outputs stay outside the reader response."""

import json
import re
import sqlite3
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, OperationalError, transaction
from django.views.decorators.http import require_http_methods

from apps.curation.decision import digest
from apps.curation.knowledge_views import _response
from apps.curation.models import BlindReading


def read_pack(directory=None):
    directory = settings.BLIND_READING_DIR if directory is None else directory
    if not directory:
        return None
    root = Path(directory)
    cat = json.loads((root / "catalog.json").read_bytes())
    key = json.loads((root / "organizer.json").read_bytes())
    fields = ("pmid", "pmcid", "title", "version_id", "sha256")
    public = [{k: p[k] for k in fields} for p in key["papers"]]
    identity = digest(
        {"version": key["version"], "seed": key["seed"], "papers": key["papers"]}
    )
    if (
        cat["papers"] != public
        or key["study_id"] != identity
        or cat["study_id"] != identity
    ):
        raise ValueError("冻结清单不一致。")
    return root, cat, {p["pmid"]: p for p in key["papers"]}


def practice_summary(catalog):
    path = getattr(settings, "BLIND_READING_SIMULATION_REPORT", None)
    if not path or not getattr(settings, "BLIND_READING_PRACTICE", False):
        return None
    report = json.loads(Path(path).read_bytes())
    if (
        report["version"] != "blind-reading-simulation-v1"
        or report["simulated"] is not True
        or report["study_id"] != catalog["study_id"]
        or report["papers"] != len(catalog["papers"])
    ):
        raise ValueError("模拟回执与冻结样本不一致。")
    methods = report["method_counts"]
    sources = report["verified_locations_by_kind"]
    # Only aggregate counts may leave the organizer's report.
    counts = {
        "papers": report["papers"],
        "readings": report["simulated_reader_papers"],
        "full_text": methods.get("full_text", 0),
        "with_candidates": methods.get("workbench_candidates", 0),
        "without_candidates": methods.get("workbench_empty", 0),
        "passages": sources.get("passage", 0),
        "cells": sources.get("table", 0),
    }
    if (
        any(type(v) is not int or v < 0 for v in counts.values())
        or counts["readings"] != 2 * counts["papers"]
        or counts["full_text"] != counts["papers"]
        or counts["with_candidates"] + counts["without_candidates"] != counts["papers"]
    ):
        raise ValueError("模拟回执的核读计数不一致。")
    return counts


def bounded(value, limit):
    if not isinstance(value, str) or len(value) > limit:
        raise ValueError("核读字段无效或超出长度限制。")
    return value.strip()


def resolve_finding(row, locations):
    if not isinstance(row, dict):
        raise TypeError("发现格式无效。")
    kind = row.get("kind")
    relation = row.get("relation", "unspecified")
    if relation not in {
        "unspecified",
        "prognostic",
        "toxicity",
        "diagnostic",
        "treatment_outcome",
        "mechanism",
        "other",
    }:
        raise ValueError("无效的证据类型。")
    statement = bounded(row.get("statement"), 2000)
    quote = bounded(row.get("quote"), 4000)
    locator = bounded(row.get("locator", ""), 250)
    if not statement or not quote or kind not in {"passage", "table", "other"}:
        raise ValueError("每项发现须有陈述、英文原文或原表数值及来源类型。")
    if kind == "other":
        if not locator:
            raise ValueError("请注明图、附件或其他原始位置。")
        return {
            "kind": kind,
            "relation": relation,
            "statement": statement,
            "quote": quote,
            "locator": locator,
            "source_check": "pending",
        }
    pattern = re.compile(r"\s+".join(re.escape(token) for token in quote.split()))
    matches = [
        (p, m)
        for p in locations
        if p["kind"] == kind
        and (not locator or p["locator"] == locator)
        and (kind != "table" or " ".join(p["text"].split()) == " ".join(quote.split()))
        for m in pattern.finditer(p["text"])
    ]
    if not matches:
        raise ValueError(
            "未在冻结版本找到这段原文。请核对引文，或选“其他位置，待定位”并注明出处。"
        )
    if len(matches) > 1:
        options = list(dict.fromkeys(p["locator"] for p, _ in matches))
        raise ValueError(
            "引文有多个位置，请填写定位符或延长引文：" + "、".join(options[:12])
        )
    p, m = matches[0]
    return {
        "kind": kind,
        "relation": relation,
        "statement": statement,
        "quote": m.group(),
        "locator": p["locator"],
        "start": m.start(),
        "end": m.end(),
        "source_check": "verified",
        "passage_id": p.get("passage_id"),
    }


# Legacy submissions only recorded whether model results had been seen.
READING_METHODS = {
    "full_text": False,
    "workbench_empty": False,
    "workbench_candidates": True,
    "prior_exposure": True,
}


def prepare_reading(body, root, paper):
    if body.get("finished") is not True or type(body.get("seen_model")) is not bool:
        raise ValueError("请确认已核读正文及结果表，并说明是否看过模型答案。")
    method = body.get("reading_method")
    if "reading_method" in body and (
        not isinstance(method, str)
        or method not in READING_METHODS
        or READING_METHODS[method] != body["seen_model"]
    ):
        raise ValueError("核读方式与模型结果查看记录不一致。")
    rows = body.get("findings")
    if (
        not isinstance(rows, list)
        or len(rows) > 200
        or (not rows and body.get("explicit_zero") is not True)
    ):
        raise ValueError("请记录独立发现，或明确确认本文在本次范围内没有发现。")
    if rows and body.get("explicit_zero"):
        raise ValueError("已填写发现，不能同时勾选零发现。")
    seconds = body.get("seconds")
    if seconds is not None and (type(seconds) is not int or not 1 <= seconds <= 604800):
        raise ValueError("阅读用时须为有效的正整数秒。")
    proof = json.loads((root / (paper["pmid"] + ".json")).read_bytes())
    if (
        digest(proof) != paper["proof_sha256"]
        or proof["sha256"] != paper["sha256"]
        or proof["version_id"] != paper["version_id"]
    ):
        raise ValueError("冻结原文指纹不一致。")
    findings = [resolve_finding(row, proof["locations"]) for row in rows]
    if len({digest(f) for f in findings}) != len(findings):
        raise ValueError("有重复提交的同一发现。")
    return {
        "practice": bool(getattr(settings, "BLIND_READING_PRACTICE", False)),
        **({"reading_method": method} if method else {}),
        "source_sha256": paper["sha256"],
        "version_id": paper["version_id"],
        "seen_model": body["seen_model"],
        "seconds": seconds,
        "findings": findings,
        "explicit_zero": not findings,
    }


@require_http_methods(["GET", "POST"])
def reading(request):
    if not request.user.is_authenticated:
        return _response({"error": "请先登录。"}, status=401)
    if not request.user.has_perm("curation.change_evidence"):
        return _response({"error": "当前账号没有证据核读权限。"}, status=403)
    try:
        pack = read_pack()
    except (OSError, ValueError, KeyError):
        return _response({"error": "无法核对本次盲评清单。"}, status=503)
    if not pack:
        return (
            _response({"configured": False, "papers": []})
            if request.method == "GET"
            else _response({"error": "尚未配置盲评。"}, status=409)
        )
    root, cat, key = pack
    history = BlindReading.objects.filter(study=cat["study_id"], actor=request.user)
    if request.method == "GET":
        try:
            simulation = practice_summary(cat)
        except (TypeError, OSError, ValueError, KeyError):
            return _response({"error": "无法核对练习报告与本次样本。"}, status=503)
        current = {}
        for review in history.order_by("pmid", "-revision"):
            if review.pmid not in current:
                current[review.pmid] = {
                    "revision": review.revision,
                    "outcome": review.outcome,
                }
        return _response(
            {
                "configured": True,
                "practice": getattr(settings, "BLIND_READING_PRACTICE", False),
                **cat,
                **({"simulation": simulation} if simulation else {}),
                "readings": current,
            }
        )
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict) or body.get("study_id") != cat["study_id"]:
            raise ValueError("盲评版本不一致。")
        paper = key.get(str(body.get("pmid")))
        if not paper:
            raise ValueError("文献不在本次盲评范围。")
        previous = body.get("previous_revision")
        if type(previous) is not int or previous < 0:
            raise ValueError("缺少核读版本。")
        event_id = UUID(str(body.get("request_id")))
        fingerprint = digest(body)
        with transaction.atomic():
            existing = history.filter(pk=event_id).first()
            if existing and existing.request_hash == fingerprint:
                return _response(
                    {"revision": existing.revision, "outcome": existing.outcome}
                )
            last = history.filter(pmid=paper["pmid"]).order_by("-revision").first()
            if existing or (last.revision if last else 0) != previous:
                return _response({"error": "核读已更新，请刷新。"}, status=409)
            result = prepare_reading(body, root, paper)
            if last and last.outcome.get("practice") and not result["practice"]:
                raise ValueError("练习记录不能转为正式核读。")
            if last and last.outcome.get("reading_method"):
                previous_method = last.outcome["reading_method"]
                if "reading_method" not in result:
                    raise ValueError("更新核读时须保留核读方式。")
                if (
                    previous_method != "full_text"
                    and result["reading_method"] == "full_text"
                ):
                    raise ValueError("已使用工作台或接触模型结果，无法改为独立核读。")
                if (
                    previous_method == "prior_exposure"
                    and result["reading_method"] != "prior_exposure"
                ):
                    raise ValueError("须保留先前接触模型结果的记录。")
            if last and last.outcome["seen_model"] and not result["seen_model"]:
                raise ValueError("已经参考过模型答案的核读须保留该标记。")
            record = BlindReading.objects.create(
                pk=event_id,
                study=cat["study_id"],
                actor=request.user,
                pmid=paper["pmid"],
                revision=previous + 1,
                request_hash=fingerprint,
                outcome=result,
            )
            return _response(
                {"revision": record.revision, "outcome": result}, status=201
            )
    except OperationalError as exc:
        code = getattr(exc.__cause__, "sqlite_errorcode", 0) or 0
        if code & 0xFF not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
            raise
        return _response({"error": "本页有同时提交，请刷新后重试。"}, status=409)
    except IntegrityError:
        return _response({"error": "核读提交冲突，请刷新。"}, status=409)
    except (ValueError, TypeError, KeyError, UnicodeError) as exc:
        return _response({"error": str(exc)}, status=400)
    except OSError:
        return _response({"error": "冻结原文暂不可读，请稍后重试。"}, status=503)
