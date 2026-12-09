"""Bind an inventory comparison and the author's separate rating to a numbered PDF section."""

from datetime import date
from decimal import Decimal
import re

import pymupdf

from . import numbered_inventory_block
from .historical_view_fields import _proof, _text
from .luna_digest_v2_contract import build_template_statement
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines
from .numbered_risk_product_scope import _inside, _paper_lines
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING
from .report_byline import is_person_candidate

VERSION = "printed-inventory-verdict-v1"
DIAGNOSTIC = "supply_inventory_polarity_contradiction"
REASON = "printed_inventory_comparisons_and_rating_awaiting_review"
CODE = "bound_printed_inventory_verdict"
NOTE = "分别核对库存数量、每个比较基准和作者在库存栏印出的评级，并核对封面署名。"
_NUMBER = r"\d+(?:\.\d+)?"
_LEVEL = rf"{_NUMBER}(?:万吨|吨)"
_DELTA = rf"(?:增加|减少|[+＋－−-]){_NUMBER}(?:%|％|万吨|吨)"
_SECTION = re.compile(r"^[•●✸◼◆]?([1-9])[、.．](基本面|基差|库存|盘面|主力持仓|预期|结论)[:：]")
_BYLINE = re.compile(r"(?P<publisher>[\u4e00-\u9fff]{2,12}期货)(?P<dept>投资咨询部|交易咨询部)[:：]?(?P<name>[\u4e00-\u9fff]{2,4})")
_TREND = {"增加": "up", "+": "up", "＋": "up", "减少": "down", "-": "down", "－": "down", "−": "down"}
_SIDE = {"偏多": "bullish", "偏空": "bearish"}
_REF = {"环比": "prior_period", "周环比": "prior_period", "同比": "prior_year"}
_WORDS = {"增加": "up", "上升": "up", "上行": "up", "减少": "down", "下降": "down", "下滑": "down"}


def _one(values):
    values = list(values)
    return values[0] if len(values) == 1 else None


def _quantity(value):
    match = re.fullmatch(rf"({_NUMBER})(万吨|吨|%|％)", value)
    return Decimal(match[1]), match[2]


def _delta(reference, printed, baseline_label=None, baseline=None):
    match = re.fullmatch(rf"(增加|减少|[+＋－−-])({_NUMBER})(万吨|吨|%|％)", printed)
    return {"reference": reference, "label": baseline_label, "baseline": baseline,
            "change": printed, "magnitude": match[2], "unit": match[3], "direction": _TREND[match[1]]}


def _consistent(current, delta):
    if not delta["baseline"]:
        return Decimal(delta["magnitude"]) > 0
    now, unit = _quantity(current)
    prior, prior_unit = _quantity(delta["baseline"])
    value = Decimal(delta["magnitude"])
    difference = now - prior
    if unit != prior_unit or value <= 0 or (difference > 0) != (delta["direction"] == "up") or not difference:
        return False
    if delta["unit"] in {"%", "％"}:
        return prior > 0 and abs(abs(difference) * 100 / prior - value) <= Decimal(".5").scaleb(value.as_tuple().exponent)
    return unit == delta["unit"] and abs(difference) == value


