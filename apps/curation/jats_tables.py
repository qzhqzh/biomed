"""Read-only, version-scoped projections of structured JATS source tables."""

from apps.curation.network import strip_namespaces, text, xml

TABLE_SCHEMA = "jats-source-table-v1"
MAX_ROWS = 2000
MAX_COLUMNS = 256
MAX_CELLS = 15000


def _table_wraps(article):
    pending = list(reversed(article))
    while pending:
        node = pending.pop()
        if node.tag == "table-wrap":
            yield node
        elif node.tag not in {"article", "sub-article", "response"}:
            pending.extend(reversed(node))


def _span(node, attr, remaining):
    value = node.get(attr, "1")
    if len(value) > 5 or not value.isascii() or not value.isdecimal():
        raise ValueError("表格合并范围无效。")
    count = int(value)
    if attr == "rowspan" and count == 0:
        return remaining
    if not 1 <= count <= remaining:
        raise ValueError("表格合并范围超过行组或列上限。")
    return count


def _row_groups(table):
    # Keep HTML row-group boundaries: rowspan cannot carry into the next tbody.
    pending = []
    for child in table:
        if child.tag == "tr":
            pending.append(child)
        elif child.tag in {"thead", "tbody", "tfoot"}:
            if pending:
                yield "tbody", pending
                pending = []
            yield child.tag, child.findall("tr")
    if pending:
        yield "tbody", pending


def _inline(node):
    runs = []

    def visit(el, style, depth):
        if depth > 40:
            raise ValueError("单元格标签嵌套过深。")
        if el.text:
            runs.append({"style": style, "value": el.text})
        for child in el:
            if child.tag in {"p", "title", "break", "list-item"}:
                runs.append({"style": "text", "value": " "})
            visit(child, child.tag if child.tag in {"sup", "sub"} else style, depth + 1)
            if child.tail:
                runs.append({"style": style, "value": child.tail})

    visit(node, "text", 0)
    value = " ".join("".join(r["value"] for r in runs).split())
    if any(r["style"] != "text" for r in runs):
        return {"text": value, "inline": runs}
    return {"text": value}


def _grid(table, locator):
    if any(
        n.tag in {"graphic", "inline-graphic", "math", "mml:math"}
        or (n is not table and n.tag == "table")
        for n in table.iter()
    ):
        raise ValueError("表内含图像、公式或嵌套表，暂不能完整呈现。")
    rows = []
    count = width = 0
    for group, nodes in _row_groups(table):
        if len(rows) + len(nodes) > MAX_ROWS:
            raise ValueError("表格超过可展开的行数。")
        occupied_until = {}
        for index, node in enumerate(nodes):
            row = len(rows) + 1
            column = 1
            cells = []
            for el in node:
                if el.tag not in {"td", "th"}:
                    continue
                while occupied_until.get(column, 0) >= row:
                    column += 1
                rowspan = _span(el, "rowspan", len(nodes) - index)
                colspan = _span(el, "colspan", MAX_COLUMNS)
                end_column = column + colspan - 1
                if end_column > MAX_COLUMNS or count >= MAX_CELLS:
                    raise ValueError("表格超过可展开的列数或单元格数量。")
                if any(
                    occupied_until.get(c, 0) >= row
                    for c in range(column, end_column + 1)
                ):
                    raise ValueError("表内存在重叠的合并单元格。")
                if rowspan > 1:
                    for c in range(column, end_column + 1):
                        occupied_until[c] = row + rowspan - 1
                cells.append(
                    {
                        "row": row,
                        "column": column,
                        "rowspan": rowspan,
                        "colspan": colspan,
                        "tag": el.tag,
                        **_inline(el),
                        "locator": f"{locator}/r:{row}/c:{column}",
                        "footnote_refs": [
                            rid
                            for x in el.iter("xref")
                            if x.get("ref-type") in {"fn", "table-fn"}
                            for rid in x.get("rid", "").split()
                        ],
                    }
                )
                width = max(width, end_column)
                column = end_column + 1
                count += 1
            rows.append({"number": row, "group": group, "cells": cells})
    if not count:
        raise ValueError("没有可定位的结构化行列。")
    return rows, width


def _footnotes(foot):
    if foot is None:
        return []
    notes = []
    if foot.text and foot.text.strip():
        notes.append({"id": None, "text": foot.text.strip()})
    for child in foot:
        if child.tag == "fn-group":
            notes.extend(_footnotes(child))
        else:
            notes.append({"id": child.get("id"), "text": _inline(child)["text"]})
        if child.tail and child.tail.strip():
            notes.append({"id": None, "text": child.tail.strip()})
    return notes


def project_tables(content):
    root = strip_namespaces(xml(content))
    article = root if root.tag == "article" else root.find(".//article")
    if article is None:
        raise ValueError("原文中未找到 JATS article。")
    result = []
    for number, wrap in enumerate(_table_wraps(article), 1):
        locator = f"table-wrap:{number}"
        item = {
            "number": number,
            "source_id": wrap.get("id"),
            "locator": locator,
            "label": text(wrap.find("label")),
            "caption": text(wrap.find("caption")),
            "footnotes": _footnotes(wrap.find("table-wrap-foot")),
            "rows": [],
            "columns": 0,
        }
        tables = [*wrap.findall("table"), *wrap.findall("alternatives/table")]
        try:
            if len(tables) != 1:
                raise ValueError("原表没有唯一的结构化表格，需核查原文件。")
            item["rows"], item["columns"] = _grid(tables[0], locator)
        except ValueError as exc:
            item["unavailable"] = str(exc)
        result.append(item)
    return result
