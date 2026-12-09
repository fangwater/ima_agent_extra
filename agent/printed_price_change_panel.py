"""Bind parallel spot and futures changes to one printed cell and its heading."""

from collections import Counter, defaultdict
from datetime import date
import re

import pymupdf

from .historical_comparison_structure import _contains, _mid, _normal, _number
from .historical_percentage_change import text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "printed-price-change-panel-v1"
DIAGNOSTIC = "comparison_frequency_not_explicit"
DATE_PENDING = "observation_date_unbound_in_price_change_panel"
DUPLICATE = "duplicate_visual_price_change_cell_pending"
CELL_UNBOUND = "visual_price_change_panel_cell_unbound"
FREQUENCIES = {"日变化": "dod", "周变化": "wow"}
COLUMNS = ("最新", *FREQUENCIES)
LABELS = {"现货": "品种", "期货": "合约"}
METRICS = {side + label: (side, label) for side in LABELS for label in FREQUENCIES}
ISSUE = re.compile(r"(20\d{2})[/-](\d{1,2})[/-](\d{1,2})")
OWNER = re.compile(r"(?P<name>[^()]+)\((?P<unit>[^()]+)\)")


def plausible(row, *, fresh=False):
    evidence = row.get("evidence") or {}
    return (row.get("kind") == "observed" and row.get("measure_type") == "absolute_change"
            and row.get("metric_category") == "price" and text(row.get("metric")) in METRICS
            and ((row.get("review_status") == "needs_code_repair" and DIAGNOSTIC in row.get("diagnostics", ()))
                 or (fresh and row.get("review_status") in {"ready_for_review", "needs_code_repair"}))
            and evidence.get("source_kind") == "visual_table_image")


def _coordinate(cell, axis):
    return _mid(cell["bbox"], axis)


def _lines(page):
    cells = []
    for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
        for line in block.get("lines", ()):
            literal = text("".join(span["text"] for span in line["spans"]))
            if literal and line["dir"][0] > .9999 and abs(line["dir"][1]) < .0001:
                cells.append({"text": literal, "bbox": _normal(page, line["bbox"])})
    bands = []
    for cell in sorted(cells, key=lambda c: _coordinate(c, 1)):
        if not bands or abs(_coordinate(cell, 1) - _coordinate(bands[-1][0], 1)) > .00125:
            bands.append([])
        bands[-1].append(cell)
    return [sorted(band, key=lambda c: _coordinate(c, 0)) for band in bands]


def _names(cells):
    return tuple(c["text"] for c in cells)


def price_cells(page):
    """Return native cells from physically separate, fully labeled price columns."""
    if page.rotation:
        return []
    bands = _lines(page)
    expected = tuple(label for h in LABELS.values() for label in (h, *COLUMNS))
    header_indices = [n for n, cells in enumerate(bands) if _names(cells) == expected]
    if not header_indices:
        return []
    prefix = [c for band in bands[:header_indices[0]] for c in band]
    titles = [c for c in prefix if re.fullmatch(r".{1,25}(?:早报|日报)", c["text"])]
    dates = [c for c in prefix if ISSUE.fullmatch(c["text"])]
    if (len(titles) != 1 or len(dates) != 1
            or abs(titles[0]["bbox"][3] - dates[0]["bbox"][1]) > .022
            or titles[0]["bbox"][2] >= dates[0]["bbox"][0]
            or any(re.search(r"数据截至|观察日|行情截至|数据日期", cell["text"]) for cell in prefix)):
        return []
    try:
        issue_date = date(*map(int, ISSUE.fullmatch(dates[0]["text"]).groups())).isoformat()
    except ValueError:
        return []
    result = []
    for n in header_indices:
        header = bands[n]
        labels = bands[n - 1] if n else []
        mid = (header[3]["bbox"][2] + header[4]["bbox"][0]) / 2
        if (_names(labels) != tuple(LABELS) or not _coordinate(labels[0], 0) < mid < _coordinate(labels[1], 0)
                or _coordinate(header[0], 1) - _coordinate(labels[0], 1) > .02):
            continue
        last = _coordinate(header[0], 1)
        for source in bands[n + 1:]:
            y = _coordinate(source[0], 1)
            if y - last > .012:
                break
            groups = ([c for c in source if _coordinate(c, 0) < mid],
                      [c for c in source if _coordinate(c, 0) >= mid])
            if any(cells and (len(cells) != 4 or not OWNER.fullmatch(cells[0]["text"])
                              or any(_number(c["text"]) is None or c["text"].endswith("%") for c in cells[1:]))
                   for cells in groups):
                break
            last = y
            for side, side_cell, heads, cells in zip(LABELS, labels, (header[:4], header[4:]), groups):
                if not cells or any(abs(_coordinate(a, 0) - _coordinate(b, 0)) > .018
                                    for a, b in zip(cells[1:], heads[1:])):
                    continue
                owner = cells[0]
                for i, label in enumerate(FREQUENCIES, 2):
                    result.append({"side": side, "side_cell": side_cell, "owner": owner, "heading": heads[i],
                                   "value": cells[i], "latest": cells[1], "title": titles[0], "issue_date": issue_date,
                                   "issue_date_cell": dates[0], "heading_label": label, "page_number": page.number + 1})
    return result


