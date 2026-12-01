"""Exercise two counterbalanced practice readers against frozen English sources.

Run as a module in a fresh process. The registration API and both official
reports are exercised in an in-memory database. No source text is exported.
"""

import argparse
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from uuid import UUID, uuid4

from scripts.compare_reading_times import ASSISTED, build_plan, compare, digest, load

API = "/api/v1/curation/knowledge/blind-reading/"
RESULT_CUE = re.compile(
    r"\b(?:associated|significantly|survival|adverse events?|response rate|hazard ratio|odds ratio)\b",
    re.IGNORECASE,
)
NUMBER = re.compile(r"\d")


def practice_sources(locations):
    """Select at most one numerical English sentence and one non-header cell."""
    probes = {}
    cells = {r["locator"]: r["text"] for r in locations if r["kind"] == "table"}
    for row in locations:
        kind = row["kind"]
        if kind in probes:
            continue
        if kind == "table":
            cell = re.fullmatch(r"table-wrap:\d+/r:(\d+)/c:(\d+)", row["locator"])
            if not cell or min(map(int, cell.groups())) <= 1:
                continue
            quote = row["text"]
            if not NUMBER.search(quote) or len(quote) > 1000:
                continue
            row_label = cells.get(row["locator"].rsplit("/", 1)[0] + "/c:1", "")
            statement = (
                f"Table transcription at {row['locator']} · {row_label[:250]} · {quote}"
            )
        elif kind == "passage":
            quote = next(
                (
                    s.strip()
                    for s in re.split(r"(?<=[.!?])\s+", row["text"])
                    if 30 <= len(s) <= 1000
                    and RESULT_CUE.search(s)
                    and NUMBER.search(s)
                    and row["text"].count(s.strip()) == 1
                ),
                "",
            )
            if not quote:
                continue
            statement = quote
        else:
            continue
        probes[kind] = {
            "kind": kind,
            "locator": row["locator"],
            "quote": quote,
            "statement": statement,
        }
    return list(probes.values())


def historical_candidates(root, papers):
    from apps.curation.finding_audit import audit_bundle
    from scripts.knowledge_observation_report import verified_batch

    batches = defaultdict(list)
    for paper in papers:
        batches[paper["batch"]].append(paper)
    result = {}
    for batch, entries in batches.items():
        folder = root / "batches" / batch
        verified_batch(root, {"id": batch})
        snapshot = load(folder / "sources/snapshot.json")
        bundle = load(folder / "final/knowledge.json")
        if bundle["source_run"] != batch or any(
            p["source_snapshot_sha256"] != snapshot["sha256"] for p in entries
        ):
            raise ValueError("Frozen delivery identity differs")
        by_id = {p["pmid"]: p for p in entries}
        for article in audit_bundle(bundle, snapshot, by_id)["articles"]:
            pmid = article["pmid"]
            p = by_id[pmid]
            if (article["version_id"], article["source_sha256"]) != (
                p["version_id"],
                p["sha256"],
            ):
                raise ValueError("Candidate version differs from the frozen paper")
            result[pmid] = [r for r in article["records"] if r["tier"]]
    return result


def assisted_probe(records, locations):
    # Read one real cited span when candidates exist, retaining the English source.
    passages = {
        str(UUID(r["passage_id"])): r for r in locations if r["kind"] == "passage"
    }
    for record in records:
        for ref in record["result_refs"] or record["evidence_refs"]:
            row = passages[ref["passage_id"]]
            text = row["text"][ref["start"] : ref["end"]]
            if 0 < len(text) <= 4000 and row["text"].count(text) == 1:
                return {
                    "kind": "passage",
                    "quote": text,
                    "locator": ref["locator"],
                    "statement": record["statement"][:2000],
                }
    return None


