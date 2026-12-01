"""Read-only audit of one frozen candidate run against its source paragraphs."""

import re
import unicodedata
import uuid
from collections import Counter, defaultdict

from apps.curation.decision import digest as snapshot_digest
from apps.curation.finding_restatements import (
    OUTCOMES,
    RULE_VERSION,
    cross_passage_suggestions,
)
from apps.curation.knowledge_eligibility import assess_record
from apps.curation.knowledge_storage import NAMESPACE, SCHEMA, digest
from apps.curation.knowledge_target_readiness import target_readiness
from apps.curation.literature_facts import fact_projection

VERSION = "biomed.finding-audit.v1"
SENTENCE_BREAK = re.compile(r'(?<=[.!?])\s+(?=[A-Z“"])')
NUMBER = re.compile(
    r"(?:[<>≤≥]\s*)?(?:(?<![\d%])[−-])?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?(?:\s*%)?"
)
WORDS = re.compile(r"[^\W_]+")
STAGES = {
    "not_extracted": "未提取出事实",
    "extraction_incomplete": "已提取，结构或出处不完整",
    "outside_target": "当前目标体系外",
    "entity_resolution": "待实体归一或同步",
    "needs_validation": "待核实范围、映射或适配",
    "offline_validated": "已离线通过",
    "unknown": "缺少判定依据",
}
KNOWN_COMPATIBILITY = {
    "not_representable",
    "offline_validated",
    "ready_after_entity_sync",
    "preview_validated",
    "pending_mapping",
    "invalid_source",
    "invalid_payload",
}
IDENTITY_ISSUES = {
    "target_identity_pending",
    "target_identity_missing",
    "local_identity_target_missing",
    "target_class_identity_missing",
    "target_addition_request",
    "target_entity_sync_failed",
}
CONTEXT_FIELDS = (
    "population",
    "comparator",
    "treatment",
    "conditions",
    "observed_feature",
    "direction",
    "significance",
)


def _numbers(text):
    return tuple("".join(n.split()).replace("−", "-") for n in NUMBER.findall(text))


def _words(text):
    return tuple(WORDS.findall(unicodedata.normalize("NFKC", text).casefold()))


def _sentence_match(source, measure, values):
    # Conservative: a unique original sentence must contain both the named
    # endpoint and the ordered result values. Repeated generic p/CI levels alone
    # cannot distinguish results. Skip ambiguous or qualitative findings here.
    if not any(word.isalpha() and len(word) >= 3 for word in measure):
        return None
    if len({v.rstrip("%") for v in values} - {"0", "1", "90", "95", "99"}) < 2:
        return None
    quote = source["quote"]
    start = 0
    hits = []
    for end, following in [
        (m.start(), m.end()) for m in SENTENCE_BREAK.finditer(quote)
    ] + [(len(quote), len(quote))]:
        sentence = quote[start:end]
        source_values = iter(_numbers(sentence))
        if set(measure) <= set(_words(sentence)) and all(
            v in source_values for v in values
        ):
            hits.append((source["start"] + start, source["start"] + end))
        start = following
    return hits[0] if len(hits) == 1 else None


def _compare_key(source_run, article, fact, sources):
    # Suggestions concern an entire candidate. A multi-result candidate must
    # never be presented as a repeat merely because one of its endpoints overlaps.
    results = fact.get("results")
    if not isinstance(results, list) or len(results) != 1 or not fact.get("scope"):
        return None
    r = results[0]
    if not isinstance(r, dict) or not all(
        isinstance(r.get(k), str) and r[k].strip()
        for k in ("value", "group", "measure")
    ):
        return None
    matching = [s for s in sources if s.get("alias") == r.get("passage")]
    if len(matching) != 1:
        return None
    source = matching[0]
    measure, values = _words(r["measure"]), _numbers(r["value"])
    span = _sentence_match(source, measure, values)
    if not span:
        return None
    return {
        "source_run": source_run,
        "version_id": article["version_id"],
        "passage_id": source["passage_id"],
        "locator": source["locator"],
        "start": span[0],
        "end": span[1],
        "scope": fact["scope"],
        "relation": fact.get("relation"),
        "direction": fact.get("direction"),
        "significance": fact.get("significance"),
        "measure": list(measure),
        "result_numbers": list(values),
    }


