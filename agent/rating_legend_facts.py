"""Identify a rating legend at its printed location before admitting market facts."""

import re
import unicodedata

import pymupdf

from .luna_digest_v2_router import bind_quote_to_page
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "rating-legend-facts-v1"
VERSION_KEY = "rating_legend_fact_version"
DISPOSITION = "exclude_rating_definition_from_market_facts"
_SCORE = re.compile(r"趋势强度取值范围为【(-\d+),(\d+)】区间整数[。.]?")
_RANGE_STATEMENT = re.compile(
    r"(?:报告说明|注释说明|报告)?趋势强度取值(?:范围)?为(?:【|\[)?(-\d+)(?:至|,)(\d+)(?:】|\])?"
    r"(?:的?(?:区间)?整数)?[。.]?"
)
_RATINGS = ({"强烈看多", "强烈看涨"}, {"看多", "看涨"}, {"震荡"}, {"看空", "看跌"}, {"强烈看空", "强烈看跌"})
_HORIZONS = ("短期", "中短期", "中长期", "长期")
_MOVE = re.compile(r"(?:上涨|下跌|振幅)[+\-\d.%]+(?:以上|以内|以下)?")
_METRICS = {"走势幅度评级标准", "评级对应的预期价格变动幅度", "价格涨跌幅评级区间", "预期价格涨跌幅区间",
            "expectedpricemovementrange"}
_BINDING = ("page_number", "source_kind", "block_ids", "matched_text", "bboxes")


def _text(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value or "")).replace("–", "-").casefold()


def _grid_candidate(row):
    return ((row.get("evidence") or {}).get("source_kind") == "table_cell"
            and _text(row.get("metric")) in _METRICS and _MOVE.fullmatch(_text(row.get("quote"))) is not None)


def _box(rect, page):
    return [round(v / (page.rect.height if i % 2 else page.rect.width), 6) for i, v in enumerate(rect)]


def _grid_definition(table, physical):
    rows = table.get("rows", [])
    indices = [i for i, row in enumerate(rows) if any(c and _text(c.get("text")) for c in row)]
    if len(indices) != 6 or not all(len(rows[i]) == 5 and all(isinstance(c, dict) for c in rows[i]) for i in indices):
        return None
    values = [[_text(c.get("text")) for c in rows[i]] for i in indices]
    if (values[0][0] != "走势评级"
            or any(not re.fullmatch(label + r"\([\d-]+个月(?:以内|以上)?\)", h)
                   for label, h in zip(_HORIZONS, values[0][1:]))):
        return None
    for row, ratings in zip(values[1:], _RATINGS):
        if row[0] not in ratings or len(set(row[1:])) != 1 or not _MOVE.fullmatch(row[1]):
            return None
    table_box = table.get("bbox")
    if not table_box or len(table_box) != 4:
        return None
    titles = []
    for line in physical.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
        for part in line.get("lines", ()):
            title = "".join(s["text"] for s in part["spans"]).strip()
            if title != "评级说明":
                continue
            rect = _box(part["bbox"], physical)
            if -.003 <= table_box[1] - rect[3] <= .055 and abs(table_box[0] - rect[0]) <= .04:
                titles.append({"text": title, "bbox": rect})
    if len(titles) == 1:
        return {"heading": titles[0], "table_bbox": table_box, "grid": values, "physical_rows": indices}
    return None


def _grid_proof(row, tables):
    evidence = row["evidence"]
    ids = evidence.get("block_ids", [])
    if len(ids) != 1 or ids[0] not in tables:
        return None
    table, legend = tables[ids[0]]
    ri, ci = evidence.get("row"), evidence.get("column")
    if not (legend and type(ri) is int and type(ci) is int and ri in legend["physical_rows"][1:] and 1 <= ci <= 4):
        return None
    cell = table["rows"][ri][ci]
    raw = row["quote"]
    if (not cell.get("bbox") or evidence.get("bboxes") != [cell["bbox"]] or cell.get("text", "").strip() != raw
            or raw != evidence.get("matched_text") or raw != row.get("raw_value_text")
            or row.get("subject") not in _RATINGS[legend["physical_rows"].index(ri) - 1] | {"Market trend", "Market price"}
            or row.get("unit") != "%" or not row.get("period_text")
            or row.get("statement") != f"[{row['period_text']}] {row['subject']} {row['metric']}: {raw} (%)"):
        return None
    return {**legend, "table_id": table["id"], "row": ri, "column": ci, "cell": cell}


def _note_proof(row, page, physical):
    quote = _SCORE.fullmatch(_text(row.get("quote")))
    statement = _RANGE_STATEMENT.fullmatch(_text(row.get("statement")))
    if (row.get("comparison_kind") not in {None, "unknown"} or not quote or not statement or quote.groups() != statement.groups() or row.get("period_text")
            or _text(row.get("raw_value_text")).strip("【】[]") != ",".join(quote.groups())):
        return None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in {"native_block", "ocr_line"} or len(evidence.get("bboxes", [])) != 1:
        return None
    rebound = bind_quote_to_page(row["quote"], page, allow_elision=False)
    if not rebound or any(rebound.get(k) != evidence.get(k) for k in _BINDING):
        return None
    note = _text(evidence.get("matched_text")).lstrip("*")
    if not note.startswith("注:" + quote[0].rstrip("。.")):
        return None
    if evidence["source_kind"] == "native_block":
        # Confirm the defining sentence is physically printed at the archived block.
        rect = evidence["bboxes"][0]
        clip = pymupdf.Rect(*[v * (physical.rect.height if i % 2 else physical.rect.width)
                              for i, v in enumerate(rect)]) + (-1, -1, 1, 1)
        if ("注:" + quote[0].rstrip("。.")) not in _text(physical.get_textbox(clip)):
            return None
    return {"definition": note, "lower": quote[1], "upper": quote[2], "evidence": rebound}


def exclude_legends(facts, pages, pdf, pdf_digest, *, initial):
    states = {"needs_code_repair", "ready_for_review"} if initial else {"needs_code_repair"}
    candidates = [r for r in facts if r.get("review_status") in states and r.get("page_number") in pages
                  and r.get("asof") is None and r.get("comparison_basis_text") is None
                  and r.get("comparison_kind") in {None, "unknown", "explicit_reference"} and not r.get("review_reason")
                  and (r.get("evidence") or {}).get("page_number") == r["page_number"]
                  and (_grid_candidate(r) or _SCORE.fullmatch(_text(r.get("quote"))))]
    if not candidates:
        return facts, []
    pdf = local_path(pdf)
    if sha256(pdf) != pdf_digest:
        raise ValueError("Rating legend source PDF checksum differs")
    excluded = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        for n in sorted({r["page_number"] for r in candidates}):
            physical = source[n - 1]
            if physical.rotation:
                continue
            page = pages[n]
            group = [r for r in candidates if r["page_number"] == n]
            tables = {}
            if any(_grid_candidate(r) for r in group):
                for table in page.get("tables", []):
                    tid = table["id"]
                    tables[tid] = (table, None if tid in tables else _grid_definition(table, physical))
            for row in group:
                proof = (_grid_proof(row, tables) if _grid_candidate(row) else _note_proof(row, page, physical))
                if proof:
                    excluded[row["item_id"]] = {
                        "item": row, "reason": DISPOSITION, "rule_version": VERSION,
                        "evidence": row["evidence"], "proof": {**proof, "pdf_sha256": pdf_digest, "page_number": n},
                    }
    return [r for r in facts if r["item_id"] not in excluded], list(excluded.values())
