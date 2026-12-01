"""Group verified P-value cells by paper, table, and parent outcome or model headers."""

import re
from collections import defaultdict
from urllib.parse import quote

PRIORITIES = {
    1: "历史零候选，表内数值在正文段落未见",
    2: "已有处理记录，表内数值在正文段落未见",
    3: "历史零候选，表内数值见于正文段落",
    4: "已有处理记录，表内数值见于正文段落",
    5: "历史排除，仅供复验",
}


def priority(stratum, missing):
    if stratum == "excluded":
        return 5
    if missing:
        return 1 if stratum == "zero_candidates" else 2
    return 3 if stratum == "zero_candidates" else 4


def review_groups(papers):
    groups = []
    for paper in papers:
        for table in paper["tables"]:
            by_parent_headers = defaultdict(list)
            for cell in table["p_cells"]:
                parents = tuple(h["locator"] for h in cell["column_headers"][:-1])
                by_parent_headers[parents].append(cell)
            for cells in by_parent_headers.values():
                missing = sum(not c["magnitude_in_frozen_passages"] for c in cells)
                groups.append(
                    {
                        "paper": paper,
                        "table": table,
                        "cells": cells,
                        "missing": missing,
                        "priority": priority(paper["stratum"], missing),
                        "parent_headers": cells[0]["column_headers"][:-1],
                    }
                )
    return sorted(
        groups,
        key=lambda g: (
            g["priority"],
            -g["missing"],
            g["paper"]["pmid"],
            int(g["table"]["locator"].split(":")[1]),
            g["cells"][0]["cell"]["locator"],
        ),
    )


def table_url(pmc, table):
    if not re.fullmatch(r"PMC[1-9][0-9]*", pmc or ""):
        return None
    base = f"https://pmc.ncbi.nlm.nih.gov/articles/{pmc}/"
    return base + (
        "#" + quote(table["source_id"], safe="") if table["source_id"] else ""
    )


def group_rows(group):
    by_row = defaultdict(list)
    for cell in group["cells"]:
        by_row[cell["cell"]["locator"].rsplit("/c:", 1)[0]].append(cell)
    rows = []
    for cells in by_row.values():
        p_locs = {c["cell"]["locator"] for c in cells}
        neighbors = {
            n["cell"]["locator"]: n
            for c in cells
            for n in c["other_cells_on_source_row"]
            if n["cell"]["locator"] not in p_locs
        }
        rows.append(
            {
                "label": cells[0]["row_label"],
                "cells": cells,
                "neighbors": list(neighbors.values()),
            }
        )
    return rows
