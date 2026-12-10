"""Recover the owner of a dated futures detail page from its printed contract symbol."""
from collections import Counter
from datetime import date
import re

import pymupdf

from .historical_view_fields import _proof
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import normalize_binding_text as text
from .numbered_risk_product_scope import _paper_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING
from .printed_outlook_logic import _PaintedPage

VERSION = "printed-energy-detail-product-v1"
REASON = "printed_detail_product_awaiting_independent_review"
CODE = "corrected_product_from_printed_detail_heading"
_FOOTER = "请务必阅读正文之后的免责条款部分"
_HEADING = re.compile(r"([A-Z]{1,3})[：:]([^：:。]{1,45})")
_WATCH = re.compile(r"关注(?P<a>原油|煤炭|天然气)及(?P<b>原油|煤炭|天然气)价格走势[、，,]新增产能投放进度。")
_RATING = re.compile(r"(?:短期)?(?:盘面)?(?:跟随成本)?(?P<level>高位|低位)?(?:延续|维持)?震荡(?:运行|调整)?")
_PRICE = re.compile(r"(?P<period>短期)(?:盘面)?(?:跟随成本)?(?P<level>高位|低位)?震荡(?:运行|调整)?。")
_HOLDS = {"footnote_not_analyst_view", "target_product_conflicts_with_bound_block"}
_SYMBOLS = {}
for _product, _meta in PRODUCT_CATALOG.items():
    if _symbol := _meta.get("symbol"):
        _SYMBOLS.setdefault(_symbol.upper(), set()).add(_product)


def symbol_product(code):
    matches = _SYMBOLS.get(code, set())
    alias = PRODUCT_SYNONYMS.get(code.lower())
    if alias and alias in PRODUCT_CATALOG:
        matches = matches | {alias}
    return next(iter(matches)) if len(matches) == 1 else None


def candidate(row):
    if (row.get("review_status") not in {"ready_for_review", "code_validated", "needs_code_repair"}
            or not set(row.get("diagnostics") or ()) <= _HOLDS or row.get("attribution_kind") != "author"
            or row.get("target_product") not in PRODUCT_CATALOG or row.get("strategy_action") not in {None, "none"}
            or (row.get("evidence") or {}).get("source_kind") not in {"native_block", "native_adjacent_blocks"}
            or row.get("derived_implication_v1")
            or any(row.get(k) for k in ("contract", "entry_zone", "stop_loss", "target_zone", "long_leg",
                                        "short_leg", "condition_text", "horizon_start", "horizon_end"))):
        return False
    pair = row.get("topic_slot"), row.get("stance_type")
    quote = text(row.get("quote") or "")
    return ((pair == ("risk", "risk_watch") and bool(_WATCH.fullmatch(quote)))
            or (pair == ("price", "price_outlook") and bool(_HEADING.fullmatch(quote) or _PRICE.fullmatch(quote))))


def _printed_issue(doc, required_day):
    lines = _paper_lines(doc[0])
    if len(lines) < 2 or doc[0].rotation:
        return None
    if lines[0]["text"] == "中辉能化日度研究报告":
        date_line = re.fullmatch(r"--(\d{4})\.(\d{1,2})\.(\d{1,2})", lines[1]["text"])
    elif lines[1]["text"] == "中辉能化观点":
        date_line = re.fullmatch(r"(\d{4})/(\d{1,2})/(\d{1,2})", lines[0]["text"])
    else:
        return None
    if not date_line:
        return None
    try:
        day = date(*map(int, date_line.groups())).isoformat()
    except ValueError:
        return None
    if required_day and str(required_day) != day:
        return None
    cover = _PaintedPage(doc[0]).lines(lines[:2])
    return {"day": day, "page_number": 1, "anchors": cover} if cover else None