def _route(raw, projection):
    assessment = raw["assessment"]
    fact = raw["fact"]
    # Some legacy imports preserved a structured model response as the relation.
    check = (
        raw
        if isinstance(fact.get("relation"), (str, type(None)))
        else {**raw, "fact": {**fact, "relation": str(fact["relation"])}}
    )
    structure = assess_record(check)
    compat = assessment.get("compatibility") or {}
    validation = compat.get("contract_validation") or {}
    compatibility_status = compat.get("status")
    issues = [
        i["code"]
        for i in compat.get("issues", [])
        if isinstance(i, dict) and isinstance(i.get("code"), str)
    ]
    reasons = set(issues)
    for field in ("errors", "unresolved"):
        reasons.update(
            i["code"]
            for i in validation.get(field, [])
            if isinstance(i, dict) and isinstance(i.get("code"), str)
        )
    reasons.update(structure["reasons"])
    ready = target_readiness(check)
    recorded_execution = assessment.get("execution") or {}
    reasons.update(
        i for i in recorded_execution.get("issues", []) if isinstance(i, str)
    )
    reasons.add(ready["reason_code"])
    if not fact:
        stage = "not_extracted"
    elif (
        not projection
        or structure["status"] != "eligible"
        or compatibility_status == "invalid_source"
    ):
        stage = "extraction_incomplete"
    elif compatibility_status not in KNOWN_COMPATIBILITY:
        stage = "unknown"
    elif (
        compatibility_status == "offline_validated"
        and projection["tier"] == "strict"
        and recorded_execution.get("status") == "complete"
    ):
        stage = "offline_validated"
    elif compatibility_status == "offline_validated":
        stage = "unknown"
        reasons.add("inconsistent_offline_validation")
    elif ready["status"] == "outside_target":
        stage = "outside_target"
    elif ready["status"] == "entity_sync" or (
        issues
        and set(issues) <= IDENTITY_ISSUES
        and not validation.get("errors")
        and not validation.get("unresolved")
    ):
        stage = "entity_resolution"
    elif compatibility_status in {
        "pending_mapping",
        "invalid_payload",
        "preview_validated",
    }:
        stage = "needs_validation"
    else:
        stage = "unknown"
    return {
        "stage": stage,
        "stage_label": STAGES[stage],
        "reason_codes": sorted(reasons),
        "compatibility_status": compatibility_status,
        "target_issues": [
            {k: i[k] for k in ("code", "path") if k in i}
            for i in compat.get("issues", [])
            if isinstance(i, dict) and "code" in i
        ],
        "structural_status": structure["status"],
        "execution_status": recorded_execution.get("status"),
        "readiness": ready,
    }


def _source_rows(raw, passages):
    rows = []
    for a in raw.get("anchors", []):
        if a.get("purpose") != "evidence":
            continue
        p = passages.get(str(uuid.UUID(a["passage_id"])))
        start, end, quote = a["start"], a["end"], a["quote"]
        if (
            p is None
            or a["parser_version"] != p["parser_version"]
            or a["locator"] != p["locator"]
            or type(start) is not int
            or type(end) is not int
            or not 0 <= start < end <= len(p["text"])
            or p["text"][start:end] != quote
        ):
            raise ValueError(f"Invalid frozen source span in {raw['group_id']}")
        attributes = a.get("attributes") or {}
        rows.append(
            {
                "alias": attributes.get("alias"),
                "passage_id": str(uuid.UUID(p["id"])),
                "locator": p["locator"],
                "ordinal": p["ordinal"],
                "quote": quote,
                "start": start,
                "end": end,
                "input_role": attributes.get("input_role"),
                "ancestor_tags": attributes.get("ancestor_tags", []),
            }
        )
    return rows