def _prove(row, cells):
    evidence = row["evidence"]
    boxes = evidence.get("bboxes") or []
    ids = evidence.get("block_ids") or []
    side, label = METRICS[text(row["metric"])]
    raw = text(row.get("raw_value_text"))
    owner = text(row.get("subject"))
    comparison = row.get("comparison_kind")
    if (len(boxes) != 1 or len(boxes[0]) != 4 or len(ids) != 1
            or row["page_number"] != evidence.get("page_number")
            or comparison != FREQUENCIES[label] or text(row.get("comparison_basis_text"))
            or _number(raw) is None or _number(raw) != _number(row.get("value"))
            or tuple(text(p) for p in row["quote"].split("|")) != (owner, text(row["metric"]), raw)
            or text(evidence.get("matched_text")) != text(row["quote"])):
        return None
    matched = []
    for cell in cells:
        if (cell["side"] == side and cell["heading_label"] == label and cell["owner"]["text"] == owner
                and cell["value"]["text"] == raw and OWNER.fullmatch(owner)["unit"] == text(row.get("unit"))
                and all(_contains(boxes[0], cell[k]["bbox"]) for k in ("owner", "heading", "value"))):
            matched.append(cell)
    if len(matched) != 1:
        return None
    cell = matched[0]
    raw_period = row.get("period_text") or ""
    issue = ISSUE.fullmatch(text(raw_period))
    if ((row.get("asof") or raw_period) and
            (not issue or text(raw_period) != cell["issue_date_cell"]["text"] or row.get("asof") != cell["issue_date"])):
        return None
    fields = {"comparison_kind": "explicit_reference", "comparison_basis_text": label,
              "diagnostics": list(dict.fromkeys([*(d for d in row["diagnostics"] if d != DIAGNOSTIC), DATE_PENDING])),
              "evidence": {**evidence, "printed_price_change_cell": cell}}
    if issue:
        prefix = f"[{raw_period}] "
        if not row["statement"].startswith(prefix):
            return None
        fields.update(asof=None, period_text=None, statement=row["statement"][len(prefix):])
    return {**row, **fields, "review_status": "needs_code_repair"}, {"rule": VERSION, "fields": fields, "cell": cell, "admission": False}


def select(rows, document, active_pages, visual_order, *, fresh=False, recognized=None):
    """Require a unique first visual request for any multiply materialized cell."""
    cells, claims = {}, defaultdict(list)
    for row in rows:
        number = row.get("page_number")
        if not plausible(row, fresh=fresh) or number not in active_pages or not 1 <= number <= len(document):
            continue
        if number not in cells:
            cells[number] = price_cells(document[number - 1])
        if cells[number] and recognized is not None:
            recognized.add(row["item_id"])
        if result := _prove(row, cells[number]):
            value = result[1]["cell"]["value"]
            key = number, *value["bbox"]
            claims[key].append((row, result))
    selected = {}
    for candidates in claims.values():
        if len(candidates) > 1:
            source = [visual_order.get((r["page_number"], r["evidence"]["block_ids"][0])) for r, _ in candidates]
            if None in source or len(source) != len(set(source)):
                continue
            first_index = source.index(min(source))
        else:
            first_index = 0
        row, (updated, proof) = candidates[first_index]
        proof["co_materialized_item_ids"] = sorted(r["item_id"] for r, _ in candidates if r is not row)
        selected[row["item_id"]] = updated, proof
    return selected


def reconcile(rows, pages, pdf, digest, visual_tasks):
    if not any(plausible(r, fresh=True) for r in rows):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Visual price panel PDF differs from the extraction source")
    order = recipe_order(visual_tasks)
    recognized = set()
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        selected = select(rows, doc, pages, order, fresh=True, recognized=recognized)
    copies = {iid for _, proof in selected.values() for iid in proof["co_materialized_item_ids"]}
    output = []
    for row in rows:
        iid = row["item_id"]
        if iid in selected:
            updated, proof = selected[iid]
            output.append({**updated, "printed_price_change_panel_proof": {**proof, "pdf_sha256": digest}})
        elif iid in recognized:
            marker = DUPLICATE if iid in copies else CELL_UNBOUND
            output.append({**row, "review_status": "needs_code_repair",
                           "diagnostics": list(dict.fromkeys([*row["diagnostics"], marker]))})
        else:
            output.append(row)
    return output


def recipe_order(tasks):
    order = [(t["page_number"], t["table_id"]) for t in tasks or () if t.get("mode") == "visual_table"]
    counts = Counter(order)
    return {key: i for i, key in enumerate(order) if counts[key] == 1}
