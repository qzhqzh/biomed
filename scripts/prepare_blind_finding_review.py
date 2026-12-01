"""Freeze an article-level reading panel without exposing extraction outcomes to readers."""

import argparse
import hashlib
import json
import os
import re
import tempfile
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from uuid import UUID

from apps.curation.decision import digest
from apps.curation.jats_tables import project_tables

PROJECT = Path(__file__).resolve().parents[1]
VERSION = "blind-finding-study-v1"
DEFAULT_ROOT = Path(
    "/appdata/02_resource/apps/biomed/operations/knowledge-processing/batches"
)
QUOTAS = {"complete_with_candidates": 4, "zero_candidates": 8, "partial": 8}


def read(path):
    return json.loads(path.read_bytes())


def known_papers():
    paths = [
        *PROJECT.glob("docs/research/*.md"),
        *PROJECT.glob("apps/curation/research_public_data/*.json"),
    ]
    return set(
        re.findall(r"(?<!\d)\d{8}(?!\d)", "\n".join(p.read_text() for p in paths))
    )


def order(key, *values):
    return digest([VERSION, key, *values])


def candidates(root, since, until, exclusions):
    for batch in sorted(root.glob("kp-*"), reverse=True):
        day = batch.name[3:11]
        if not since <= day <= until or not (batch / "final/knowledge.json").is_file():
            continue
        report_file = batch / "processing-report.json"
        if not report_file.exists():
            continue
        snapshot = read(batch / "sources/snapshot.json")
        if snapshot["sha256"] != digest(snapshot["snapshot"]):
            raise ValueError(f"Invalid snapshot {batch.name}")
        bundle = read(batch / "final/knowledge.json")
        outcomes = {str(a["pmid"]): a for a in read(report_file)["articles"]}
        count = Counter(str(r["article"]["pmid"]) for r in bundle["records"])
        for doc in snapshot["snapshot"]["documents"]:
            pmid = str(doc["pmid"])
            state = outcomes[pmid]["queue_state"]
            if (
                pmid in exclusions
                or doc["historical_exposures"]
                or doc["source_issues"]
                or state not in {"completed", "partial"}
                or not doc["passages"]
            ):
                continue
            version = next(
                v for v in doc["versions"] if v["id"] == doc["fulltext_version_id"]
            )
            if (
                version["integrity_status"] != "valid"
                or version["media_type"] != "application/jats+xml"
            ):
                continue
            identifier = parse_qs(urlparse(version["source_url"]).query).get(
                "identifier", [""]
            )[0]
            pmc = re.fullmatch(r"oai:pubmedcentral\.nih\.gov:(\d+)", identifier)
            if not pmc:
                continue
            group = (
                "partial"
                if state == "partial"
                else ("complete_with_candidates" if count[pmid] else "zero_candidates")
            )
            abstract = str(doc["metadata"].get("abstract", ""))
            keys = set(
                re.findall(
                    r"\bNCT\d{8}\b", doc["title"].upper() + " " + abstract.upper()
                )
            )
            keys.add(re.sub(r"\W", "", doc["title"].casefold()))
            yield (
                group,
                keys,
                {
                    "pmid": pmid,
                    "pmcid": "PMC" + pmc[1],
                    "title": doc["title"],
                    "version_id": str(UUID(version["id"])),
                    "sha256": version["sha256"],
                    "batch": batch.name,
                    "source_snapshot_sha256": snapshot["sha256"],
                    "rights": version["rights"],
                },
            )


def freeze(root, output, since, until, seed):
    pool = list(candidates(root, since, until, known_papers()))
    seen, pmids, chosen = set(), set(), []
    for group, limit in QUOTAS.items():
        selected = 0
        for layer, identifiers, paper in sorted(
            pool, key=lambda x: order(seed, x[2]["pmid"], x[2]["batch"])
        ):
            if layer != group or identifiers & seen or paper["pmid"] in pmids:
                continue
            chosen.append((group, paper))
            pmids.add(paper["pmid"])
            seen.update(identifiers)
            selected += 1
            if selected == limit:
                break
        if selected != limit:
            raise ValueError(
                f"{group}: found {selected}, need {limit}; widen the date interval"
            )
    # No result metadata or candidate text is present in the readers' catalog.
    catalog, key = [], []
    for group, p in sorted(chosen, key=lambda x: order(seed, "reader", x[1]["pmid"])):
        catalog.append(
            {k: p[k] for k in ("pmid", "pmcid", "title", "version_id", "sha256")}
        )
        key.append({**p, "stratum": group})
    parent = output.parent
    parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise ValueError(f"Study already exists: {output}")
    with tempfile.TemporaryDirectory(dir=parent) as temp_dir:
        folder = Path(temp_dir) / "study"
        folder.mkdir(mode=0o700)

        def write(name, data):
            (folder / name).write_text(
                json.dumps(data, ensure_ascii=False), encoding="utf-8"
            )

        verified = []
        for p in key:
            batch = root / p["batch"]
            doc = next(
                d
                for d in read(batch / "sources/snapshot.json")["snapshot"]["documents"]
                if str(d["pmid"]) == p["pmid"]
            )
            if doc["passages_sha256"] != digest(doc["passages"]):
                raise ValueError(f"Invalid paragraphs for {p['pmid']}")
            sha = p["sha256"]
            blob = (batch / "sources/source-library/blobs" / sha[:2] / sha).read_bytes()
            if hashlib.sha256(blob).hexdigest() != sha:
                raise ValueError(f"Invalid JATS {p['pmid']}")
            locations = [
                {
                    "kind": "passage",
                    "locator": r["locator"],
                    "text": r["text"],
                    "passage_id": r["id"],
                }
                for r in doc["passages"]
                if str(UUID(r["version_id"])) == p["version_id"]
            ]
            tables = project_tables(blob)
            for table in tables:
                for row in table["rows"]:
                    locations.extend(
                        {"kind": "table", "locator": c["locator"], "text": c["text"]}
                        for c in row["cells"]
                        if c["text"]
                    )
            proof = {
                "version_id": p["version_id"],
                "sha256": sha,
                "locations": locations,
            }
            write(p["pmid"] + ".json", proof)
            verified.append({**p, "proof_sha256": digest(proof), "tables": len(tables)})
        study_id = digest({"version": VERSION, "seed": seed, "papers": verified})
        write(
            "catalog.json",
            {"version": VERSION, "study_id": study_id, "papers": catalog},
        )
        write(
            "organizer.json",
            {
                "study_id": study_id,
                "seed": seed,
                "from": since,
                "through": until,
                "version": VERSION,
                "papers": verified,
            },
        )
        os.rename(folder, output)
    return study_id


if __name__ == "__main__":
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    import django

    django.setup()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batches", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--from-day", required=True)
    parser.add_argument("--through-day", required=True)
    parser.add_argument("--seed", default=VERSION)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    print(freeze(args.batches, args.output, args.from_day, args.through_day, args.seed))