def exercise(study, root):
    import django
    from django.apps import apps
    from django.conf import settings

    # Force a fresh, memory-only connection before loading any app or creating users.
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ.setdefault("DJANGO_DEBUG", "1")
    if apps.ready:
        raise RuntimeError("Run the simulation in a fresh process")
    settings.DATABASES = {
        "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
    }
    settings.BLIND_READING_DIR = study
    settings.BLIND_READING_PRACTICE = True
    settings.ALLOWED_HOSTS = ["testserver"]
    django.setup()

    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Permission
    from django.core.management import call_command
    from django.db import connection
    from django.test import Client

    from apps.curation.management.commands.report_blind_readings import summarize

    if connection.settings_dict["NAME"] != ":memory:":
        raise RuntimeError("Practice database must be in memory")
    call_command("migrate", verbosity=0, interactive=False)
    organizer = load(study / "organizer.json")
    plan = build_plan(
        organizer,
        "simulated-reader-a",
        "simulated-reader-b",
        "http://localhost",
        "http://localhost",
    )
    papers = {p["pmid"]: p for p in organizer["papers"]}
    baseline = historical_candidates(root, papers.values())
    methods, kinds = Counter(), Counter()
    receipts = []
    clients = {}
    for role in ("reader_a", "reader_b"):
        user = get_user_model().objects.create_user(plan[role])
        user.user_permissions.add(Permission.objects.get(codename="change_evidence"))
        client = Client()
        client.force_login(user)
        panel = client.get(API).json()
        if (
            panel["study_id"] != plan["study_id"]
            or not panel["practice"]
            or panel["readings"]
            or {p["pmid"] for p in panel["papers"]} != set(papers)
        ):
            raise ValueError("Practice catalog or isolation mismatch")
        clients[role] = client

    for assignment in plan["assignments"]:
        pmid = assignment["pmid"]
        locations = load(study / (pmid + ".json"))["locations"]
        for role, client in clients.items():
            mode = assignment[role]
            probes = practice_sources(locations)
            method = "full_text"
            if mode == ASSISTED:
                records = baseline[pmid]
                method = "workbench_candidates" if records else "workbench_empty"
                probe = assisted_probe(records, locations)
                if probe and not any(
                    (p["locator"], p["quote"]) == (probe["locator"], probe["quote"])
                    for p in probes
                ):
                    probes.append(probe)
            body = {
                "pmid": pmid,
                "study_id": plan["study_id"],
                "request_id": str(uuid4()),
                "previous_revision": 0,
                "finished": True,
                "explicit_zero": not probes,
                "seconds": None,
                "reading_method": method,
                "seen_model": method == "workbench_candidates",
                "findings": probes,
            }
            response = client.post(API, body, content_type="application/json")
            if response.status_code != 201:
                raise ValueError(
                    f"Simulation POST {pmid} {role}: {response.status_code} {response.content[:250]!r}"
                )
            result = response.json()["outcome"]
            if not result["practice"] or any(
                p["source_check"] != "verified" for p in result["findings"]
            ):
                raise ValueError("Practice or original-source check failed")
            methods[method] += 1
            kinds.update(p["kind"] for p in result["findings"])
            receipts.append(
                {
                    "pmid": pmid,
                    "actor": plan[role],
                    "method": method,
                    "verified_locations": len(result["findings"]),
                    "outcome_sha256": digest(result),
                    "revision": response.json()["revision"],
                }
            )
    formal = summarize(root)
    paired = compare(organizer, plan, formal)
    if (
        formal["submitted_reader_papers"] != len(receipts)
        or formal["independent_reader_papers"]
        or paired["complete_pairs"]
        or paired["median_difference_seconds"] is not None
    ):
        raise ValueError("Practice rows leaked into a human outcome")
    return {
        "version": "blind-reading-simulation-v1",
        "study_id": plan["study_id"],
        "simulated": True,
        "assignment_sha256": digest(plan),
        "papers": len(papers),
        "simulated_reader_papers": len(receipts),
        "verified_locations_by_kind": dict(kinds),
        "method_counts": dict(methods),
        "human_reader_papers": 0,
        "formal_pairs": paired["complete_pairs"],
        "semantic_recall": None,
        "time_saved_seconds": None,
        "receipts": receipts,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("study", "root", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    data = exercise(args.study, args.root)
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {k: v for k, v in data.items() if k != "receipts"}, ensure_ascii=False
        )
    )


if __name__ == "__main__":
    main()