def parse_comparisons(body, product):
    """Preserve the printed bases, magnitudes, units and verdict without inferring a price move."""
    if product not in PRODUCT_CATALOG:
        return None
    name = re.escape(product)
    match = re.fullmatch(
        rf"(?P<as_of>\d{{1,2}}月\d{{1,2}}日)?(?P<series>(?:油厂)?{name}(?:港口|商业|国内社会|社会)?库存)"
        rf"(?P<current>{_LEVEL})[，,](?P<prev>上周|前值|前)(?P<prior>{_LEVEL})[，,]"
        rf"(?P<mom>周环比|环比)(?P<first>{_DELTA})[，,](?:去年同期(?P<year>{_LEVEL})[，,])?"
        rf"同比(?P<second>{_DELTA})[。；;，,](?P<rating>偏多|偏空)[。；;]?", body)
    if match:
        first = _delta(match["mom"], match["first"], match["prev"], match["prior"])
        second = _delta("同比", match["second"], "去年同期" if match["year"] else None, match["year"])
        if not all(_consistent(match["current"], entry) for entry in (first, second)):
            return None
        return {"as_of": match["as_of"], "series": match["series"], "level": match["current"],
                "comparisons": [first, second], "rating": match["rating"]}
    # These two quantities have distinct printed sources. The first change has no
    # stated comparison period. A neighbouring 上周 applies only to the second one.
    match = re.fullmatch(
        rf"(?P<as_of>\d{{1,2}}月\d{{1,2}}日)(?P<first>{name}库存)(?P<d1>减|增)(?P<n1>{_NUMBER})(?P<u1>万吨|吨)?至"
        rf"(?P<v1>{_LEVEL})[，,](?P<second>上期所{name}库存)较上周(?P<d2>减|增)(?P<n2>{_NUMBER})(?P<u2>万吨|吨)?至"
        rf"(?P<v2>{_LEVEL})[；;](?P<rating>偏多|偏空)[。]?", body)
    if match:
        changes = []
        for i, key, reference in ((1, "first", None), (2, "second", "较上周")):
            qty, unit = _quantity(match[f"v{i}"])
            magnitude = match[f"n{i}"]
            direction = match[f"d{i}"]
            printed_unit = match[f"u{i}"]
            if qty <= 0 or Decimal(magnitude) <= 0 or (printed_unit and printed_unit != unit):
                return None
            changes.append({"series": match[key], "reference": reference, "level": match[f"v{i}"],
                            "change": direction + magnitude + (printed_unit or ""), "magnitude": magnitude,
                            "change_unit": printed_unit, "level_unit": unit,
                            "direction": "up" if direction == "增" else "down"})
        return {"as_of": match["as_of"], "comparisons": changes, "rating": match["rating"]}
    return None


def candidate(row):
    return (row.get("diagnostics") == [DIAGNOSTIC] and row.get("review_status") == "needs_code_repair"
            and row.get("topic_slot") == "inventory" and row.get("stance_type") == "fundamental_driver"
            and row.get("attribution_kind") == "author" and row.get("kind") == "viewpoint"
            and row.get("price_implication") in _SIDE.values() and row.get("target_product") in PRODUCT_CATALOG
            and row.get("price_direction") in {None, "unknown"} and row.get("price_level") in {None, "unknown"}
            and row.get("horizon_bucket") == "unspecified" and row.get("strategy_action") == "none"
            and row.get("assertion_role") in {"forecast_or_view", "monitoring"}
            and not any(row.get(k) for k in ("condition_text", "contract", "entry_zone", "target_zone", "stop_loss",
                                              "long_leg", "short_leg", "horizon_start", "horizon_end", "horizon_text"))
            and (row.get("evidence") or {}).get("source_kind") == "native_block")


def cover_source(cover, expected_day=None, *, block_layout=False):
    lines = _paper_lines(cover)
    title = _one(l for l in lines if re.fullmatch(r"[\u4e00-\u9fff]{1,16}(?:早报|日报)", l["text"]))
    day = _one(l for l in lines if re.fullmatch(r"20\d\d-\d\d-\d\d", l["text"]))
    signer = _one(l for l in lines if _BYLINE.fullmatch(l["text"]))
    if not (title and day and signer):
        return numbered_inventory_block.analyst_cover(cover, expected_day) if block_layout else None
    try:
        issued = date.fromisoformat(day["text"]).isoformat()
    except ValueError:
        return None
    if expected_day and issued != str(expected_day):
        return None
    index = lines.index(signer)
    creds = lines[index + 1:index + 3]
    by = _BYLINE.fullmatch(signer["text"])
    if (not is_person_candidate(by["name"]) or len(creds) != 2
            or not re.fullmatch(r"从业资格(?:证)?号[:：]F[0-9]{6,9}", creds[0]["text"])
            or not re.fullmatch(r"投资咨询(?:资格)?(?:证)?号[:：]Z[0-9]{6,9}", creds[1]["text"])
            or not lines.index(title) < lines.index(day) < index
            or not all(native_line_visibility(cover, [title, day, signer, *creds]))):
        return None
    return {"page_number": 1, "date": issued, "issue_title": title, "printed_date": day,
            "byline": signer, "credentials": creds, **by.groupdict()}


