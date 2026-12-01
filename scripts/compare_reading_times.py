"""Freeze a counterbalanced two-reader schedule; compare self-reported paired times."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from collections import defaultdict
from pathlib import Path
from statistics import mean, median
from urllib.parse import urlsplit

VERSION = "paired-reading-time-v1"
INDEPENDENT = "full_text"
ASSISTED = "workbench"


def digest(value):
    # Same canonical JSON encoding as the blind-finding-study-v1 organizer.
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    ).hexdigest()


def origin(url):
    parts = urlsplit(url)
    if (
        parts.scheme not in {"http", "https"}
        or not parts.hostname
        or parts.username
        or parts.password
        or parts.query
        or parts.fragment
        or parts.path not in {"", "/"}
        or any(c.isspace() or c in "\\()<>[]" for c in url.replace("[::1]", "::1"))
    ):
        raise ValueError("Workstation URL must be a plain HTTP(S) origin")
    return url.rstrip("/")


def build_plan(organizer, reader_a, reader_b, bench, recording):
    papers = organizer["papers"]
    identity = digest({k: organizer[k] for k in ("version", "seed", "papers")})
    if (
        organizer["version"] != "blind-finding-study-v1"
        or organizer["study_id"] != identity
        or not papers
    ):
        raise ValueError("Frozen organizer identity/version mismatch or empty panel")
    for reader in (reader_a, reader_b):
        if not isinstance(reader, str) or not re.fullmatch(r"[\w.@+-]{1,150}", reader):
            raise ValueError("Provide a named reader account identifier")
    if reader_a == reader_b:
        raise ValueError("Readers must be different accounts")
    grouped = defaultdict(list)
    seen = set()
    for p in papers:
        if (
            not re.fullmatch(r"[1-9]\d{0,9}", p["pmid"])
            or not re.fullmatch(r"PMC[1-9]\d*", p["pmcid"])
            or (
                p.get("batch")
                and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}", p["batch"])
            )
            or not p["stratum"]
            or p["pmid"] in seen
        ):
            raise ValueError("Invalid paper, identifier, stratum or duplicate PMID")
        seen.add(p["pmid"])
        grouped[p["stratum"]].append(p)
    # Allocate half of each stratum to each direction. Rotate the extra row
    # of odd-sized strata, then interleave both directions in reading order.
    pools = [[], []]
    extra = 0
    for stratum, entries in sorted(grouped.items()):
        for i, p in enumerate(
            sorted(entries, key=lambda p: digest([VERSION, identity, "arm", p["pmid"]]))
        ):
            pools[(extra + i) % 2].append(p)
        extra = (extra + len(entries)) % 2
    for pool in pools:
        pool.sort(key=lambda p: digest([VERSION, identity, "order", p["pmid"]]))
    assignments = []
    for i in range(len(papers)):
        side = i % 2
        paper = pools[side][i // 2]
        assignments.append(
            {
                "position": i + 1,
                "pmid": paper["pmid"],
                "pmcid": paper["pmcid"],
                "source_run": paper.get("batch"),
                "reader_a": ASSISTED if side else INDEPENDENT,
                "reader_b": INDEPENDENT if side else ASSISTED,
            }
        )
    schedule = {
        "version": VERSION,
        "study_id": identity,
        "organizer_sha256": digest(organizer),
        "reader_a": reader_a,
        "reader_b": reader_b,
        "workbench": origin(bench),
        "recording": origin(recording),
        "assignments": assignments,
    }
    return {**schedule, "assignments_sha256": digest(schedule)}


def reader_sheet(plan, role):
    lines = [
        f"# 阅读清单 · {plan[role]}",
        "",
        "按以下顺序，每篇只核读一次，记录实际核读秒数。全文组从英文原文和结果表独立提取；工作台组从候选和对应原文起步，同时补录漏项。每篇采用相同的完成标准。",
        "",
        f"完成每篇后在[核读登记页]({plan['recording']}/knowledge/blind-reading/)选择对应 PMID，填写用时和实际核读方式。工作台中没有候选时，选择“已用工作台，该篇没有候选”；核读前已经看过结果时，选“核读前已接触模型结果”。",
        "",
    ]
    for p in plan["assignments"]:
        source = f"https://pmc.ncbi.nlm.nih.gov/articles/{p['pmcid']}/"
        links = f"全文独立核读 · [英文全文与结果表]({source})"
        if p[role] == ASSISTED:
            query = f"pmid={p['pmid']}"
            if p["source_run"]:
                query += f"&source_run={p['source_run']}"
            links = (
                f"工作台辅助核读 · [查看该篇候选]({plan['workbench']}/knowledge/facts/?{query})"
                f" · [英文全文与结果表]({source})"
            )
        lines.append(f"{p['position']}. PMID {p['pmid']} · {links}")
    return "\n".join(lines) + "\n"


def matches_assignment(row, mode):
    method = row.get("reading_method")
    seen = row["seen_model"]
    if "reading_method" not in row:
        return seen == (mode == ASSISTED)
    if mode == INDEPENDENT:
        return method == "full_text" and not seen
    return (method == "workbench_empty" and not seen) or (
        method == "workbench_candidates" and seen
    )


def compare(organizer, plan, readings):
    expected = build_plan(
        organizer,
        plan["reader_a"],
        plan["reader_b"],
        plan["workbench"],
        plan["recording"],
    )
    if (
        expected != plan
        or readings["study_id"] != plan["study_id"]
        or not isinstance(readings["readings"], list)
    ):
        raise ValueError("Frozen assignment, reading study or source panel mismatch")
    paper_ids = {p["pmid"] for p in plan["assignments"]}
    rows = {}
    for r in readings["readings"]:
        if (
            r["pmid"] not in paper_ids
            or not isinstance(r["actor"], str)
            or not r["actor"]
        ):
            raise ValueError(
                "Reading outside the assigned paper panel or missing actor"
            )
        if r["actor"] not in {plan["reader_a"], plan["reader_b"]}:
            continue
        key = (r["actor"], r["pmid"])
        if key in rows or type(r["revision"]) is not int or r["revision"] < 1:
            raise ValueError(
                "Expected one latest positive revision per reader and paper"
            )
        if type(r["seen_model"]) is not bool or (
            "practice" in r and type(r["practice"]) is not bool
        ):
            raise ValueError("Invalid practice or model-exposure flag")
        rows[key] = r

    pairs = []
    excluded = []
    for assignment in plan["assignments"]:
        pmid = assignment["pmid"]
        rejected = []
        times = {}
        for role in ("reader_a", "reader_b"):
            actor, mode = plan[role], assignment[role]
            r = rows.get((actor, pmid))
            reasons = []
            if r is None:
                reasons.append("missing_submission")
            else:
                if r.get("practice") is True:
                    reasons.append("practice_submission")
                if not matches_assignment(r, mode):
                    reasons.append("reported_exposure_disagrees_with_assignment")
                if r["seconds"] is None:
                    reasons.append("missing_duration")
                elif type(r["seconds"]) is not int or not 1 <= r["seconds"] <= 604800:
                    reasons.append("invalid_duration")
            if reasons:
                rejected.append(
                    {
                        "actor": actor,
                        "mode": mode,
                        "revision": r["revision"] if r else None,
                        "reasons": reasons,
                    }
                )
            else:
                times[mode] = {
                    "actor": actor,
                    "revision": r["revision"],
                    "seconds": r["seconds"],
                }
        if rejected:
            excluded.append({"pmid": pmid, "invalid_or_missing": rejected})
        else:
            delta = times[INDEPENDENT]["seconds"] - times[ASSISTED]["seconds"]
            pairs.append(
                {"pmid": pmid, **times, "full_text_minus_assisted_seconds": delta}
            )
    complete = {p["pmid"] for p in pairs}
    strata = defaultdict(lambda: {"assigned": 0, "complete": 0})
    for paper in organizer["papers"]:
        counts = strata[paper["stratum"]]
        counts["assigned"] += 1
        counts["complete"] += int(paper["pmid"] in complete)
    deltas = [p["full_text_minus_assisted_seconds"] for p in pairs]
    return {
        "version": VERSION,
        "study_id": plan["study_id"],
        "plan_sha256": digest(plan),
        "organizer_sha256": digest(organizer),
        "readings_sha256": digest(readings),
        "assigned_pairs": len(plan["assignments"]),
        "complete_pairs": len(pairs),
        "coverage_by_stratum": dict(sorted(strata.items())),
        "paired_results": pairs,
        "excluded_pairs": excluded,
        "mean_difference_seconds": mean(deltas) if deltas else None,
        "median_difference_seconds": median(deltas) if deltas else None,
        "interpretation": "按篇配对的探索性时差（全文用时减工作台用时）。方式由提交人自报，研究者个体仍可能影响结果；不评价发现完整性。",
    }


def load(path):
    return json.loads(path.read_bytes())


def write_plan(output, plan):
    if output.exists():
        raise ValueError("Use a new output directory for a frozen schedule")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        folder = Path(temp) / "plan"
        folder.mkdir(mode=0o700)
        (folder / "assignments.json").write_text(
            json.dumps(plan, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        for role in ("reader_a", "reader_b"):
            (folder / (role + ".md")).write_text(
                reader_sheet(plan, role), encoding="utf-8"
            )
        os.rename(folder, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("plan")
    p.add_argument("--organizer", required=True, type=Path)
    p.add_argument("--reader-a", required=True)
    p.add_argument("--reader-b", required=True)
    p.add_argument(
        "--workbench",
        default="http://192.168.124.2:50011",
        help="Origin serving the study papers' candidate workspace",
    )
    p.add_argument(
        "--recording",
        required=True,
        help="Origin hosting the named readers' study registration",
    )
    p.add_argument("--output", required=True, type=Path)
    r = commands.add_parser("report")
    for name in ("organizer", "assignments", "readings"):
        r.add_argument("--" + name, required=True, type=Path)
    r.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        organizer = load(args.organizer)
        if args.command == "plan":
            write_plan(
                args.output,
                build_plan(
                    organizer,
                    args.reader_a,
                    args.reader_b,
                    args.workbench,
                    args.recording,
                ),
            )
        else:
            body = json.dumps(
                compare(organizer, load(args.assignments), load(args.readings)),
                ensure_ascii=False,
                indent=2,
            )
            if args.output:
                with args.output.open("x", encoding="utf-8") as stream:
                    stream.write(body + "\n")
            else:
                print(body)
    except (OSError, KeyError, ValueError, TypeError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
