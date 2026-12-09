"""Verify a daily rating in its contract row and the report issue on page one."""

from datetime import date
import re

import pymupdf

from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import normalize_binding_text as text
from .outlook_claim_cells import _contains, _same_row, _words
from .price_read_protection import OUTLOOK_ROW_PENDING, PRODUCT_CONFLICT
from .product_outlook_grid import _whole_cell, read_grid
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK, _bbox
from .view_driver_cells import _ROW_TARGETS

VERSION = "contract-outlook-grid-v1"
PENDING_REASON = "outlook_rating_row_corrected_awaiting_semantic_review"
UNPROVED_TAGS = "outlook_row_driver_tags_unproved"
UNPROVED_STATEMENT = "outlook_row_statement_unproved"
_DAILY_TRENDS = ("期货品种", "主力合约", "趋势", "阻力位", "支撑位", "重点备注")
_PERIOD_GRID = ("品种", "短期", "中期", "日内", "观点参考")
_RATINGS = {
    "震荡": ({"range", "flat"}, "range"),
    "宽幅震荡": ({"range"}, "range"),
    "偏强震荡": ({"up", "range"}, "bullish"),
    "震荡偏强": ({"up", "range"}, "bullish"),
    "偏弱震荡": ({"down", "range"}, "bearish"),
    "震荡偏弱": ({"down", "range"}, "bearish"),
    "上涨": ({"up"}, "bullish"),
    "下跌": ({"down"}, "bearish"),
}
_DAILY_TEXT = frozenset({"日内", "今日", "今日期货主力合约"})
_CONTEXT_PRODUCTS = re.compile(r"铜矿|铜精矿|精铜|电解铜|铜现货|废铜|伦铜|美铜|锗")
_COVER_DAY = re.compile(r"(?P<year>20\d{2})年(?P<month>\d{1,2})月(?P<day>\d{1,2})日")
_DEPARTMENT = re.compile(r"^.{2,22}(?:早报|晨报|日报)(?:[（(])?.+(?:[）)])?$")
_CONTRACT = re.compile(r"[A-Z]{1,3}[0-9]{3,4}", re.I)
_SOURCE_KINDS = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_SHORT_ISSUE = re.compile(r"(?:早报|晨报|日报)(?:[（(])?(?P<day>20\d{6})(?:[）)])?$")


def _instrument(label):
    normalized = text(label or "")
    return None if _CONTEXT_PRODUCTS.search(normalized) else _ROW_TARGETS.get(normalized.casefold())


