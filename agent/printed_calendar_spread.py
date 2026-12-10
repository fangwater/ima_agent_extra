"""Read a calendar-spread outlook separately from the adjacent outright rating."""
from datetime import date
from functools import lru_cache
import re
from unicodedata import normalize

import pymupdf

from .historical_view_fields import _proof
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import normalize_binding_text
from .numbered_risk_product_scope import _inside, _paper_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, UNPROVEN
from .printed_outlook_logic import _PaintedPage

VERSION = "printed-calendar-spread-outlook-v1"
REASON = "printed_calendar_spread_awaiting_independent_review"
_MASTHEAD = "中信期货研究|能源化工策略日报"
_TEAM = "能源化工组研究团队"
_HEADERS = ("品种", "观点", "中期展望")
_RATINGS = {"震荡", "震荡偏弱", "震荡偏强", "偏弱", "偏强"}
_DOWN = {"回落", "下行", "走低"}
_UP = {"上行", "走高", "回升"}
_BODY = "展望："
_NO_ORDER = ("entry_zone", "target_zone", "stop_loss", "long_leg", "short_leg", "contract",
             "horizon_start", "horizon_end", "condition_text")


def text(value):
    # U+2ED8 CJK RADICAL BLUE appears in the printed product labels. Evidence
    # and painted-glyph comparisons retain the original character stream.
    return normalize("NFKC", normalize_binding_text(value or "")).replace("\u2ed8", "青")


@lru_cache(maxsize=256)
def _sentence(target):
    return re.compile(
        rf"(?:展望:)?(?P<statement>{re.escape(target)}绝对价格(?P<valuation>偏高估|偏低估),"
        rf"{re.escape(target)}(?P<metric>月差|跨期价差|跨月价差)(?P<modal>有望|可能|或将)"
        rf"随(?P<factor>(?:仓单|库存)(?:增加|减少))而(?P<move>{'|'.join(sorted(_DOWN | _UP))})。)"
    )


def surface(row):
    target = row.get("target_product")
    if (target not in PRODUCT_CATALOG or row.get("topic_slot") != "basis_spread"
            or row.get("stance_type") != "fundamental_driver" or row.get("attribution_kind") != "author"
            or row.get("assertion_role") != "forecast_or_view" or row.get("kind") not in {"forecast", "viewpoint"}
            or row.get("review_status") not in {"needs_code_repair", "ready_for_review"}
            or row.get("diagnostics") != [UNPROVEN] or row.get("price_direction") not in {"up", "down"}
            or row.get("strategy_action") not in {None, "none"} or any(row.get(k) for k in _NO_ORDER)
            or row.get("attribution_name") not in {None, _TEAM} or row.get("horizon_text")
            or row.get("horizon_bucket") not in {None, "unspecified"}
            or (row.get("evidence") or {}).get("source_kind") not in {"native_block", "native_adjacent_blocks"}):
        return None
    source = _sentence(target).fullmatch(text(row.get("quote")))
    if not source:
        return None
    claim = source.groupdict()
    metric_name = claim["metric"]
    subjects = {"", metric_name, "价格及" + metric_name, "绝对价格及" + metric_name, metric_name + "及绝对价格"}
    if text(row.get("subject")) not in {target + suffix for suffix in subjects}:
        return None
    # The extractor may paraphrase causation, but its valuation, driver, spread movement
    # and tentative modality must all be present, with no second recommendation.
    valuation = "偏高估|估值偏高" if claim["valuation"] == "偏高估" else "偏低估|估值偏低"
    name = re.escape(target)
    metric, factor, move = (re.escape(claim[key]) for key in ("metric", "factor", "move"))
    modal = "有望|可能|或将|或"
    summary = (rf"{name}绝对价格(?:{valuation}),(?:"
               rf"(?:{name})?{metric}(?:{modal})随{factor}而{move}|"
               rf"{factor}(?:{modal})(?:推动|带动|令)(?:{name})?{metric}{move})。?")
    if not re.fullmatch(summary, text(row.get("statement"))):
        return None
    return claim


def _one(items):
    return items[0] if len(items) == 1 else None


def _line(lines, literal):
    return _one([line for line in lines if text(line["text"]) == text(literal)])


def _y(line):
    return (line["bbox"][1] + line["bbox"][3]) / 2


def _visible(page, lines):
    if not lines or any(line is None for line in lines):
        return None
    proof = _PaintedPage(page).lines(lines)
    return [{**a, "page_number": page.number + 1} for a in proof] if proof else None


