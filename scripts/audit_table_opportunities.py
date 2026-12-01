"""Organizer-only audit of stored candidates and source-located P-value leads.

Run with python -m scripts.audit_table_opportunities. Reads frozen batch files,
writes a new private report, and never reads reader labels or updates candidates.
"""

import argparse
import hashlib
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import UUID

from apps.curation.decision import digest
from apps.curation.jats_tables import project_tables
from apps.curation.private_reports import save_private
from scripts.prepare_blind_finding_review import DEFAULT_ROOT, VERSION, read
from scripts.table_review_queue import render_queue

NUMERAL = r"(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[eE][-+−]?[0-9]+)?"
VALUE = re.compile(rf"(?P<operator><=|>=|≤|≥|<|>|=)?\s*(?P<number>{NUMERAL})")
NUMBERS = re.compile(rf"(?<![0-9.]){NUMERAL}(?![0-9])")
P_HEADER = re.compile(
    r"(?:adjusted\s+|unadjusted\s+)?p(?:[\s\-‐‑–]*values?)?", re.IGNORECASE
)


def normalized(text):
    return unicodedata.normalize("NFKC", text).strip()


def magnitude(raw):
    return Decimal(raw.replace("−", "-"))


def paragraph_numbers(passages):
    values = set()
    for passage in passages:
        for match in NUMBERS.finditer(normalized(passage["text"])):
            try:
                values.add(magnitude(match[0]))
            except InvalidOperation:
                continue
    return values


def p_number(cell):
    match = VALUE.fullmatch(normalized(cell["text"]))
    if match is None:
        return None
    try:
        number = magnitude(match["number"])
    except InvalidOperation:
        return None
    if 0 <= number <= 1:
        return number
    return None


def ref(cell):
    return {k: cell[k] for k in ("locator", "text", "footnote_refs")}


def table_leads(table, seen_numbers):
    """Use the explicit leaf column header, never a caption guess or p threshold."""
    headers = defaultdict(list)
    stubs = {}
    leads = []
    for row in table["rows"]:
        if row["group"] == "thead":
            for c in row["cells"]:
                for col in range(c["column"], c["column"] + c["colspan"]):
                    headers[col].append(c)
            continue
        if row["group"] != "tbody":
            continue
        for c in row["cells"]:
            if c["column"] == 1 and c["colspan"] == 1 and c["text"].strip():
                for n in range(c["row"], c["row"] + c["rowspan"]):
                    stubs[n] = c
        stub = stubs.get(row["number"])
        if not stub or not any(char.isalpha() for char in stub["text"]):
            continue
        for c in row["cells"]:
            path = headers[c["column"]]
            if (
                c["column"] == 1
                or c["rowspan"] != 1
                or c["colspan"] != 1
                or not path
                or not P_HEADER.fullmatch(normalized(path[-1]["text"]))
            ):
                continue
            number = p_number(c)
            if number is None:
                continue
            # Keep adjacent model coefficients, intervals and group columns as printed.
            # A shared row alone does not establish that a coefficient and P test correspond.
            same_row = [
                {
                    "cell": ref(other),
                    "column_headers": [ref(h) for h in headers[other["column"]]],
                }
                for other in row["cells"]
                if other["column"] != 1
                and other is not c
                and other["text"].strip()
                and other["colspan"] == 1
                and other["rowspan"] == 1
                and headers[other["column"]]
            ]
            leads.append(
                {
                    "cell": ref(c),
                    "row_label": ref(stub),
                    "other_cells_on_source_row": same_row,
                    "column_headers": [ref(h) for h in path],
                    "magnitude_in_frozen_passages": number in seen_numbers,
                }
            )
    return leads


def source_tables(batch, sha):
    blob = (batch / "sources/source-library/blobs" / sha[:2] / sha).read_bytes()
    if hashlib.sha256(blob).hexdigest() != sha:
        raise ValueError("JATS file differs from frozen source hash")
    return project_tables(blob)