def _statement_matches(statement, target, parsed):
    # Accept only a literal section or a bounded summary. In particular, a matched
    # verdict cannot excuse swapped comparison labels or an extra trading claim.
    series = parsed.get("series") or target + "库存"
    subjects = {series, target, target + "库存", "库存"}
    subjects_pattern = "|".join(re.escape(v) for v in sorted(subjects, key=len, reverse=True))
    tail = rf"(?:但|但报告|报告|作者|整体)?(?:将)?(?:库存)?(?:项|因素|观点)?(?:判断|评价|评为|判断为)?{parsed['rating']}[。]?"
    m = re.fullmatch(rf"(?:{subjects_pattern})(?P<body>.*?){tail}", statement)
    if not m:
        return False
    body = m["body"].strip("，,")
    if not body:
        return True
    pieces = re.split(r"(?:[、，,](?:但)?|但)", body)
    dirs = {c["direction"] for c in parsed["comparisons"]}
    refs = {_REF[c["reference"]]: c["direction"] for c in parsed["comparisons"] if c["reference"] in _REF}
    seen = set()
    for clause in pieces:
        m = re.fullmatch(r"(周环比|环比|同比)?(?:小幅|明显)?(增加|上升|上行|减少|下降|下滑)", clause)
        if not m or m[1] in seen:
            return False
        seen.add(m[1])
        word = _WORDS[m[2]]
        if (m[1] and refs.get(_REF[m[1]]) != word) or (not m[1] and dirs != {word}):
            return False
    return True


def prove(row, page, physical, cover, *, block_layout=False):
    if (not cover or not candidate(row) or physical.rotation or row["page_number"] != physical.number + 1
            or row["page_number"] != page.get("page_number") or physical.number == 0):
        return None
    name = _text(row.get("attribution_name"))
    signer = cover["byline"]["text"]
    if name and name not in {cover["name"], cover["publisher"], (cover["publisher"] or "") + cover["dept"] if cover["publisher"] else None, signer,
                             signer.replace("：", "").replace(":", "")}:
        return None
    binding = row["evidence"]
    rebound = _proof(row, page, binding)
    if (not rebound or len(binding.get("bboxes", ())) != 1
            or (block_layout and any(rebound.get(k) != binding.get(k) for k in ("source_kind", "matched_text")))):
        return None
    lines = _paper_lines(physical)
    headers = [(i, m[1], m[2]) for i, l in enumerate(lines) if (m := _SECTION.match(l["text"]))]
    if [(n, s) for _, n, s in headers[:4]] != [("1", "基本面"), ("2", "基差"), ("3", "库存"), ("4", "盘面")]:
        return None
    if len({n for _, n, _ in headers}) != len(headers):
        return None
    target = row["target_product"]
    preamble = [l for l in lines[:headers[0][0]] if l["text"] != "每日观点"]
    title = _one(preamble)
    if (not title or title["text"].strip("✸◆●•:：") not in
            {target, target + "观点和策略", target + "每日观点", "每日观点--" + target}
            or any(re.search(r"转载自|转引自|分析师[:：]|研究员[:：]|从业资格(?:证)?号", l["text"]) for l in lines)):
        return None
    if title["text"][0] in "✸◆●•":
        title = _one(native_literal_lines(physical, {"page_number": row["page_number"],
                          "bboxes": [title["bbox"]]}, title["text"][1:]) or ())
    start, stop = headers[2][0], headers[3][0]
    selected = lines[start:stop]
    if (not title or not all(_inside(l["bbox"], binding["bboxes"][0]) for l in selected)
            or not all(native_line_visibility(physical, [title, lines[headers[1][0]], *selected, lines[stop]]))):
        return None
    joined = "".join(l["text"] for l in selected)
    body = _SECTION.sub("", joined, count=1)
    if _text(row["quote"]) not in {joined, body, "库存：" + body, "库存:" + body}:
        return None
    scope = None
    if block_layout:
        scope = numbered_inventory_block.bind(physical, row, lines, headers, title, selected)
        if not scope:
            return None
    elif _text(binding["matched_text"]) != joined:
        return None
    parsed = parse_comparisons(body, target)
    if (not parsed or row.get("subject") not in {target, target + "库存", "库存", parsed.get("series") or target}
            or _SIDE[parsed["rating"]] != row["price_implication"]
            or (_text(row["statement"]) != body and not _statement_matches(_text(row["statement"]), target, parsed))):
        return None
    return {"rule_version": numbered_inventory_block.VERSION if scope else VERSION,
            **({"numbered_block": scope} if scope else {}), "page_number": row["page_number"], "target_product": target,
            "cover_attribution": cover, "product_title": title, "previous_header": lines[headers[1][0]],
            "next_header": lines[stop], "selected_lines": selected, "printed_body": body,
            "inventory": parsed, "original_binding": binding, "admission": False}


