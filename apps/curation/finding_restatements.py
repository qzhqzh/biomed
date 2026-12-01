"""Read-only source-sentence comparisons within a frozen article version."""

import re
import unicodedata
from collections import defaultdict
from itertools import product

from apps.curation.knowledge_storage import digest

RULE_VERSION = "source-restatement.1"
OUTCOMES = ("repeated_wording", "shared_estimate", "interval_difference")
PROSE = re.compile(r"(?:^|/)(?:abstract|body)(?:/[^/]*)*/p:\d+$")
ATTRIBUTED = re.compile(
    r"\b(?:et al|previous(?:ly)?|prior stud(?:y|ies)|other stud(?:y|ies)|"
    r"published stud(?:y|ies)|reported by|cited|external cohort)\b",
    re.IGNORECASE,
)
PUNCT = str.maketrans(
    {"‐": "-", "‑": "-", "–": "-", "—": "-", "−": "-", "≥": ">=", "≤": "<="}
)
TOKENS = re.compile(r"\d+(?:\.\d+)?|[^\W\d_]+|[^\w\s]", re.UNICODE)
LEADING = re.compile(
    r"^(?:however|furthermore|moreover|in addition),\s+", re.IGNORECASE
)
NUMBER = r"\d+(?:\.\d+)?"
LEVEL = r"(?P<level>\d+(?:\.\d+)?)\s*%\s*CI"
EFFECT = r"(?P<measure>OR|HR|RR)\b"
# All four annotated components must occur together. Do not infer missing 95%
# levels or assign an unlabelled interval to the closest number in a paragraph.
INTERVAL = rf"(?P<lo>{NUMBER})\s*(?:-|to|,)\s*(?P<hi>{NUMBER})(?!\d|\.\d)"
ESTIMATE = (
    re.compile(
        rf"\b{EFFECT}[\s:=]*(?P<value>{NUMBER})[\s;,([]+{LEVEL}[\s\]:=(]*{INTERVAL}"
    ),
    re.compile(
        rf"\b{EFFECT}\s*[(\[]{LEVEL}[)\]]\s*[=:]?\s*(?P<value>{NUMBER})\s*[(\[]{INTERVAL}"
    ),
)

# The evidence for the endpoint and exposure must appear in each sentence.
# Boilerplate about the study or generic effect names provides no such evidence.
GENERIC_TERMS = """in of the to a an with without among all for on and or by at from vs versus
patients patient participants participant groups group cohort arm were was had have has
years year month months confidence interval ci hr rr odds ratio risk hazard rate
estimated adjusted severe overall original study those adults population grades grade"""
GENERIC = frozenset(GENERIC_TERMS.split())


def _text(value):
    return unicodedata.normalize("NFKC", value).translate(PUNCT)


def _wording(sentence):
    text = LEADING.sub("", _text(sentence).strip())
    # Preserve case-sensitive units (e.g. mM vs mm) and comparator order.
    text = re.sub(
        r"^(?:In|The|At|Among|From|For|We)\b", lambda m: m.group().lower(), text
    )
    return tuple(TOKENS.findall(text.rstrip(".!?")))


def _terms(text):
    words = set(re.findall(r"[^\W\d_]+", _text(text).casefold().replace("non-", "non")))
    return {word for word in words - GENERIC if len(word) >= 3}


def _qualifiers(sentence):
    text = _text(sentence).casefold()
    times = set(re.findall(r"\b(\d+(?:\.\d+)?)[ -]?(day|week|month|year)s?\b", text))
    arms = set(
        re.findall(r"\b(?:female|male|pediatric|adult|elderly|placebo|control)\b", text)
    )
    models = set()
    if re.search(r"\b(?:unadjusted|univariable|univariate|crude)\b", text):
        models.add("unadjusted")
    if re.search(r"\b(?:adjusted|adjustment|multivariable|multivariate)\b", text):
        models.add("adjusted")
    negated = bool(re.search(r"\b(?:not|never|no association|no difference)\b", text))
    return times, arms, models, negated


def _qualifiers_agree(left, right):
    for a, b in zip(left[:3], right[:3]):
        if a and b and a != b:
            return False
    return left[3] == right[3]