def verify_proof(study, paper, doc, tables):
    expected = read(study / (paper["pmid"] + ".json"))
    locations = [
        {
            "kind": "passage",
            "locator": p["locator"],
            "text": p["text"],
            "passage_id": p["id"],
        }
        for p in doc["passages"]
    ]
    locations.extend(
        {"kind": "table", "locator": c["locator"], "text": c["text"]}
        for table in tables
        for row in table["rows"]
        for c in row["cells"]
        if c["text"]
    )
    if (
        digest(expected) != paper["proof_sha256"]
        or expected
        != {
            "version_id": paper["version_id"],
            "sha256": paper["sha256"],
            "locations": locations,
        }
        or len(tables) != paper["tables"]
    ):
        raise ValueError(
            "Reader proof differs from frozen batch paragraphs or table locators"
        )


def processing_stratum(state, records):
    if state == "completed":
        return "complete_with_candidates" if records else "zero_candidates"
    return state


def batch_audit(root, batch_id, study=None, registered=None):
    from apps.curation.finding_audit import audit_bundle

    if not re.fullmatch(r"kp-[0-9]{8}T[0-9]{6}-[a-zA-Z0-9]+", batch_id):
        raise ValueError("Invalid batch ID")
    batch = root / batch_id
    snapshot = read(batch / "sources/snapshot.json")
    bundle_bytes = (batch / "final/knowledge.json").read_bytes()
    bundle_hash = hashlib.sha256(bundle_bytes).hexdigest()
    receipt = read(batch / "final/import-receipt.json")
    bundle = json.loads(bundle_bytes)
    if receipt["bundle_sha256"] != bundle_hash or bundle["source_run"] != batch_id:
        raise ValueError(
            "Knowledge bundle differs from its delivery receipt or batch ID"
        )
    docs = {str(d["pmid"]): d for d in snapshot["snapshot"]["documents"]}
    outcomes = {
        str(a["pmid"]): a["queue_state"]
        for a in read(batch / "processing-report.json")["articles"]
    }
    chosen = set(registered) if registered is not None else set(docs)
    audit = audit_bundle(bundle, snapshot, pmids=chosen)
    result = []
    for a in audit["articles"]:
        pmid = a["pmid"]
        doc = docs[pmid]
        state = outcomes[pmid]
        stratum = processing_stratum(state, a["records"])
        version = next(
            v for v in doc["versions"] if str(UUID(v["id"])) == a["version_id"]
        )
        if version["media_type"] != "application/jats+xml":
            raise ValueError("Replay requires a JATS full-text version")
        tables = source_tables(batch, a["source_sha256"])
        if registered is not None:
            paper = registered[pmid]
            if (
                paper["source_snapshot_sha256"],
                paper["sha256"],
                paper["version_id"],
                paper["stratum"],
            ) != (snapshot["sha256"], a["source_sha256"], a["version_id"], stratum):
                raise ValueError(
                    "Registered source, version or extraction stratum changed"
                )
            verify_proof(study, paper, doc, tables)
        seen_numbers = paragraph_numbers(doc["passages"])
        table_rows = [
            {
                **{
                    k: t[k]
                    for k in ("locator", "label", "caption", "footnotes", "source_id")
                },
                "unavailable": t.get("unavailable"),
                "p_cells": table_leads(t, seen_numbers),
            }
            for t in tables
        ]
        reasons = defaultdict(Counter)
        for r in a["records"]:
            reasons[r["stage"]].update(set(r["reason_codes"]))
        identifier = parse_qs(urlparse(version.get("source_url", "")).query).get(
            "identifier", [""]
        )[0]
        pmc = re.fullmatch(r"oai:pubmedcentral\.nih\.gov:([0-9]+)", identifier)
        result.append(
            {
                "pmid": pmid,
                "pmcid": "PMC" + pmc[1] if pmc else None,
                "batch": batch_id,
                "bundle_sha256": bundle_hash,
                "snapshot_sha256": snapshot["sha256"],
                "source_sha256": a["source_sha256"],
                "version_id": a["version_id"],
                "stratum": stratum,
                "queue_state": state,
                "records": a["summary"]["records"],
                "tier_counts": a["summary"]["tier_counts"],
                "stage_counts": a["summary"]["stage_counts"],
                "reason_counts_by_stage": dict(reasons),
                "tables": table_rows,
            }
        )
    return result