def _cross_context(fact, identities, sources, result):
    # Keep all structured qualifiers, including legacy/custom timepoints and
    # secondary evidence. Entity references are assigned per extraction group.
    context = {k: v for k, v in fact.items() if k not in {"evidence", "results"}}
    ids = context.get("entity_ids")
    if isinstance(ids, list) and all(isinstance(ref, str) for ref in ids):
        context["entity_ids"] = sorted(identities.get(ref, ref) for ref in ids)
    roles = context.get("entity_roles")
    if isinstance(roles, dict):
        context["entity_roles"] = sorted(
            (identities.get(ref, ref), digest(values)) for ref, values in roles.items()
        )
    extra = {
        k: v
        for k, v in result.items()
        if k not in {"group", "measure", "value", "passage"}
    }
    support = sorted(
        (s["passage_id"], s["start"], s["end"])
        for s in sources
        if s["alias"] != result["passage"]
    )
    return digest([context, extra, support])


def _make_record(source_run, article, raw, passages):
    if (
        str(uuid.UUID(raw["version_id"])) != article["version_id"]
        or raw["source_sha256"] != article["source_sha256"]
        or raw["article"].get("source_sha256", raw["source_sha256"])
        != article["source_sha256"]
        or str(uuid.UUID(raw["article"].get("version_id", raw["version_id"])))
        != article["version_id"]
    ):
        raise ValueError(f"Source version mismatch for {raw['group_id']}")
    sources = _source_rows(raw, passages)
    identities = {
        e["ref"]: digest([e["kind"], e.get("subtype", ""), e["label"]])
        for e in raw.get("entities", [])
    }
    fact = raw["fact"]
    checked = {
        **raw,
        "sources": sources,
        "entity_identities": identities,
        "version_id": article["version_id"],
    }
    projection = fact_projection(checked)
    group_id = raw["group_id"]
    cited = [
        s for s in sources if not fact.get("evidence") or s["alias"] in fact["evidence"]
    ]
    result_aliases = {
        r["passage"]
        for r in (fact.get("results") or [])
        if isinstance(r, dict) and isinstance(r.get("passage"), str)
    }
    record = {
        "group_id": group_id,
        "candidate_id": str(
            uuid.uuid5(NAMESPACE, f"candidate:{source_run}:{group_id}")
        ),
        "tier": projection["tier"] if projection else None,
        **_route(raw, projection),
        "relation": fact.get("relation"),
        "statement": projection["statement"] if projection else None,
        "context": {k: fact.get(k) for k in CONTEXT_FIELDS},
        "results": fact.get("results") or [],
        "scope": fact.get("scope"),
        "evidence_refs": [
            {k: s[k] for k in ("alias", "passage_id", "locator", "start", "end")}
            for s in cited
        ],
        "result_refs": [
            {k: s[k] for k in ("alias", "passage_id", "locator", "start", "end")}
            for s in cited
            if s["alias"] in result_aliases
        ],
    }
    key = _compare_key(source_run, article, fact, cited) if projection else None
    if key:
        record["cross_passage_context_sha256"] = _cross_context(
            fact, identities, cited, fact["results"][0]
        )
    return record, key


def _suggestions(groups):
    outputs = []
    for key, members in groups.values():
        if len(members) < 2:
            continue
        members.sort(key=lambda m: m["group_id"])
        contexts = [
            {
                **m["context"],
                "result_group": m["results"][0]["group"],
                "reported_value": m["results"][0]["value"],
                "statement": m["statement"],
            }
            for m in members
        ]
        differences = [
            f for f in contexts[0] if len({digest(c[f]) for c in contexts}) > 1
        ]
        outputs.append(
            {
                "suggestion_id": digest(key),
                "member_ids": [m["group_id"] for m in members],
                "source_match": key,
                "differences": differences,
                "status": "context_differs" if differences else "review_suggested",
            }
        )
    return sorted(outputs, key=lambda s: s["member_ids"])