def _row(page, lines, target, statement):
    headings = [_line(lines, label) for label in _HEADERS]
    if not all(headings) or max(_y(h) for h in headings) - min(_y(h) for h in headings) > .008:
        return None
    left, body, right = [h["bbox"][0] for h in headings]
    if not left < body < right:
        return None
    quote = _line(lines, _BODY + statement)
    if not quote or _y(quote) <= _y(headings[1]) or not left < quote["bbox"][0] < right:
        return None
    # The body column's horizontal rules establish the top and bottom of the product row.
    x = quote["bbox"][0]
    rules = set()
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] != "l" or drawing["type"] != "s":
                continue
            start, end = item[1:3]
            x0, x1 = sorted((start.x / page.rect.width, end.x / page.rect.width))
            if abs(start.y - end.y) < .1 and abs(x - x0) <= .004 and body < x1 < right:
                rules.add(start.y / page.rect.height)
    top = max((y for y in rules if y < quote["bbox"][1]), default=None)
    bottom = min((y for y in rules if y > quote["bbox"][3]), default=None)
    if top is None or bottom is None:
        return None
    cell = [line for line in lines if top < _y(line) < bottom]
    owner = _one([line for line in cell if line["bbox"][2] < x and text(line["text"]) in PRODUCT_CATALOG])
    rating = _one([line for line in cell if abs(line["bbox"][0] - right) < .04 and text(line["text"]) in _RATINGS])
    if not owner or text(owner["text"]) != target or not rating:
        return None
    prose = [line for line in cell if abs(line["bbox"][0] - x) < .006]
    qpos = prose.index(quote)
    if (len([line for line in prose if text(line["text"]).startswith("展望:")]) != 1 or qpos + 1 == len(prose)
            or not text(prose[qpos+1]["text"]).startswith("风险因素:")):
        return None
    return headings, owner, rating, quote, prose[qpos+1], (top, bottom)


def prove(row, pages, document, digest, *, expected_issue=None):
    claim = surface(row)
    n = row.get("page_number")
    if not claim or not n or not (1 < n <= len(document)) or not {1, n} <= pages.keys():
        return None
    cover, physical = document[0], document[n-1]
    if physical.rotation or cover.rotation or pages[n].get("page_number") != n:
        return None
    evidence = row["evidence"]
    if _proof(row, pages[n], evidence) != evidence:
        return None
    cover_lines = _paper_lines(cover)
    issue = _one([line for line in cover_lines if re.fullmatch(r"20\d{2}-\d{2}-\d{2}", text(line["text"]))])
    if not issue or (expected_issue and text(issue["text"]) != str(expected_issue)):
        return None
    try:
        date.fromisoformat(text(issue["text"]))
    except ValueError:
        return None
    byline = _visible(cover, [_line(cover_lines, _MASTHEAD), issue, _line(cover_lines, _TEAM)])
    if not byline:
        return None
    lines = _paper_lines(physical)
    parts = _row(physical, lines, row["target_product"], claim["statement"])
    if not parts:
        return None
    headings, owner, rating, forecast, risk, limits = parts
    if not any(_inside(forecast["bbox"], box) for box in evidence["bboxes"]):
        return None
    anchors = _visible(physical, [_line(lines, _MASTHEAD), *headings, owner, rating, forecast, risk])
    if not anchors:
        return None
    return {"rule_version": VERSION, "issue": text(issue["text"]), "pdf_sha256": digest, "cover": byline,
            "page_number": n, "anchors": anchors, "row_bounds": list(limits), "product": row["target_product"],
            "rating": rating["text"], "forecast": forecast["text"], "claim": claim, "admission": False}


def correct(row, proof):
    c = proof["claim"]
    statement = proof["forecast"].partition(_BODY)[2]
    if not statement:
        raise ValueError("Missing printed outlook heading")
    fields = {"subject": proof["product"] + c["metric"], "statement": statement, "price_direction": None,
              "price_implication": "unknown", "price_level": "unknown", "direction": "unknown",
              "metric_direction": "down" if c["move"] in _DOWN else "up", "conviction": "hedged",
              "driver_tags": [c["factor"]]}
    if row.get("derived_implication_v1") is not None:
        fields["derived_implication_v1"] = None
    keys = (*fields, "template_statement", "diagnostics", "review_reason", "review_status")
    step = {"rule_version": VERSION, "source_proof": proof, "previous": {k: row[k] for k in keys if k in row},
            "absent": [k for k in (*keys, "code_repairs") if k not in row]}
    result = {**row, **fields, "review_status": "review_required", "review_reason": REASON,
              "diagnostics": [PHYSICAL_ONLY], "code_repairs": [*(row.get("code_repairs") or ()), step]}
    result["template_statement"] = build_template_statement(result)
    return result


def original(row):
    steps = row.get("code_repairs") or []
    if not steps or steps[-1].get("rule_version") != VERSION:
        raise ValueError("Calendar spread lacks its field repair")
    step = steps[-1]
    old = {**row, **step["previous"], "code_repairs": steps[:-1]}
    for field in step["absent"]:
        old.pop(field, None)
    return old


def unique_claim(row, rows):
    claim = surface(row)
    if not claim:
        return False
    return sum(claim["statement"] in text(other.get("quote"))
               for other in rows if other.get("page_number") == row["page_number"]) == 1


def reconcile(rows, pages, pdf, digest, route):
    candidates = [r for r in rows if r.get("page_number") in pages and unique_claim(r, rows)]
    if not candidates or 1 not in pages:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest or route.get("pdf_sha256") != digest:
        raise ValueError("Calendar spread source PDF checksum differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        if len(document) != route["page_count"]:
            raise ValueError("Calendar spread page count differs from the route")
        for row in candidates:
            proof = prove(row, pages, document, digest, expected_issue=route.get("report_date"))
            if proof:
                changes[row["item_id"]] = correct(row, proof)
    return [changes.get(r["item_id"], r) for r in rows]