def _effects(sentence):
    text = _text(sentence)
    for term, code in (
        ("confidence interval", "CI"),
        ("odds ratio", "OR"),
        ("hazard ratio", "HR"),
        ("risk ratio", "RR"),
        ("relative risk", "RR"),
    ):
        text = re.sub(rf"\b{term}\b", code, text, flags=re.IGNORECASE)
    text = re.sub(r"\b(OR|HR|RR|CI)\s*\[\1\]", r"\1", text)
    return {
        tuple(m.group(k) for k in ("measure", "value", "level", "lo", "hi"))
        for pattern in ESTIMATE
        for m in pattern.finditer(text)
    }


def _candidate_signature(record):
    result = record["results"][0]
    # Group order, units, timepoints and qualifiers in the structured value are
    # retained. Missing vs supplied context never matches.
    return digest(
        [
            record["cross_passage_context_sha256"],
            *[list(_wording(result[k])) for k in ("group", "measure", "value")],
        ]
    )


def cross_passage_suggestions(passages, anchors, sentence_break):
    """Compare a verified result sentence to other prose in the same source.

    Candidate pairs additionally require two anchor spans and identical
    structured result/context. Estimator overlap is a separate reading aid.
    """
    if not anchors:
        return []
    sentences = {}
    wording_index = defaultdict(list)
    effect_index = defaultdict(list)
    for pid, passage in passages.items():
        if not PROSE.search(passage["locator"]):
            continue
        start = 0
        text = passage["text"]
        bounds = [(m.start(), m.end()) for m in sentence_break.finditer(text)]
        for end, following in [*bounds, (len(text), len(text))]:
            sentence = text[start:end]
            span = (pid, start, end)
            start = following
            if not re.search(r"\d", sentence) or ATTRIBUTED.search(sentence):
                continue
            wording = _wording(sentence)
            effects = _effects(sentence)
            sentences[span] = (
                wording,
                effects,
                _terms(sentence),
                _qualifiers(sentence),
            )
            wording_index[wording].append(span)
            for effect in effects:
                effect_index[effect[:3]].append((span, effect))
    by_span = defaultdict(list)
    links = {}
    for record, key in anchors:
        left = (key["passage_id"], key["start"], key["end"])
        if left not in sentences or record["scope"] != "original-study":
            continue
        by_span[left].append(record)
        wording, effects, left_terms, qualifiers = sentences[left]
        result = record["results"][0]
        refs = [(other, "repeated_wording", ()) for other in wording_index[wording]]
        endpoint = _terms(result["measure"])
        group = _terms(result["group"])
        for effect in effects & _effects(result["value"]):
            for other, compared in effect_index[effect[:3]]:
                right_terms = sentences[other][2]
                if not _qualifiers_agree(qualifiers, sentences[other][3]):
                    continue
                if (
                    not endpoint
                    or not group
                    or not (endpoint | group) <= left_terms & right_terms
                ):
                    continue
                if effect == compared:
                    refs.append((other, "shared_estimate", effect))
                elif sum(a == b for a, b in zip(effect[3:], compared[3:])) == 1:
                    refs.append((other, "interval_difference", effect[:3]))
        for right, kind, stat in refs:
            if left[0] == right[0] or (
                kind != "repeated_wording" and wording == sentences[right][0]
            ):
                continue
            spans = tuple(
                sorted((left, right), key=lambda s: (passages[s[0]]["ordinal"], s))
            )
            entry = links.setdefault((spans, kind, stat), defaultdict(set))
            entry[left].add(record["group_id"])
    outputs = []
    for (spans, kind, stat), involved in sorted(links.items()):
        sources = []
        for pid, start, end in spans:
            span = (pid, start, end)
            quote = passages[pid]["text"][start:end]
            sources.append(
                {
                    "passage_id": pid,
                    "locator": passages[pid]["locator"],
                    "start": start,
                    "end": end,
                    "quote_sha256": digest(quote),
                    "member_ids": sorted(involved[span]),
                }
            )
        pairs = []
        if kind == "repeated_wording":
            for a, b in product(by_span[spans[0]], by_span[spans[1]]):
                if _candidate_signature(a) == _candidate_signature(b):
                    pairs.append(sorted([a["group_id"], b["group_id"]]))
        outputs.append(
            {
                "kind": kind,
                "sources": sources,
                "candidate_pairs": sorted(pairs),
                "statistic": list(stat),
            }
        )
    return outputs