def _summary(records, suggestions, cross):
    return {
        "records": len(records),
        "tier_counts": dict(
            sorted(Counter(r["tier"] or "not_in_tiers" for r in records).items())
        ),
        "stage_counts": dict(sorted(Counter(r["stage"] for r in records).items())),
        "suggestion_groups": len(suggestions),
        "cross_passage_counts": {
            kind: sum(link["kind"] == kind for link in cross) for kind in OUTCOMES
        },
        "cross_passage_candidate_pairs": sum(
            len(link["candidate_pairs"]) for link in cross
        ),
        "suggested_records": sum(len(s["member_ids"]) for s in suggestions),
    }


def audit_bundle(bundle, snapshot, pmids=()):
    frozen = snapshot["snapshot"]
    if (
        snapshot_digest(frozen) != snapshot["sha256"]
        or bundle.get("schema_version") != SCHEMA
    ):
        raise ValueError(
            "Mismatched frozen snapshot digest or unsupported candidate bundle schema"
        )
    run = bundle["source_run"]
    if not isinstance(run, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", run
    ):
        raise ValueError("Invalid source run")
    papers = defaultdict(list)
    seen = set()
    for r in bundle["records"]:
        if (
            not isinstance(r.get("group_id"), str)
            or not r["group_id"]
            or r["group_id"] in seen
        ):
            raise ValueError("Missing or repeated group ID in source run")
        seen.add(r["group_id"])
        papers[str(r["article"]["pmid"])].append(r)
    requested = set(pmids or papers.keys())
    documents = [d for d in frozen["documents"] if str(d["pmid"]) in requested]
    if (
        not requested
        or len(documents) != len(requested)
        or {str(d["pmid"]) for d in documents} != requested
    ):
        raise ValueError("Expected exactly one frozen document per requested PMID")
    articles = []
    for d in sorted(documents, key=lambda item: str(item["pmid"])):
        version_id = str(uuid.UUID(d["fulltext_version_id"]))
        versions = [v for v in d["versions"] if str(uuid.UUID(v["id"])) == version_id]
        passages = {str(uuid.UUID(p["id"])): p for p in d["passages"]}
        if (
            len(versions) != 1
            or versions[0]["integrity_status"] != "valid"
            or len(passages) != len(d["passages"])
            or d["passages_sha256"] != snapshot_digest(d["passages"])
            or any(
                str(uuid.UUID(p["version_id"])) != version_id for p in passages.values()
            )
        ):
            raise ValueError("Invalid frozen document or passage version")
        article = {
            "pmid": str(d["pmid"]),
            "version_id": version_id,
            "title": d["title"],
            "source_sha256": versions[0]["sha256"],
        }
        groups = {}
        anchors = []
        records = []
        for raw in sorted(papers[article["pmid"]], key=lambda r: r["group_id"]):
            record, key = _make_record(run, article, raw, passages)
            records.append(record)
            if key:
                anchors.append((record, key))
                groups.setdefault(digest(key), (key, []))[1].append(record)
        suggestions = _suggestions(groups)
        cross = cross_passage_suggestions(passages, anchors, SENTENCE_BREAK)
        articles.append(
            {
                **article,
                "records": records,
                "duplicate_suggestions": suggestions,
                "cross_passage_suggestions": cross,
                "original_study_quantitative_sentence_anchors": sum(
                    r["scope"] == "original-study" for r, _ in anchors
                ),
                "coverage": "stored_candidates_only"
                if records
                else "no_rows_in_bundle",
                "summary": _summary(records, suggestions, cross),
            }
        )
    return {
        "schema_version": VERSION,
        "cross_passage_rule": RULE_VERSION,
        "source_run": run,
        "bundle_sha256": digest(bundle),
        "snapshot_sha256": snapshot["sha256"],
        "articles": articles,
        "summary": _summary(
            [r for a in articles for r in a["records"]],
            [s for a in articles for s in a["duplicate_suggestions"]],
            [s for a in articles for s in a["cross_passage_suggestions"]],
        ),
        "scope": "frozen_run_and_source_versions",
        "semantic_accuracy": None,
        "independent_findings": None,
    }
