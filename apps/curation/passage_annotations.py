"""Validation and projections for explicit human labels; no model decisions enter here."""

import hashlib
from uuid import UUID

RELATIONS = {
    "diagnostic",
    "prognostic",
    "treatment_outcome",
    "toxicity",
    "mechanism",
    "other",
}
FIELD_NAMES = {
    "relation",
    "endpoint",
    "population",
    "comparator",
    "direction",
    "value",
    "entity",
    "standard_id",
}
FINDING_KINDS = {"core_sentence", "missed_finding"}


def uuid_string(value):
    if not isinstance(value, str):
        raise TypeError("请提交有效的记录编号。")
    return str(UUID(value))


def source_identity(passage):
    return {
        "version_id": str(passage.version_id),
        "version_sha256": passage.version.sha256,
        "passage_sha256": hashlib.sha256(passage.text.encode("utf-8")).hexdigest(),
        "parser_version": passage.parser_version,
        "locator": passage.locator,
    }


def passage_data(passage, source):
    return {
        "id": str(passage.pk),
        "version_id": source["version_id"],
        "version_sha256": source["version_sha256"],
        "sha256": source["passage_sha256"],
        "locator": source["locator"],
        "parser_version": source["parser_version"],
        "ordinal": passage.ordinal,
        "text": passage.text,
    }


def event_data(event):
    return {
        "id": str(event.pk),
        "actor": event.actor.get_username(),
        "actor_id": str(event.actor_id),
        "created_at": event.created_at.isoformat(),
        "candidate_id": str(event.candidate_id) if event.candidate_id else None,
        "kind": event.kind,
        "start": None,
        "end": None,
        "quote": "",
        "statement": "",
        "fields": {},
        "evidence_type": "",
        "reference_ids": [],
        "annotation_id": None,
        **event.label,
    }


def matching_findings(active, relation):
    return {
        pk
        for pk, row in active.items()
        if row["kind"] in FINDING_KINDS and row["fields"].get("relation") == relation
    }


def _invalidate_coverage(active, relation):
    for pk, row in list(active.items()):
        if row["kind"] == "coverage" and (
            not relation or row["evidence_type"] == relation
        ):
            del active[pk]


def project(passage, events):
    source = source_identity(passage)
    active = {}
    history = []
    for event in events:
        row = event_data(event)
        row["source_current"] = event.source == source
        history.append(row)
        if not row["source_current"]:
            continue
        kind = event.kind
        if kind == "retract":
            removed = active.pop(row["annotation_id"], None)
            if removed and (removed["fields"].get("relation") or removed["statement"]):
                _invalidate_coverage(active, removed["fields"].get("relation"))
            continue
        if kind == "coverage":
            _invalidate_coverage(active, row["evidence_type"])
        elif row["fields"].get("relation") or row["statement"]:
            _invalidate_coverage(active, row["fields"].get("relation"))
        active[row["id"]] = row
    for row in history:
        row["active"] = row["id"] in active
    return {
        "passage": passage_data(passage, source),
        "revision": history[-1]["id"] if history else None,
        "annotations": list(active.values()),
        "history": history,
    }


def _text(value, *, required=False):
    if not isinstance(value, str) or len(value) > 10000:
        raise ValueError("文字须为不超过一万字的字符串。")
    value = value.strip()
    if required and not value:
        raise ValueError("请填写已核对的内容。")
    return value


def validate_label(body, passage, snapshot):
    kind = body.get("kind")
    base = {"request_id", "previous_revision", "version_id", "passage_sha256", "kind"}
    active = {row["id"]: row for row in snapshot["annotations"]}
    candidate_id = None
    if kind in FINDING_KINDS:
        keys = {"start", "end", "quote", "fields", "statement", "candidate_id"}
        start, end, quote = (body.get(name) for name in ("start", "end", "quote"))
        if (
            type(start) is not int
            or type(end) is not int
            or not 0 <= start < end <= len(passage.text)
            or not isinstance(quote, str)
            or not quote.strip()
            or passage.text[start:end] != quote
        ):
            raise ValueError("核心句须逐字匹配本版段落及 Unicode 字符位置。")
        fields = body.get("fields", {})
        if not isinstance(fields, dict) or set(fields) - FIELD_NAMES:
            raise ValueError("核对字段包含未知项目。")
        fields = {key: _text(value, required=True) for key, value in fields.items()}
        if "relation" in fields and fields["relation"] not in RELATIONS:
            raise ValueError("证据关系类型无效。")
        if "standard_id" in fields and "entity" not in fields:
            raise ValueError("核对标准 ID 时须同时明确对应实体。")
        if body.get("candidate_id") is not None:
            if kind != "core_sentence":
                raise ValueError("补录发现独立于原模型候选。")
            candidate_id = uuid_string(body["candidate_id"])
        label = {
            "start": start,
            "end": end,
            "quote": quote,
            "fields": fields,
            "statement": _text(
                body.get("statement", ""), required=kind == "missed_finding"
            ),
        }
    elif kind == "coverage":
        keys = {"evidence_type", "reference_ids"}
        relation = body.get("evidence_type")
        ids = body.get("reference_ids")
        if (
            not isinstance(relation, str)
            or relation not in RELATIONS
            or not isinstance(ids, list)
        ):
            raise ValueError("核全时须明确证据类型和已核对的参照记录。")
        ids = [uuid_string(i) for i in ids]
        if len(set(ids)) != len(ids) or set(ids) != matching_findings(active, relation):
            raise ValueError("请核对该段该类型的所有有效参照后重新提交。")
        label = {"evidence_type": relation, "reference_ids": sorted(ids)}
    elif kind == "retract":
        keys = {"annotation_id"}
        target = uuid_string(body.get("annotation_id"))
        if target not in active:
            raise ValueError("只能撤销本段当前有效的标注。")
        label = {"annotation_id": target}
    else:
        raise ValueError("不支持的标注操作。")
    if set(body) - base - keys:
        raise ValueError("请求包含与本操作无关的字段。")
    return kind, label, candidate_id


def task_references(snapshot):
    """Expose task-specific labels, never inheriting unchecked candidate fields."""
    result = {
        "passage": snapshot["passage"],
        "revision": snapshot["revision"],
        "sentences": [],
        "findings": [],
        "fields": [],
        "coverage": [],
    }
    for row in snapshot["annotations"]:
        common = {
            "annotation_id": row["id"],
            "actor": row["actor"],
            "actor_id": row["actor_id"],
            "created_at": row["created_at"],
        }
        if row["kind"] == "coverage":
            result["coverage"].append(
                {
                    **common,
                    "evidence_type": row["evidence_type"],
                    "reference_ids": row["reference_ids"],
                }
            )
            continue
        result["sentences"].append(
            {
                **common,
                "start": row["start"],
                "end": row["end"],
                "quote": row["quote"],
                "candidate_id": row["candidate_id"],
            }
        )
        if row["statement"]:
            result["findings"].append(
                {**common, "kind": row["kind"], "statement": row["statement"]}
            )
        for field, value in row["fields"].items():
            result["fields"].append({**common, "field": field, "value": value})
    return result