def _detail(page):
    lines = _paper_lines(page)
    if len(lines) < 8 or page.rotation:
        return None
    label = _HEADING.fullmatch(lines[0]["text"])
    if not label or lines[0]["bbox"][1] > .18:
        return None
    code, rating = label.groups()
    owner = symbol_product(code)
    if not owner:
        return None
    labels = [line["text"] for line in lines]
    def indices(expr):
        return [i for i, s in enumerate(labels) if re.fullmatch(expr, s)]
    market = indices(r"(?:【期现市场】|期现市场)[:：]?")
    logic = indices(r"(?:【基本逻辑】|基本逻辑)[:：]?")
    risk = indices(r"(?:【风险提示】|风险提示)[:：]?")
    sources = indices(r"(?:资料来源|数据来源)[:：].{0,70}中辉期货研究院")
    if not (len(sources) == len(market) == len(logic) == len(risk) == 1
            and 0 < sources[0] < market[0] < logic[0] < risk[0] < len(lines)-2
            and labels[-2] == str(page.number+1) and labels[-1] == _FOOTER):
        return None
    basis = re.compile(r"(?<![A-Za-z])" + re.escape(code) + r"(?:主力|\d{2,4})基差(?:为|报)?[-+]?\d")
    close = re.compile(r"^" + re.escape(code) + r"主力收于[0-9]+(?:[.][0-9]+)?元/吨[，,。]")
    confirmations = [line for line in lines[market[0]+1:logic[0]] if basis.search(line["text"]) or close.match(line["text"])]
    if not confirmations:
        return None
    return {"owner": owner, "symbol": code, "rating": rating, "lines": lines,
            "market": market[0], "logic": logic[0], "risk": risk[0],
            "anchors": [lines[i] for i in (0, sources[0], market[0], logic[0], risk[0], -2, -1)] + confirmations}


def _claim(row, detail):
    lines = detail["lines"]
    quote = text(row["quote"])
    if "".join(line["text"] for line in lines).count(quote) != 1:
        return None
    if row["topic_slot"] == "risk":
        body = lines[detail["risk"]+1:-2]
        match = _WATCH.fullmatch(quote)
        if not match or match["a"] == match["b"] or "".join(line["text"] for line in body) != quote:
            return None
        return "risk", body, [match["a"]+"价格走势",match["b"]+"价格走势","新增产能投放进度"]
    if quote == lines[0]["text"] and _RATING.fullmatch(detail["rating"]):
        return "rating", lines[:1], []
    if not _PRICE.fullmatch(quote):
        return None
    body = lines[detail["logic"]+1:detail["risk"]]
    paragraph = "".join(line["text"] for line in body)
    if paragraph.count(quote) != 1:
        return None
    before = paragraph.partition(quote)[0]
    prefix = re.split(r"[。！？；;]", before)[-1]
    if (prefix and prefix[-1] not in "，," or re.search(r"若|如果|不认为|假设|除非|表示|据称|预计|可能|[“「]", prefix)):
        return None
    return "price", body, ["成本"] if "跟随成本" in quote else []


def _contains_printed_quote(bound, selected, quote):
    # For a multi-line paragraph only the portion occupied by the quote must
    # be inside the archived evidence, and it must be in reading order.
    body = "".join(line["text"] for line in selected)
    start = body.find(quote)
    if start < 0:
        return False
    end = start + len(quote)
    offset = 0
    boxes = bound["bboxes"]
    for line in selected:
        next_offset = offset + len(line["text"])
        if offset < end and next_offset > start:
            top, bottom = line["bbox"][1::2]
            middle = (top + bottom) / 2
            if not any(box[1] <= middle <= box[3] and
                       min(box[2], line["bbox"][2]) > max(box[0], line["bbox"][0]) for box in boxes):
                return False
        offset = next_offset
    return True


