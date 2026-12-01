"""Offline, organizer-only comparison of rule-selected quantitative results to archived positions."""

import argparse
import hashlib
import os
import re
from collections import Counter, defaultdict
from pathlib import Path
from uuid import UUID

from apps.curation.decision import digest
from apps.curation.network import strip_namespaces, text, xml
from apps.curation.private_reports import save_private
from scripts.knowledge_observation_report import batch_path, verified_batch
from scripts.prepare_blind_finding_review import DEFAULT_ROOT, VERSION, read

RULE = "english-results-sentence-v1"
LIMIT = 3
RESULTS = re.compile(r"\b(?:results?|findings)\b", re.IGNORECASE)
OTHER_SECTION = re.compile(
    r"\b(?:method(?:s|ology)?|background|introduction|discussion|conclusion|literature review)\b",
    re.IGNORECASE,
)
ABSTRACT_PART = re.compile(
    r"\b(Results?|Findings|Conclusions?|Interpretation|Background|Objective[s]?|Methods?)\s*[:：]\s*",
    re.IGNORECASE,
)
PREDICATE = re.compile(
    r"\b(?:was|were|had|showed|demonstrated|observed|found|experienced|achieved|remained|improved|increased|decreased|reported|exhibited|ranged|occurred|did not differ|differed|correlated|associated|higher|lower|greater|longer|shorter)\b",
    re.IGNORECASE,
)
NUMBER = r"(?:\d+(?:\.\d+)?|\.\d+)"
METRIC = re.compile(
    rf"(?:{NUMBER}\s*(?:%|months?\b|years?\b|weeks?\b|days?\b|points?\b|scores?\b)|\b(?:p|HR|OR|RR|AUC|r|B|β)\s*[=:<>≤≥]\s*{NUMBER}|\b(?:CI|confidence interval)\b.{{0,10}}{NUMBER}|{NUMBER}\s*(?:vs\.?|versus|±)\s*{NUMBER})",
    re.IGNORECASE,
)
EXCLUDE = re.compile(
    r"\b(?:previous(?:ly reported| studies| research)|prior (?:studies|research)|et al|was defined as|were defined as|considered (?:statistically )?significant|were (?:analyzed|analysed|calculated) using|power calculation|sample size calculation)\b",
    re.IGNORECASE,
)
NULL = re.compile(
    r"\b(?:not (?:statistically |significantly )?(?:significant|associated|different|correlated|higher|lower)|no (?:statistically |significant(?:ly)? )?(?:association|difference|correlation|effect|change)|non[- ]?significant|did not differ)\b",
    re.IGNORECASE,
)
BOUNDARY = re.compile(r'(?<=[.!?])\s+(?=[A-Z0-9“"(])')
NONPROSE = {
    "table-wrap",
    "table",
    "fig",
    "caption",
    "fn",
    "ref-list",
    "supplementary-material",
    "boxed-text",
    "sub-article",
}
STAGES = (
    "candidate_at_source_requires_semantic_comparison",
    "selected_without_overlapping_evidence",
    "source_not_selected",
    "screening_unknown",
)


def result_ranges(blob):
    root = strip_namespaces(xml(blob))
    article = root if root.tag == "article" else root.find(".//article")
    if article is None:
        raise ValueError("Expected archived JATS article")
    result = {}
    for path in ("body", "front/article-meta/abstract"):
        area = article.find(path)
        if area is None:
            continue
        parents = {c: n for n in area.iter() for c in n}
        for idx, p in enumerate(area.iter("p"), 1):
            ancestors = []
            n = p
            while n is not area:
                ancestors.append(n)
                n = parents[n]
            if any(n.tag in NONPROSE for n in ancestors):
                continue
            labels = [
                n.get("sec-type", "") + " " + text(n.find("title"))
                for n in ancestors
                if n.tag == "sec"
            ]
            if any(OTHER_SECTION.search(title) for title in labels):
                continue
            source = text(p)
            matches = (
                list(ABSTRACT_PART.finditer(source))
                if path.startswith("front/")
                else []
            )
            if matches:
                ranges = [
                    (
                        m.end(),
                        matches[j + 1].start() if j + 1 < len(matches) else len(source),
                    )
                    for j, m in enumerate(matches)
                    if RESULTS.fullmatch(m[1])
                ]
            elif any(RESULTS.search(title) for title in labels):
                ranges = [(0, len(source))]
            else:
                continue
            if ranges:
                result[f"{path}/p:{idx}"] = (source, ranges)
    return result


