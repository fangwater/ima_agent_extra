"""Bind a futures return to the matching exchange symbol and printed product heading."""
import re
from decimal import Decimal

from .bound_interval_claim import _window
from .historical_percentage_change import decimal, text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines
from .quoted_futures_return import DIAGNOSTIC

VERSION = "symbol-section-futures-return-v1"
REVISION = "revision-projection-v1-symbol-section-futures-return"
PROOF_KEY = "section_symbol_return_proof"
REVIEW_REASON = "symbol_section_return_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "symbol_section_return_reprojection_differs"
UNPROVED = "symbol_return_not_proved_on_current_visible_page"
DERIVED_NULL_FIELDS = ()
REQUIRE_DIAGNOSTIC_FREE = REQUIRE_ORIGINAL_EXTRACTION = KEEP_ROW_PROOF = True

# CZCE PX is a listed contract in its own right. Industry-chain mappings
# used for report search also associate it with PTA and cannot identify a trade.
_SYMBOL = {product: data["symbol"].upper() for product,data in PRODUCT_CATALOG.items()
           if re.fullmatch(r"[A-Za-z]{1,4}", data.get("symbol") or "")}
_SYMBOL["对二甲苯"] = "PX"
_OPEN = re.compile(
    r"(?P<label>[\u4e00-\u9fff]{1,12}):(?P<owner>(?P<symbol>[A-Z]{1,4})|(?P<session>(?:周[一二三四五六日])?[日夜]盘)主力合约)"
    r"(?P<verb>收涨|收跌|上涨|下跌|跌|涨)(?P<pct>(?:0|[1-9]\d*)(?:\.\d+)?)%。"
)


def plausible(row):
    return (row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
            and row.get("kind") == "observed" and row.get("metric_category") == "price"
            and row.get("measure_type") == "rate_change" and row.get("unit") == "%"
            and row.get("asof") is None and not row.get("region") and row.get("comparison_kind") == "unknown"
            and re.fullmatch(r"(?:[\u4e00-\u9fff]{1,12}:)?(?:[A-Z]{1,4}|(?:周[一二三四五六日])?[日夜]盘主力合约)(?:收涨|收跌|上涨|下跌|跌|涨)\d+(?:\.\d+)?%。",
                             text(row.get("quote"))) is not None
            and row.get("comparison_basis_text") is None and row.get("source_name") is None
            and row.get("source_role") in (None,"unknown") and (row.get("evidence") or {}).get("source_kind") == "native_block")


def printed_return(row, heading, opening):
    m = _OPEN.match(text(opening))
    if not m or not plausible(row):
        return None
    label = m["label"]
    product = PRODUCT_SYNONYMS.get(label, label)
    code = _SYMBOL.get(product)
    down = m["verb"] in {"跌","下跌","收跌"}
    direction = "跌幅" if down else "涨幅"
    amount = Decimal(m["pct"])
    if (not code or not amount or decimal(row.get("value")) != (-amount if down else amount)
            or text(row.get("raw_value_text")) != m["pct"]+"%" or row.get("canonical_product") not in (None, product)
            or row.get("period_text") != m["session"]):
        return None
    number = m["pct"] + "%"
    if m["symbol"]:
        if m["symbol"] != code or heading != "【" + label + "】":
            return None
        owners = (product, label+code, label)
        stems = (label+code, label, code)
        expected_statement = label+code
        allowed_quotes = {m[0]}
    else:
        if heading != "【" + code + "】":
            return None
        owners = (product, product+"主力合约", code+"主力合约")
        stems = tuple(name+"主力合约"+m["session"][-2:] for name in (label,code))
        expected_statement = code+"主力合约"+m["session"]
        allowed_quotes = {m[0], m[0].partition(":")[2]}
    if (text(row.get("subject")) not in {text(v) for v in owners}
            or text(row.get("metric")) not in {v+direction for v in stems}
            or text(row.get("statement")) != expected_statement+("下跌" if down else "上涨")+number+"。"
            or text(row.get("quote")) not in allowed_quotes):
        return None
    return {"exchange_symbol":code,"product":product,"source_opening":m[0],"session":m["session"],
            "raw_return":number,"direction":"down" if down else "up"}


def proof(row, page, physical, digest, prepared_ref):
    if not plausible(row) or physical.rotation or physical.number + 1 != row["page_number"]:
        return None
    ev = row["evidence"]
    if len(ev.get("bboxes") or []) != 1 or not _window(row,ev,page):
        return None
    lines = _paper_lines(physical)
    pairs = []
    for title,first in zip(lines,lines[1:]):
        if not title["text"].startswith("【"):
            continue
        claim = printed_return(row,title["text"],first["text"])
        if claim:
            pairs.append((title,first,claim))
    if len(pairs) != 1:
        return None
    title,first,claim = pairs[0]
    source = text(ev["matched_text"])
    if source.count(text(title["text"])+claim["source_opening"]) != 1:
        return None
    left,top,right,bottom=ev["bboxes"][0]
    for line in (title,first):
        x,y,x1,y1=line["bbox"]
        if not (left-1e-5 <= x < x1 <= right+1e-5 and top-1e-5 <= y < y1 <= bottom+1e-5):
            return None
    if (sum(text(line["text"]).count(claim["source_opening"]) for line in lines) != 1
            or abs(title["bbox"][0]-first["bbox"][0]) > .015
            or not 0 <= first["bbox"][1]-title["bbox"][3] < .025
            or not all(native_line_visibility(physical,[title,first]))):
        return None
    return {"rule_version":VERSION,"page_number":row["page_number"],"evidence":ev,"claim":claim,
            "heading":title,"opening":first,"fields":{"measure_type":"relative_change"}}
