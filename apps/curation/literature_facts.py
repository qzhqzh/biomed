"""Source-bound facts for review, grouped within one immutable extraction run."""

import json
from collections import Counter

from apps.curation.knowledge_eligibility import assess_record
from apps.curation.knowledge_storage import digest


def _statement(fact):
    for key in ("conclusion", "finding", "statement"):
        value = fact.get(key)
        if _has_finding(value):
            return value.strip()
    return " / ".join(
        dict.fromkeys(
            r["value"].strip()
            for r in fact.get("results") or []
            if isinstance(r, dict) and _has_finding(r.get("value"))
        )
    )


def _has_finding(value):
    return isinstance(value, str) and value.strip().casefold() not in {
        "",
        "-",
        "n/a",
        "na",
        "unknown",
        "none",
        "not reported",
        "not applicable",
    }


def _display(value):
    """Preserve legacy structured qualifiers without passing objects to a text UI."""
    if value is None or value == [] or value == {} or value == "":
        return None
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def fact_projection(record):
    """Return UI fields and exact identity from an import-validated candidate.

    The source loader supplies same-version, exact-span evidence anchors. Keep
    omitted clinical context distinct from populated context. Source identity
    of a result matters even when two cases report the same text or number.
    """
    fact = record["fact"]
    if not isinstance(fact, dict) or not isinstance(
        fact.get("results", []), (list, type(None))
    ):
        return None
    if not (statement := _statement(fact)):
        return None
    sources = record["sources"]
    cited = fact.get("evidence")
    if cited is not None:
        if not isinstance(cited, list):
            return None
        sources = [s for s in sources if s["alias"] in cited]
    if not sources:
        return None
    by_alias = {}
    for source in sources:
        alias = source["alias"]
        if isinstance(alias, str) and alias:
            if (
                alias in by_alias
                and by_alias[alias]["passage_id"] != source["passage_id"]
            ):
                return None
            by_alias[alias] = source
    if cited and any(
        not isinstance(alias, str) or alias not in by_alias for alias in cited
    ):
        return None
    result_aliases = [
        r["passage"]
        for r in fact.get("results") or []
        if isinstance(r, dict) and isinstance(r.get("passage"), str)
    ]
    if any(alias not in by_alias for alias in result_aliases):
        return None
    subject = (
        fact.get("population")
        or fact.get("treatment")
        or (fact.get("relation") in ("prognostic", "toxicity") and _has_finding(fact.get("observed_feature")))
        or fact.get("entity_ids")
        or fact.get("entity_roles")
    )
    if not subject and not any(
        isinstance(r, dict) and r.get("group") for r in fact.get("results") or []
    ):
        return None
    compatibility = record["assessment"].get("compatibility")
    compatibility = compatibility if isinstance(compatibility, dict) else {}
    if compatibility.get("status") == "invalid_source":
        return None
    structural_tags = {
        "def-list",
        "ack",
        "ref-list",
        "contrib-group",
        "funding-group",
        "author-notes",
    }
    for s in sources:
        if (
            s.get("input_role") == "anchor"
            or s.get("alias") in result_aliases
            or len(sources) == 1
        ):
            tags = s.get("ancestor_tags") or []
            locator_tags = {part.split(":")[0] for part in s["locator"].split("/")}
            if (
                structural_tags.intersection(
                    tag for tag in tags if isinstance(tag, str)
                )
                or structural_tags & locator_tags
            ):
                return None
    # Historical metadata can contain a structured relation in the raw JSON.
    assessed = assess_record(
        {**record, "fact": {**fact, "relation": _display(fact.get("relation"))}}
    )
    if any(
        reason in assessed["reasons"]
        for reason in (
            "glossary_context_only",
            "methods_only_results",
            "invalid_evidence",
            "model_output_not_complete",
        )
    ):
        return None

    # Full span identity pins an endpoint to the same article version and case.
    def span(source):
        return source["passage_id"], source["start"], source["end"]

    result_spans = {span(by_alias[a]) for a in result_aliases}
    context_spans = sorted({span(s) for s in sources})
    entities = record["entity_identities"]
    canonical = dict(fact)
    canonical.pop("evidence", None)
    if isinstance(fact.get("entity_ids"), list):
        canonical["entity_ids"] = sorted(
            entities.get(ref, ref) for ref in fact["entity_ids"] if isinstance(ref, str)
        )
    if isinstance(fact.get("entity_roles"), dict) and all(
        isinstance(roles, list) and all(isinstance(role, str) for role in roles)
        for roles in fact["entity_roles"].values()
    ):
        canonical["entity_roles"] = sorted(
            (entities.get(ref, ref), sorted(roles))
            for ref, roles in fact["entity_roles"].items()
            if isinstance(roles, list)
        )
    if isinstance(fact.get("results"), list):
        canonical["results"] = [
            {**r, "passage": span(by_alias[r["passage"]])}
            if isinstance(r, dict) and isinstance(r.get("passage"), str)
            else r
            for r in fact["results"]
        ]
    # Context not captured as structured fields could differentiate two cases.
    # Only fold identical full facts with identical cited evidence spans.
    validation = compatibility.get("contract_validation")
    strict = (
        compatibility.get("status") == "offline_validated"
        and compatibility.get("offline_ready") is not False
        and isinstance(validation, dict)
        and validation.get("valid") is True
    )
    key = digest([record["version_id"], canonical, context_spans, strict])
    ordered = sorted(
        sources, key=lambda s: (span(s) not in result_spans, s["ordinal"], s["start"])
    )
    conditions = fact.get("conditions")
    conditions = conditions if isinstance(conditions, list) else [conditions]
    results = [
        {k: _display(r[k]) for k in ("measure", "value", "group", "passage") if k in r}
        if isinstance(r, dict)
        else {"value": _display(r)}
        for r in fact.get("results") or []
        if r is not None
    ]
    return {
        "key": key,
        "statement": statement,
        "tier": "strict" if strict else "broad",
        "source_locator": ordered[0]["locator"],
        "sources": ordered,
        "relation": _display(fact.get("relation")) or "other",
        "observed_feature": _display(fact.get("observed_feature")),
        "direction": _display(fact.get("direction")),
        "significance": _display(fact.get("significance")),
        "population": _display(fact.get("population")),
        "comparator": _display(fact.get("comparator")),
        "treatment": _display(fact.get("treatment")),
        "conditions": [text for v in conditions if (text := _display(v))],
        "results": results,
        "scope": _display(fact.get("scope")),
        "version_id": record["version_id"],
    }


def group_facts(records):
    groups = {}
    for record in records:
        projection = fact_projection(record)
        if projection is None:
            continue
        group = groups.setdefault(projection["key"], {**projection, "members": []})
        group["members"].append(record)
    batch = list(groups.values())
    counts = Counter((g["version_id"], g["sources"][0]["passage_id"]) for g in batch)
    for group in batch:
        group["members"].sort(key=lambda r: (r["group_id"], r["id"]))
        # Review state can change after extraction. It must block delivery
        # without changing immutable group identity or erasing review history.
        group["source_review_blocked"] = any(
            member.get("human_status") == "flagged"
            or member.get("publication_status") == "withdrawn"
            or member.get("ai_status") == "fail"
            for member in group["members"]
        )
        group["same_passage_count"] = counts[
            group["version_id"], group["sources"][0]["passage_id"]
        ]
    return sorted(
        batch,
        key=lambda g: (
            g["members"][0]["pmid"],
            g["sources"][0]["ordinal"],
            g["members"][0]["group_id"],
        ),
    )