def correct(row, proof):
    directions = {entry["direction"] for entry in proof["inventory"]["comparisons"]}
    metric = "loose_or_build" if directions == {"up"} else "tight_or_draw" if directions == {"down"} else "unknown"
    fields = {"attribution_name": proof["cover_attribution"]["name"], "metric_direction": metric,
              "direction": "unknown", "driver_tags": ["库存"], "statement": proof["printed_body"]}
    if scope := proof.get("numbered_block"):
        fields["evidence"] = scope["quote_binding"]
    result = {**row, **fields, "review_status": "review_required", "review_reason": REASON,
              "diagnostics": [PRODUCT_SENTIMENT_PENDING]}
    previous = {k: row.get(k) for k in (*fields, "review_status", "review_reason", "diagnostics", "template_statement")}
    step = {"code": CODE, "rule_version": proof["rule_version"], "previous": previous, "source_proof": proof}
    return {**result, "template_statement": build_template_statement(result),
            "code_repairs": [*(row.get("code_repairs") or ()), step]}


def receipt(row):
    return _one(c for c in row.get("code_repairs") or () if c.get("code") == CODE
                and c.get("rule_version") in {VERSION, numbered_inventory_block.VERSION})


def checked_source(row, page, physical, cover):
    change = receipt(row)
    if not change:
        return None
    original = {**row, **change["previous"], "code_repairs": [c for c in row["code_repairs"] if c is not change]}
    block_layout = change["rule_version"] == numbered_inventory_block.VERSION
    if block_layout and not cover:
        cover = cover_source(physical.parent[0], block_layout=True)
    proof = prove(original, page, physical, cover, block_layout=block_layout)
    if proof and proof == change["source_proof"] and correct(original, proof) == row:
        return proof
    return None


def reconcile(rows, pages, pdf, digest, route, *, block_layout=False):
    if not any(candidate(row) and row["page_number"] in pages for row in rows):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest or route.get("pdf_sha256") != digest:
        raise ValueError("Printed inventory source differs from its routed PDF")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != route["page_count"]:
            raise ValueError("Printed inventory page count differs")
        cover = cover_source(doc[0], block_layout=block_layout)
        skipped = {entry["page_number"] for entry in route.get("skipped_pages", ())}
        if not cover or 1 in skipped:
            return rows
        revised = list(rows)
        for index, row in enumerate(rows):
            n = row["page_number"]
            if n in pages and n not in skipped and 1 <= n <= len(doc):
                if proof := prove(row, pages[n], doc[n-1], cover, block_layout=block_layout):
                    revised[index] = correct(row, proof)
        return revised