def sentences(source, start, end):
    left = start
    for boundary in BOUNDARY.finditer(source, start, end):
        if re.search(
            r"(?:\bet al|\bFig|\bFigs|\bTable|\bvs|\be\.g|\bi\.e)\.$",
            source[left : boundary.start()],
            re.IGNORECASE,
        ):
            continue
        yield left, boundary.start()
        left = boundary.end()
    yield left, end


def select(proof, sections):
    choices = []
    for loc in proof["locations"]:
        key = loc["locator"]
        if loc["kind"] != "passage" or key not in sections:
            continue
        source, slices = sections[key]
        if loc["text"] != source:
            raise ValueError(
                "Frozen passage differs from the JATS section at its locator"
            )
        for a, b in slices:
            for start, end in sentences(source, a, b):
                while start < end and source[start].isspace():
                    start += 1
                while end > start and source[end - 1].isspace():
                    end -= 1
                q = source[start:end]
                if (
                    not 35 <= len(q) <= 1000
                    or not PREDICATE.search(q)
                    or not METRIC.search(q)
                    or EXCLUDE.search(q)
                ):
                    continue
                choices.append(
                    {
                        "kind": "passage",
                        "source_check": "verified",
                        "locator": key,
                        "passage_id": UUID(loc["passage_id"]).hex,
                        "start": start,
                        "end": end,
                        "quote": q,
                        "explicit_null_wording": bool(NULL.search(q)),
                    }
                )
    # Prefer body text; reserve one slot for explicit null wording when present.
    choices.sort(key=lambda c: not c["locator"].startswith("body/"))
    negative = next((c for c in choices if c["explicit_null_wording"]), None)
    selected, seen_text, seen_locations = [], set(), set()
    for c in ([negative] if negative else []) + choices:
        key = " ".join(c["quote"].casefold().split())
        if key in seen_text or c["locator"] in seen_locations:
            continue
        seen_text.add(key)
        seen_locations.add(c["locator"])
        selected.append(c)
        if len(selected) == LIMIT:
            break
    return selected


