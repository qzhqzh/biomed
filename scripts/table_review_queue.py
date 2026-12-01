"""Render a ranked organizer checklist from verified table-audit records."""

import re
from collections import Counter
from html import escape

from apps.curation.table_review_groups import (
    PRIORITIES,
    group_rows,
    review_groups,
    table_url,
)


def md(value):
    value = escape(" ".join(str(value).split()), quote=False)
    return re.sub(r"([\\|`*_[\]~])", r"\\\1", value)


def locator(ref):
    return md(ref["locator"])


def field(cell):
    headers = " / ".join(md(h["text"]) for h in cell["column_headers"])
    source = cell["cell"]
    return f"{headers} = {md(source['text'])} (`{locator(source)}`)"


def render_group(group, anchor):
    paper, table = group["paper"], group["table"]
    pmid = paper["pmid"]
    model = " / ".join(md(h["text"]) for h in group["parent_headers"])
    name = f"PMID {pmid} · {md(table['label'] or table['locator'])}"
    if model:
        name += " · " + model
    url = table_url(paper.get("pmcid"), table)
    rows = group_rows(group)
    lines = [
        f'<a id="{anchor}"></a>',
        "",
        f"### {name}",
        "",
        (
            f"优先级 {group['priority']} · {PRIORITIES[group['priority']]}。"
            f"共 {len(rows)} 个原表行，{len(group['cells'])} 处 P 值，"
            f"其中 {group['missing']} 处的数值在冻结段落未见。"
        ),
        "",
        md(table["caption"]) or "原表未附题注。",
        "",
        f"冻结版本 `{md(paper['version_id'])}`，原表位置 `{locator(table)}`。"
        + (
            f" [打开出版原表]({url})"
            if url
            else f" [文献条目](https://pubmed.ncbi.nlm.nih.gov/{pmid}/)"
        ),
        "",
        "按原表行核读，同一行可有多个比较。",
        "",
        "| 原表行及行名 | P 值列、原值和位置 | 同行其他原始列和位置 |",
        "| --- | --- | --- |",
    ]
    for row in rows:
        stub = row["label"]
        tests = "<br>".join(
            field(c)
            + (
                "（正文数值未见）"
                if not c["magnitude_in_frozen_passages"]
                else "（正文数值已见）"
            )
            for c in row["cells"]
        )
        others = "<br>".join(field(c) for c in row["neighbors"]) or "—"
        lines.append(f"| {md(stub['text'])} (`{locator(stub)}`) | {tests} | {others} |")
    if table["footnotes"]:
        lines.extend(["", "原表脚注", ""])
        lines.extend(
            "- " + md(note["text"]) for note in table["footnotes"] if note["text"]
        )
    return lines


def render_queue(report):
    sections = [("冻结核读队列", report["papers"])]
    if report.get("separate_batch"):
        sections.append(("非重叠批次复验队列", report["separate_batch"]["papers"]))
    lines = [
        "# 组织者表格核读清单",
        "",
        (
            "先核对人群、结局、模型、参考组和脚注，再决定可记录的独立发现。"
            "每组对应一篇论文的一张原表，遇到明确的上层模型或结局列头时再分组。"
            "“正文数值未见”按冻结段落内的十进制数值判断，未使用显著性阈值。"
        ),
        "",
    ]
    for section, (title, papers) in enumerate(sections, 1):
        groups = review_groups(papers)
        counts = Counter(g["priority"] for g in groups)
        lines.extend(
            [
                f"## {title}",
                "",
                (
                    f"{len(papers)} 篇来源，{len({g['paper']['pmid'] for g in groups})} 篇有线索，"
                    f"共 {len(groups)} 个核读组。"
                ),
                "",
            ]
        )
        for rank, label in PRIORITIES.items():
            if counts[rank]:
                lines.append(f"- 优先级 {rank} · {label} · {counts[rank]} 组")
        if groups:
            lines.extend(["", "按优先级打开原表", ""])
        for i, g in enumerate(groups, 1):
            paper, table = g["paper"], g["table"]
            suffix = " / ".join(md(h["text"]) for h in g["parent_headers"])
            label = f"PMID {paper['pmid']} · {md(table['label'] or table['locator'])}"
            if suffix:
                label += " · " + suffix
            lines.append(
                f"{i}. [{label}](#review-{section}-{i}) · 优先级 {g['priority']} · 正文未见数值 {g['missing']} 处"
            )
        for i, group in enumerate(groups, 1):
            lines.extend(["", *render_group(group, f"review-{section}-{i}")])
        lines.append("")
    return "\n".join(lines) + "\n"
