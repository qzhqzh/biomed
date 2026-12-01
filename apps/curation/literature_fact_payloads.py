"""Download only validated target fields from the worker's frozen offline package."""

import json
import re
import uuid
from pathlib import Path

from django.conf import settings

from apps.curation.knowledge_export import SCHEMA, validate_target_payload
from apps.curation.knowledge_storage import digest
from apps.curation.knowledge_views import public_json


def offline_payload(group):
    latest = group["reviews"][0] if group["reviews"] else None
    if (
        group["tier"] != "strict"
        or group["source_review_blocked"]
        or (latest and (latest.decision == "rejected" or latest.result.get("revision")))
    ):
        return None
    member = group["members"][0]
    run = member["source_run"]
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", run):
        return None
    root = Path(
        getattr(settings, "KNOWLEDGE_PROCESSING_ROOT", "/app/knowledge-processing")
    ).resolve()
    path = root / "batches" / run / "final" / "tumor-api-offline-ready.json"
    try:
        if path.resolve(strict=True) != path or not path.is_file():
            return None
        with path.open(encoding="utf-8") as stream:
            package = json.load(stream)
        if (
            not isinstance(package, dict)
            or package.get("schema_version") != SCHEMA
            or package.get("source_run") != run
            or not isinstance(package.get("records"), list)
            or (
                "source_bundle_sha256" in package
                and package["source_bundle_sha256"] != member["import_sha256"]
            )
        ):
            return None
        rows = [
            r
            for r in package["records"]
            if isinstance(r, dict) and r.get("group_id") == member["group_id"]
        ]
        if len(rows) != 1:
            return None
        row = rows[0]
        companion = row.get("biomed_companion")
        if (
            not isinstance(companion, dict)
            or row.get("offline_ready") is not True
            or row.get("preview_only") is not False
            or row.get("compatibility_status") != "offline_validated"
            or row.get("contract_validation", {}).get("valid") is not True
            or companion.get("group_id") != member["group_id"]
            or companion.get("fact") != member["fact"]
            or uuid.UUID(str(companion.get("version_id")))
            != uuid.UUID(member["version_id"])
            or companion.get("source_sha256") != member["article"]["sha256"]
            or digest(companion) != member["content_sha256"]
        ):
            return None
        # The full companion is authenticated by the original import digest.
        # Never serve the surrounding package, IDs belonging to other records,
        # model provenance or raw article contents in the download.
        payload = row.get("target_payload")
        marker = f"biomed:{run}/{member['group_id']}"
        if (
            not isinstance(payload, dict)
            or marker not in payload.get("evidence_source", "").split("; ")
            or validate_target_payload(payload)["errors"]
            or public_json(payload) != payload
        ):
            return None
        return payload
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        # The full-text review remains available when the optional artifact is
        # missing, unreadable, malformed, or from a different source version.
        return None