def prove(row, pages, doc, day=None, *, cache=None):
    n = row["page_number"]
    if not candidate(row) or n <= 1 or n not in pages or not 1 <= n <= len(doc):
        return None
    cache = {} if cache is None else cache
    if "issue" not in cache:
        cache["issue"] = _printed_issue(doc, day)
    if n not in cache:
        cache[n] = _detail(doc[n-1])
    detail, issue = cache[n], cache["issue"]
    if not issue or not detail or detail["owner"] == row["target_product"]:
        return None
    declaration = row.get("attribution_name")
    if declaration not in {None, "", "中辉期货", "中辉能化", "中辉期货研究院"}:
        return None
    bound = _proof(row, pages[n], row["evidence"])
    claim = _claim(row, detail)
    if not bound or not claim:
        return None
    role, selected, tags = claim
    if not _contains_printed_quote(bound, selected, text(row["quote"])):
        return None
    cache_key = ("ink", n)
    if cache_key not in cache:
        cache[cache_key] = _PaintedPage(doc[n-1])
    anchors = cache[cache_key].lines(detail["anchors"]+selected)
    if not anchors:
        return None
    return {"rule_version": VERSION, "page_number": n, "issue": issue, "symbol": detail["symbol"],
            "owner": detail["owner"], "heading": detail["lines"][0]["text"], "role": role, "driver_tags": tags,
            "original_product": row["target_product"], "visible_detail": anchors,
            "original_binding": bound, "quote": row["quote"], "admission": False}


def correct(row, proof):
    before, after = row["target_product"], proof["owner"]
    aliases = {before, *(alias for alias, owner in PRODUCT_SYNONYMS.items() if owner == before)}
    prefix = re.compile("|".join(re.escape(a) for a in sorted(aliases, key=lambda s: (-len(s), s))), re.I)
    fields = {"target_product": after, "review_status": "review_required", "review_reason": REASON,
              "diagnostics": [PRODUCT_SENTIMENT_PENDING]}
    for key in ("subject", "statement"):
        value = row.get(key)
        if value and prefix.match(value):
            fields[key] = prefix.sub(after, value, count=1)
    result = {**row, **fields}
    result["template_statement"] = build_template_statement(result)
    previous = {key: row.get(key) for key in (*fields,"template_statement")}
    absent = [k for k in (*previous, "code_repairs") if k not in row]
    result["code_repairs"] = [*(row.get("code_repairs") or ()),
                              {"code": CODE, "rule_version": VERSION, "source_proof": proof, "previous": previous, "previously_absent": absent}]
    return result


def receipt(row):
    steps = [s for s in row.get("code_repairs") or () if s.get("code") == CODE and s.get("rule_version") == VERSION]
    return steps[0] if len(steps) == 1 else None


def original(row, step):
    restored = {**row, **step["previous"]}
    for key in step["previously_absent"]:
        restored.pop(key, None)
    if "code_repairs" not in step["previously_absent"]:
        restored["code_repairs"] = [s for s in row["code_repairs"] if s is not step]
    return restored


def identity(row, product):
    return row["page_number"], product, text(row["quote"])


def unique_changes(rows, proposals):
    counts = Counter(identity(row, row["target_product"]) for row in rows)
    destinations = Counter(identity(row, p["owner"]) for row, p in proposals)
    return {row["item_id"]: p for row, p in proposals
            if not counts[identity(row, p["owner"])] and destinations[identity(row, p["owner"])] == 1}


def reconcile(rows, pages, pdf, digest, route):
    if 1 not in pages or not any(candidate(r) for r in rows):
        return rows
    path = local_path(pdf)
    if route["pdf_sha256"] != digest or sha256(path) != digest:
        raise ValueError("Printed detail source differs from the routed PDF")
    active = set(pages) - {s["page_number"] for s in route.get("skipped_pages", ())}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != route["page_count"]:
            raise ValueError("Printed detail page count differs")
        cache = {}
        proposals = []
        for row in rows:
            proof = prove(row, pages, doc, route.get("report_date"), cache=cache) if {1,row["page_number"]} <= active else None
            if proof:
                proposals.append((row, proof))
    accepted = unique_changes(rows, proposals)
    return [correct(row, accepted[row["item_id"]]) if row["item_id"] in accepted else row for row in rows]