def _detect_issue(page, *, separate_day):
    days = []
    for block in page.get_text("dict")["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            value = text("".join(span["text"] for span in line["spans"]))
            for token in _COVER_DAY.finditer(value):
                days.append((token, value, line["bbox"]))
    if len(days) != 1:
        return None
    token, line, box = days[0]
    if (separate_day and line != token[0]) or (not separate_day and not _DEPARTMENT.fullmatch(line)):
        return None
    try:
        issue = date(int(token["year"]), int(token["month"]), int(token["day"]))
    except ValueError:
        return None
    return {"day": issue.isoformat(), "printed_text": line, "bbox": _bbox(box, page)}, box


def _signature(physical, name):
    label = text(name or "")
    if not label:
        return {}
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", label):
        return None
    owner = re.compile(rf"^(?:研究员[:：])?{re.escape(label)}(?:期货)?投资咨询(?:从业)?资格号[:：]Z[0-9]{{6,9}}")
    matches = []
    for block in physical.get_text("dict")["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            value = text("".join(span["text"] for span in line["spans"]))
            if token := owner.match(value):
                matches.append({"printed_signature": token[0], "bbox": _bbox(line["bbox"], physical)})
    return matches[0] if len(matches) == 1 else None


def _statement_matches(row, rating):
    value = text(row.get("statement") or "").rstrip("。")
    for owner in (row.get("target_product"), row.get("subject")):
        if not owner:
            continue
        front = rf"{re.escape(text(owner))}(?:期货|期价|价格|价)?"
        period = r"(?:今日(?:日内)?|日内)"
        if re.fullmatch(rf"(?:{front}{period}|{period}{front})(?:预计|将|将会)?{re.escape(rating)}", value):
            return True
    return False


def surface(row):
    target = _instrument(row.get("target_product"))
    quote = text(row.get("quote") or "")
    binding = row.get("evidence") or {}
    return (
        row.get("review_status") == "needs_code_repair"
        and PRODUCT_CONFLICT in (row.get("diagnostics") or ())
        and row.get("kind") == "forecast" and row.get("assertion_role") == "forecast_or_view"
        and row.get("attribution_kind") == "author"
        and row.get("stance_type") == "price_outlook" and row.get("topic_slot") == "price"
        and row.get("strategy_action") == "none" and row.get("horizon_bucket") == "daily"
        and row.get("horizon_text") in _DAILY_TEXT and not row.get("driver_tags")
        and row.get("price_level") in {None, "unknown"}
        and not any(row.get(k) for k in ("horizon_start", "horizon_end", "condition_text",
                                        "long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone"))
        and target and target == _instrument(row.get("subject"))
        and quote in _RATINGS and _statement_matches(row, quote)
        and binding.get("source_kind") in _SOURCE_KINDS and bool(binding.get("bboxes"))
    )


def _contract(product, value, *, embedded):
    if not value:
        return None
    name = text(value)
    month = None
    if embedded:
        if not (suffix := re.fullmatch(r"(?P<name>.+?)(?P<month>\d{3,4})", name)):
            return None
        if _instrument(suffix["name"]) != product:
            return None
        month = suffix["month"]
    symbol = PRODUCT_CATALOG.get(product, {}).get("symbol", "").upper()
    if not re.fullmatch(r"[A-Z]{1,3}", symbol):
        return None
    if not embedded:
        match = re.fullmatch(rf"{re.escape(symbol)}(\d{{3,4}})", name, re.I)
        if not match:
            return None
        month = match[1]
    if not 1 <= int(month[-2:]) <= 12:
        return None
    return symbol + month


def _target_rows(values, product, *, embedded):
    for index, cells in enumerate(values[1:], 1):
        label = text(cells[0] or "")
        if embedded:
            label = re.sub(r"\d{3,4}$", "", label)
        if _instrument(label) == product:
            yield index


def _reproduce_raw_binding(row, physical):
    archive = row["evidence"]
    if archive.get("page_number") != row["page_number"]:
        return False
    width, height = physical.rect.width, physical.rect.height
    crops = [
        physical.get_textbox((x0 * width - .35, y0 * height - .35, x1 * width + .35, y1 * height + .35))
        for x0, y0, x1, y1 in archive["bboxes"]
    ]
    return text("".join(crops)) == text(archive.get("matched_text") or "")


def _layouts(physical):
    for table in physical.find_tables().tables:
        values = table.extract()
        first = tuple(text(cell or "") for cell in values[0]) if values else ()
        if first == _DAILY_TRENDS:
            yield table, values, "printed_main_contract_daily_trend"
        elif first[:len(_PERIOD_GRID)] == _PERIOD_GRID and all(not x for x in first[len(_PERIOD_GRID):]):
            yield table, values, "printed_contract_daily_horizon"


def proof(row, physical, *, expected_issue=None, cache=None):
    """Prove the intended row without editing historical direction or contract fields."""
    if (not surface(row) or physical.rotation or row["page_number"] != 1
            or physical.number != 0 or not _reproduce_raw_binding(row, physical)):
        return None
    cache = {} if cache is None else cache
    key = ("contract_layouts", physical.number)
    if key not in cache:
        cache[key] = list(_layouts(physical))
    layouts = cache[key]
    if len(layouts) != 1:
        return None
    table, values, layout = layouts[0]
    embedded = layout == "printed_contract_daily_horizon"
    date_source = _detect_issue(physical, separate_day=not embedded)
    if not date_source:
        return None
    issue, date_box = date_source
    if (expected_issue and issue["day"] != str(expected_issue)) or _contains(table.bbox, date_box):
        return None
    signature = _signature(physical, row.get("attribution_name"))
    if signature is None:
        return None
    words = _words(physical)
    if embedded:
        if not re.search(r"时间周期说明[:：]短期为一周以内、中期为两周至一月", text(physical.get_text())):
            return None
    elif not re.search(r"期货行情前瞻要点.*?预期今日期货主力合约行情走势", text(physical.get_text())):
        return None
    product = _instrument(row["target_product"])
    matches = list(_target_rows(values, product, embedded=embedded))
    if len(matches) != 1:
        return None
    index = matches[0]
    row_cells = values[index]
    rating_col = 3 if embedded else 2
    contract_col = 0 if embedded else 1
    quote = text(row["quote"])
    contract = _contract(product, row_cells[contract_col], embedded=embedded)
    if not contract or quote != text(row_cells[rating_col] or ""):
        return None
    declared_contract = row.get("contract")
    if declared_contract and (not _CONTRACT.fullmatch(declared_contract) or declared_contract.upper() != contract):
        return None
    directions, implication = _RATINGS[quote]
    if row.get("price_direction") not in directions or row.get("price_implication") != implication:
        return None
    rects = table.rows[index].cells
    if not all(rects[j] and _same_row(rects[0], rects[j]) for j in (0, contract_col, rating_col)):
        return None
    absolute_anchor = rects[rating_col]
    suspect = row["evidence"]["bboxes"]
    width, height = physical.rect.width, physical.rect.height
    if any(_contains((x0 * width, y0 * height, x1 * width, y1 * height), absolute_anchor)
           for x0, y0, x1, y1 in suspect):
        return None
    cells = {}
    for key, i, j in (
        ("product_header", 0, 0), ("rating_header", 0, rating_col),
        ("product", index, 0), ("rating", index, rating_col),
        *(() if embedded else (("contract_header", 0, contract_col), ("contract", index, contract_col))),
    ):
        cells[key] = _whole_cell(physical, words, table.rows[i].cells[j], values[i][j], f"p1-daily-outlook-r{i}c{j}")
    if not all(cells.values()):
        return None
    return {
        "rule_version": VERSION, "layout": layout, "page_number": 1, "issue": issue, "target": product,
        "contract_from_source": contract, "raw_contract": declared_contract, "rating": quote,
        "printed_implication": implication, "cells": cells, "original_binding": row["evidence"],
        "printed_signature": signature, "admission": False,
    }


def short_term_surface(row):
    target = _instrument(row.get("target_product"))
    evidence = row.get("evidence") or {}
    rating = text(row.get("quote") or "")
    return (
        row.get("review_status") == "needs_code_repair"
        and PRODUCT_CONFLICT in (row.get("diagnostics") or ())
        and row.get("stance_type") == "price_outlook" and row.get("topic_slot") == "price"
        and row.get("kind") == "forecast" and row.get("assertion_role") == "forecast_or_view"
        and row.get("attribution_kind") == "author" and row.get("strategy_action") == "none"
        and row.get("horizon_bucket") == "short_term" and row.get("horizon_text") in {"短期", "短期判断"}
        and not any(row.get(k) for k in ("contract", "condition_text", "horizon_start", "horizon_end",
                                        "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg"))
        and target and target == _instrument(row.get("subject")) and rating in _RATINGS
        and evidence.get("source_kind") in _SOURCE_KINDS and bool(evidence.get("bboxes"))
    )


def _short_term_issue(cover):
    if cover.rotation:
        return None
    hits = []
    competing = set()
    for block in cover.get_text("dict")["blocks"]:
        if block["type"] != 0:
            continue
        for line in block["lines"]:
            value = text("".join(span["text"] for span in line["spans"]))
            if token := _SHORT_ISSUE.search(value):
                hits.append((token["day"], value, line["bbox"]))
            if explicit := _COVER_DAY.fullmatch(value):
                competing.add(f"{int(explicit['year']):04d}{int(explicit['month']):02d}{int(explicit['day']):02d}")
    if len(hits) != 1:
        return None
    day, line, box = hits[0]
    if competing - {day}:
        return None
    try:
        issue = date(int(day[:4]), int(day[4:6]), int(day[6:8]))
    except ValueError:
        return None
    return {"day": issue.isoformat(), "printed_text": line, "page_number": 1, "bbox": _bbox(box, cover)}


def proof_short_term(row, physical, *, expected_issue=None, cache=None):
    """Prove the short-term rating row while leaving commentary to review."""
    if (not short_term_surface(row) or physical.rotation or physical.number + 1 != row["page_number"]
            or not _reproduce_raw_binding(row, physical)):
        return None
    issue = _short_term_issue(physical.parent[0])
    if not issue or (expected_issue and issue["day"] != str(expected_issue)):
        return None
    cache = {} if cache is None else cache
    key = ("short_grid", physical.number)
    if key not in cache:
        cache[key] = read_grid(physical)
    grid = cache[key]
    if not grid or row.get("attribution_name") not in {None, grid["owner"]}:
        return None
    target = _instrument(row["target_product"])
    groups = grid["rows"].get(target, [])
    if len(groups) != 1 or not groups[0]:
        return None
    entry = groups[0]
    rating = text(row["quote"])
    directions, implication = _RATINGS[rating]
    if (entry["rating"]["text"] != rating or row.get("price_direction") not in directions
            or row.get("price_implication") != implication):
        return None
    left, top, right, bottom = entry["rating"]["bbox"]
    if any(a - .001 <= left < right <= c + .001 and b - .001 <= top < bottom <= d + .001
           for a, b, c, d in row["evidence"]["bboxes"]):
        return None
    logic = (entry.get("logic") or {}).get("text", "")
    unverified_tags = [tag for tag in row.get("driver_tags") or () if tag not in logic and tag != entry["product"]["text"]]
    sentence = text(row["statement"]).rstrip("。")
    prefixes = {"", text(row["target_product"]), text(row["subject"]), entry["product"]["text"]}
    exact_rating = {prefix + price + period + rating for prefix in prefixes
                    for price in (("",) if not prefix else ("", "价格", "价", "期价")) for period in ("短期", "短期判断")}
    # A different clause may be recoverable in a later scoped review. Do not
    # infer that a substring of the source logic proves every summary claim.
    unsupported_statement = sentence not in exact_rating and (not logic or sentence != logic.rstrip("。"))
    return {
        "rule_version": VERSION, "layout": "printed_product_short_term_rating", "page_number": row["page_number"],
        "issue": issue, "target": target, "contract_from_source": None, "raw_contract": row.get("contract"),
        "rating": rating, "printed_implication": implication,
        "cells": {"product_header": grid["headers"]["product_header"], "rating_header": grid["headers"]["horizon_header"],
                  "product": entry["product"], "rating": entry["rating"],
                  **({"logic_header": grid["headers"]["logic_header"], "logic": entry["logic"]}
                     if entry.get("logic") else {})},
        "source_credit": grid["source_credit"], "cover_owner": grid["cover_owner"],
        "unverified_driver_tags": unverified_tags, "statement_needs_review": unsupported_statement,
        "original_binding": row["evidence"], "admission": False,
    }


def analyze(row, physical, *, expected_issue=None, cache=None):
    if surface(row):
        return proof(row, physical, expected_issue=expected_issue, cache=cache)
    if short_term_surface(row):
        return proof_short_term(row, physical, expected_issue=expected_issue, cache=cache)
    return None


def correct(row, binding, *, run_review=False, rule_version=VERSION):
    cells = {key: cell for key, cell in binding["cells"].items() if cell["page_number"] == row["page_number"]}
    evidence = {
        "source_kind": "native_outlook_table", "page_number": row["page_number"],
        "table_cells": cells, "matched_text": "\n".join(cell["text"] for cell in cells.values()),
        "block_ids": [cell["id"] for cell in cells.values()], "bboxes": [cell["bbox"] for cell in cells.values()],
    }
    pending = [d for d in row["diagnostics"] if d != PRODUCT_CONFLICT]
    if binding.get("unverified_driver_tags"):
        pending.append(UNPROVED_TAGS)
    if binding.get("statement_needs_review"):
        pending.append(UNPROVED_STATEMENT)
    status = "needs_code_repair" if pending else ("ready_for_review" if run_review else "review_required")
    return {
        **row, "evidence": evidence, "review_status": status, "review_reason": PENDING_REASON,
        "diagnostics": list(dict.fromkeys([*pending, OUTLOOK_ROW_PENDING])),
        "code_repairs": [*(row.get("code_repairs") or ()), {
            "field": "source_evidence", "code": "bound_contract_outlook_rating_cells",
            "rule_version": rule_version, "source_proof": binding,
            "original_review_status": row["review_status"], "original_review_reason": row.get("review_reason"),
            "original_diagnostics": row["diagnostics"],
        }],
    }


def review_source(row):
    if OUTLOOK_ROW_PENDING not in row.get("diagnostics", ()):
        return {}
    for change in reversed(row.get("code_repairs") or ()):
        if change.get("rule_version") == VERSION and change.get("code") == "bound_contract_outlook_rating_cells":
            binding = change["source_proof"]
            return {key: binding[key] for key in ("issue", "target", "contract_from_source", "rating", "cells")}
    return {}


def reconcile_initial_views(rows, pages, pdf, digest, *, run_review):
    selected = [(i, row) for i, row in enumerate(rows)
                if row["page_number"] in pages and (surface(row) or short_term_surface(row))]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Outlook rating row source PDF differs")
    result = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        cache = {}
        for index, row in selected:
            n = row["page_number"]
            if 1 <= n <= len(doc) and (binding := analyze(row, doc[n - 1], cache=cache)):
                result[index] = correct(row, binding, run_review=run_review)
    return result