def summarize(papers):
    strata, tiers, stages = Counter(), Counter(), Counter()
    counts = Counter()
    reasons = defaultdict(Counter)
    for paper in papers:
        strata[paper["stratum"]] += 1
        tiers.update(paper["tier_counts"])
        stages.update(paper["stage_counts"])
        for stage, rs in paper["reason_counts_by_stage"].items():
            reasons[stage].update(rs)
        tables = paper["tables"]
        leads = [l for t in tables for l in t["p_cells"]]
        absent = sum(not l["magnitude_in_frozen_passages"] for l in leads)
        counts.update(
            {
                "papers": 1,
                "records": paper["records"],
                "papers_with_tables": int(bool(tables)),
                "tables": len(tables),
                "structured_tables": sum(not t["unavailable"] for t in tables),
                "tables_with_p_cells": sum(bool(t["p_cells"]) for t in tables),
                "p_cells_with_labelled_row_context": sum(
                    bool(l["other_cells_on_source_row"]) for l in leads
                ),
                "p_cells": len(leads),
                "papers_with_p_cells": int(bool(leads)),
                "p_cells_value_absent": absent,
                "papers_with_p_cells_value_absent": int(bool(absent)),
            }
        )
    return {
        **counts,
        "strata": strata,
        "tier_counts": tiers,
        "stage_counts": stages,
        "reason_counts_by_stage": dict(reasons),
    }


def analyze(study, root, validation_batch=None):
    organizer = read(study / "organizer.json")
    if organizer["version"] != VERSION or organizer["study_id"] != digest(
        {k: organizer[k] for k in ("version", "seed", "papers")}
    ):
        raise ValueError("Unsupported or inconsistent frozen reading study")
    batches = defaultdict(dict)
    seen = set()
    for p in organizer["papers"]:
        if not re.fullmatch(r"[0-9]+", p["pmid"]) or p["pmid"] in seen:
            raise ValueError("Invalid or repeated study PMID")
        batches[p["batch"]][p["pmid"]] = p
        seen.add(p["pmid"])
    papers = [
        p
        for batch, registered in batches.items()
        for p in batch_audit(root, batch, study, registered)
    ]
    out = {
        "schema": "table-opportunity-audit-v1",
        "study_id": organizer["study_id"],
        "method": "Explicit P/P-value leaf header and numeric body cell with labelled first column. "
        "Numeric magnitudes are compared across all frozen passages as decimal literals, "
        "ignoring operators. Cells can repeat a finding or concern a baseline characteristic.",
        "independent_missed_findings": None,
        "semantic_recall": None,
        "summary": summarize(papers),
        "by_stratum": {
            s: summarize([p for p in papers if p["stratum"] == s])
            for s in sorted({p["stratum"] for p in papers})
        },
        "papers": sorted(papers, key=lambda p: p["pmid"]),
    }
    if validation_batch:
        external = batch_audit(root, validation_batch)
        if {p["pmid"] for p in external} & seen:
            raise ValueError("Validation batch overlaps registered reading panel")
        out["separate_batch"] = {
            "batch": validation_batch,
            "summary": summarize(external),
            "papers": external,
        }
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--batches", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--validation-batch")
    dest = parser.add_mutually_exclusive_group(required=True)
    dest.add_argument("--output", type=Path, help="Private detailed audit as JSON")
    dest.add_argument(
        "--review-queue",
        type=Path,
        help="Private grouped organizer checklist as Markdown",
    )
    args = parser.parse_args()
    output = args.review_queue or args.output
    if output.resolve().is_relative_to(args.study.resolve()):
        parser.error(
            "Choose an organizer output path outside the frozen reading directory."
        )
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()
    report = analyze(args.study, args.batches, args.validation_batch)
    save_private(render_queue(report) if args.review_queue else report, output)
    for section in (report, report.get("separate_batch", {})):
        if section:
            print(
                json.dumps(
                    {
                        k: v
                        for k, v in section["summary"].items()
                        if k != "reason_counts_by_stage"
                    }
                )
            )


if __name__ == "__main__":
    main()