def replay(study, root):
    from apps.curation.management.commands.evaluate_reviewed_screening import _frozen
    from apps.curation.management.commands.report_blind_readings import trace

    org = read(study / "organizer.json")
    if org["version"] != VERSION or org["study_id"] != digest(
        {k: org[k] for k in ("version", "seed", "papers")}
    ):
        raise ValueError("Invalid study identity")
    batches = defaultdict(list)
    seen = set()
    for p in org["papers"]:
        if not re.fullmatch(r"[0-9]+", p["pmid"]) or p["pmid"] in seen:
            raise ValueError("Invalid or repeated PMID")
        seen.add(p["pmid"])
        folder = batch_path(root, p["batch"])
        proof = read(study / (p["pmid"] + ".json"))
        sha = p["sha256"]
        if not re.fullmatch(r"[a-f0-9]{64}", sha) or (
            proof["version_id"],
            proof["sha256"],
            digest(proof),
        ) != (p["version_id"], sha, p["proof_sha256"]):
            raise ValueError("Invalid reading proof")
        blob = (folder / "sources/source-library/blobs" / sha[:2] / sha).read_bytes()
        if hashlib.sha256(blob).hexdigest() != sha:
            raise ValueError("Archived JATS hash differs")
        batches[p["batch"]].append((p, proof, select(proof, result_ranges(blob))))
    articles = []
    for batch, selections in batches.items():
        folder = batch_path(root, batch)
        records, _, _, _ = verified_batch(root, {"id": batch})
        _, dataset, predictions = _frozen(folder / "screening/qwen35-9b")
        for paper, proof, findings in selections:
            pmid = paper["pmid"]
            docs = [d for d in dataset["documents"] if str(d["pmid"]) == pmid]
            if docs and (
                len(docs) != 1
                or (str(UUID(docs[0]["version_id"])), docs[0]["source_sha256"])
                != (paper["version_id"], paper["sha256"])
            ):
                raise ValueError("Screening version mismatch")
            frozen_locs = {
                UUID(l["passage_id"]).hex: l
                for l in proof["locations"]
                if l["kind"] == "passage"
            }
            inputs = {
                UUID(r["id"]).hex: r
                for r in dataset["records"]
                if str(r["pmid"]) == pmid
            }
            for key, r in inputs.items():
                if (
                    not docs
                    or key not in frozen_locs
                    or (r["source_sha256"], r["locator"], r["text"])
                    != (
                        paper["sha256"],
                        frozen_locs[key]["locator"],
                        frozen_locs[key]["text"],
                    )
                ):
                    raise ValueError("Screening row identity or text mismatch")
            per_paper = [r for r in records if str(r["article"]["pmid"]) == pmid]
            for r in per_paper:
                if (str(UUID(r["version_id"])), r["source_sha256"]) != (
                    paper["version_id"],
                    paper["sha256"],
                ):
                    raise ValueError("Candidate identity mismatch")
                for a in r["anchors"]:
                    if a["purpose"] == "evidence":
                        loc = frozen_locs.get(UUID(a["passage_id"]).hex)
                        if (
                            loc is None
                            or a["locator"] != loc["locator"]
                            or not 0 <= a["start"] < a["end"] <= len(loc["text"])
                            or loc["text"][a["start"] : a["end"]] != a["quote"]
                        ):
                            raise ValueError("Candidate anchor differs from source")
            checked = [
                {**f, **trace(f, inputs, predictions, per_paper)} for f in findings
            ]
            articles.append(
                {
                    "pmid": pmid,
                    "pmcid": paper["pmcid"],
                    "version_id": paper["version_id"],
                    "source_sha256": paper["sha256"],
                    "batch": batch,
                    "stratum": paper["stratum"],
                    "findings": checked,
                }
            )

    def counts(rows):
        stages = Counter(f["stage"] for p in rows for f in p["findings"])
        return {
            "papers": len(rows),
            "papers_with_probes": sum(bool(p["findings"]) for p in rows),
            "sentences": sum(stages.values()),
            "explicit_null_wording": sum(
                f["explicit_null_wording"] for p in rows for f in p["findings"]
            ),
            "stage_counts": {k: stages[k] for k in STAGES},
        }

    return {
        "schema": RULE,
        "study_id": org["study_id"],
        "source": "deterministic_rule_simulation",
        "selection": "Explicit JATS Results/Findings sections or labelled abstract results; reporting/comparative wording and numeric metric. Up to three distinct paragraphs per article, one explicit null sentence prioritized. No model, candidate or screening signal in selection.",
        "comparison": "Character-interval overlap with archived candidate evidence, otherwise archived paragraph screening decision.",
        "human_gold": False,
        "semantic_recall": None,
        "summary": counts(articles),
        "by_stratum": {
            s: counts([p for p in articles if p["stratum"] == s])
            for s in sorted({p["stratum"] for p in articles})
        },
        "articles": sorted(articles, key=lambda p: p["pmid"]),
    }


def main():
    import json

    import django

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", required=True, type=Path)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT.parent)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.study.resolve()):
        parser.error("Use a private organizer path outside the reading pack")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    django.setup()
    report = replay(args.study, args.root)
    save_private(report, args.output)
    print(
        json.dumps({"summary": report["summary"], "by_stratum": report["by_stratum"]})
    )


if __name__ == "__main__":
    main()
