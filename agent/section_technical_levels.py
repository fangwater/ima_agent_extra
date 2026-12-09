"""Prove single technical levels in dated native contract paragraphs."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation
import re

from .fact_claim_recovery import _METADATA_FULL_DATE, _issue_date
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import (
    _bbox_union,
    _native_column_flows,
    _normalized_chain_map,
    bind_quote_to_page,
    normalize_binding_text,
)

VERSION = "section-technical-levels-v1"

_NUM = r"\d{1,9}(?:\.\d{1,4})?"
_NAME = r"[\u3400-\u9fff]{2,8}"
_PRICE_UNIT = r"元/吨|元/桶|元/500kg|美元/吨|美元/桶"
_MONTH_DAY = r"\d{1,2}月\d{1,2}日"
_ROLE = r"(?:上方|下方)?(?:支撑|压力|阻力)(?:位|参考|缺口)?"
_LEVEL = rf"{_ROLE}(?:关注|在|为|于)?{_NUM}(?:{_PRICE_UNIT})?(?:附近|左右)?"
_LEVELS = rf"(?P<levels>(?:{_NAME}(?=支撑|压力|阻力))?{_LEVEL}，{_LEVEL})"
_LEVEL_TOKEN = re.compile(
    rf"(?P<space>上方|下方)?(?P<role>支撑|压力|阻力)(?P<label>位|参考|缺口)?"
    rf"(?P<verb>关注|在|为|于)?(?P<value>{_NUM})(?P<unit>{_PRICE_UNIT})?(?P<qualifier>附近|左右)?"
)
_SAME_CONTRACT_RECAP = re.compile(
    rf"(?:(?P<header>{_NAME})：)?截至(?P<day>{_MONTH_DAY})收盘，(?P<name>{_NAME})主力(?:合约)?"
    rf"(?:震荡调整，最高{_NUM}(?P<high_unit>{_PRICE_UNIT})，最低{_NUM}(?P<low_unit>{_PRICE_UNIT})，"
    rf"收(?:涨|跌){_NUM}%报(?P<close_a>{_NUM})(?P<unit_a>{_PRICE_UNIT})，"
    rf"|收盘价(?P<close_b>{_NUM})(?P<unit_b>{_PRICE_UNIT})，当日涨跌幅[+-]?{_NUM}%。)"
    rf"{_LEVELS}。"
)
_CONTRACT_DAILY = re.compile(
    rf"(?:(?P<header>{_NAME})：)?(?:1[.、])?期货价格：(?P<contract>\d{{4}})(?P<name>{_NAME})期货主力合约"
    rf"日内(?:震荡|下跌|上涨|反弹|走弱|走强)，收于(?P<close>{_NUM})(?P<unit>{_PRICE_UNIT})，"
    rf"较前一个交易日结算价(?:涨|跌){_NUM}(?P<change_unit>{_PRICE_UNIT})，(?:涨|跌)幅{_NUM}%；"
    rf"成交量\d+手，持仓量\d+手，日(?:增|减)仓\d+手，{_LEVELS}。"
)
_CONTRACT_FORECAST = re.compile(rf"短期(?P<symbol>[A-Z]{{1,4}})(?P<contract>\d{{4}})合约{_LEVELS}。")
_HEAD = re.compile(r"日报|周报|期货研究|【[^】]+研究报告】|多品种汇编")
_BLOCKING = re.compile(r"如果|假设|假如|若|一旦|失守|跌破|突破|尚未|并非|不是|不宜|除非|目标|止损|仅在")


def _text(text):
    return normalize_binding_text(text or "")


def _decimal(value):
    try:
        number = Decimal(str(value))
        return number if number.is_finite() else None
    except InvalidOperation:
        return None


def _anchor(block, page_number, text=None):
    return {"page_number": page_number, "block_id": block["id"], "bbox": block["bbox"], "text": text or block["text"]}


def _issue_anchors(page, pages, row):
    issue = _issue_date(page, pages)
    cover = pages.get(1, page)
    headers = [
        block for block in cover.get("blocks", ())
        if block.get("bbox") and block["bbox"][1] <= .28 and block.get("text")
    ]
    titles = [block for block in headers if _HEAD.search(_text(block["text"]))]
    isolated = [block for block in titles if _text(block["text"]) == "期货研究"]
    if issue is None and len(isolated) == 1:
        dates = [
            (block, hit)
            for block in headers for line in block["text"].splitlines()
            if (hit := _METADATA_FULL_DATE.fullmatch(_text(line)))
        ]
        if len(dates) == 1:
            try:
                issue = date(*(int(value) for value in dates[0][1].groups() if value))
            except ValueError:
                return None
    if issue is None or str(row.get("asof")) != issue.isoformat():
        return None
    dates = [
        block for block in headers
        if len(hits := list(_METADATA_FULL_DATE.finditer(_text(block["text"])))) == 1
        and tuple(int(value) for value in hits[0].groups() if value) == (issue.year, issue.month, issue.day)
    ]
    if len(dates) != 1 or not titles:
        return None
    source = _text(row.get("source_name"))
    publisher = None
    if source:
        names = [block for block in headers if source in _text(block["text"]) and _HEAD.search(_text(block["text"]))]
        if row.get("source_role") != "report_publisher" or len(names) != 1:
            return None
        publisher = _anchor(names[0], cover["page_number"])
    elif row.get("source_role") != "unknown":
        return None
    return issue, _anchor(dates[0], cover["page_number"]), _anchor(titles[0], cover["page_number"]), publisher


def _same_column(blocks):
    for left, right in zip(blocks, blocks[1:]):
        a, b = left["bbox"], right["bbox"]
        height = min(a[3] - a[1], b[3] - b[1])
        intersection = min(a[2], b[2]) - max(a[0], b[0])
        if not (
            height > 0
            and max(a[3] - a[1], b[3] - b[1]) <= 1.35 * height
            and 0 < b[1] - a[3] <= 1.55 * height
            and abs(a[0] - b[0]) <= .05
            and intersection >= .75 * min(a[2] - a[0], b[2] - b[0])
        ):
            return False
    return True


def _units_and_scope(match, issue, row):
    groups = match.groupdict()
    subject = _text(row.get("subject"))
    base = subject.removesuffix("主力")
    canonical = PRODUCT_SYNONYMS.get(base, base)
    product = PRODUCT_CATALOG.get(canonical, {})
    if not product:
        return None
    name = groups.get("name")
    symbol = groups.get("symbol")
    if name:
        if PRODUCT_SYNONYMS.get(name, name) != canonical:
            return None
        if groups.get("header") and groups["header"] != name:
            return None
        if symbol:
            return None
    elif symbol != product.get("symbol"):
        return None
    period = _text(row.get("period_text"))
    issue_day = f"{issue.month}月{issue.day}日"
    day = groups.get("day")
    if day and re.sub(r"月0(\d)日", r"月\1日", day) != issue_day:
        return None
    if period and period != ("短期" if symbol else issue_day):
        return None
    slot = groups.get("contract")
    contract = (symbol or product.get("symbol", "")) + slot if slot else None
    named = (name or canonical) if not symbol else contract + "合约"
    close = groups.get("close") or groups.get("close_a") or groups.get("close_b")
    units = {value for key, value in groups.items() if value and "unit" in key}
    close_proof = None
    if close:
        close_proof = next((match[0] for match in re.finditer(rf"{re.escape(close)}(?:{_PRICE_UNIT})", match[0])), None)
    contract_text = (symbol + slot + "合约" if symbol else slot + name + "期货主力合约") if slot else None
    return named, contract, contract_text, close, units, close_proof


def _pair(match):
    parts = match["levels"].split("，")
    name = match.groupdict().get("name")
    if name and parts[0].startswith(name):
        parts[0] = parts[0][len(name):]
    tokens = [_LEVEL_TOKEN.fullmatch(part) for part in parts]
    if any(token is None for token in tokens):
        return None
    a, b = tokens
    if b["role"] == "支撑":
        a, b = b, a
        parts.reverse()
    if a["role"] != "支撑" or b["role"] not in {"压力", "阻力"} or _decimal(a["value"]) >= _decimal(b["value"]):
        return None
    return [(a, parts[0]), (b, parts[1])]


def _scope_fields(row, match, issue, old_quote):
    parsed = _units_and_scope(match, issue, row)
    tokens = _pair(match)
    if not parsed or not tokens:
        return None
    named, contract, contract_text, close, units, close_proof = parsed
    units |= {token["unit"] for token, _ in tokens if token["unit"]}
    if len(units) != 1 or _BLOCKING.search(match[0]):
        return None
    unit = next(iter(units))
    if row.get("unit") not in {None, unit}:
        return None
    metric = _text(row.get("metric"))
    statement = _text(row.get("statement")).rstrip("。")
    if not statement or _BLOCKING.search(statement):
        return None
    for token, literal in tokens:
        role, number = token["role"], token["value"]
        if (
            literal not in old_quote or _text(row.get("raw_value_text")) != number
            or metric not in {named + suffix for suffix in (role + "位", "价格" + role + "位")}
            or (row.get("value") is not None and _decimal(row["value"]) != _decimal(number))
        ):
            continue
        if close and ((_decimal(number) >= _decimal(close)) if role == "支撑" else (_decimal(number) <= _decimal(close))):
            continue
        if token["space"] and token["space"] != ("下方" if role == "支撑" else "上方"):
            continue
        if token["label"] in {"缺口", "参考"}:
            continue
        qualifier = token["qualifier"] or ""
        exact = re.fullmatch(
            rf"(?P<short>短期)?{re.escape(named)}(?P<direction>上方|下方)?{role}(?:位)?"
            rf"(?:在|为|于)?{re.escape(number)}(?P<unit>{re.escape(unit)})?(?P<qualifier>附近|左右)?",
            statement,
        )
        if (
            not exact or bool(exact["short"]) != bool(match.re is _CONTRACT_FORECAST)
            or (exact["direction"] or "") != (token["space"] or "")
            or (exact["qualifier"] or "") != qualifier
            or (token["verb"] == "关注") != ("关注" in statement)
        ):
            continue
        return (
            {"kind": "estimate", "measure_type": "level", "value": number, "unit": unit},
            {"name": named, "contract": contract, "contract_text": contract_text, "unit": unit,
             "price_unit_text": close_proof or literal,
             "role": role, "value": number, "qualifier": qualifier, "level_text": literal},
        )
    return None


def decision(row, evidence, page, pages):
    """Return proposed fields, a native source span, proof and metadata anchors."""
    if (
        row.get("kind") not in {"observed", "estimate"}
        or row.get("metric_category") != "price" or row.get("measure_type") != "range"
        or row.get("comparison_kind") != "unknown" or row.get("comparison_basis_text")
        or not evidence or evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
        or evidence.get("page_number") != page.get("page_number")
    ):
        return None
    quote = _text(row.get("quote"))
    if not quote or _text(evidence.get("matched_text")).count(quote) != 1:
        return None
    verified = bind_quote_to_page(row["quote"], page)
    if not verified or any(verified.get(k) != evidence.get(k) for k in ("block_ids", "bboxes")):
        return None
    metadata = _issue_anchors(page, pages, row)
    if not metadata:
        return None
    issue, issuance, masthead, publisher = metadata
    blocks = [b for b in page.get("blocks", []) if b.get("text") and b.get("bbox")]
    chains = _native_column_flows(blocks)
    chains += [[block] for block in blocks]
    found = {}
    for chain in chains:
        text, offsets, raw = _normalized_chain_map(chain, "binding")
        at = text.find(quote)
        if at < 0:
            continue
        if text.count(quote) != 1:
            return None
        for pattern in (_SAME_CONTRACT_RECAP, _CONTRACT_DAILY, _CONTRACT_FORECAST):
            for match in pattern.finditer(text):
                if not match.start() <= at < at + len(quote) <= match.end():
                    continue
                involved = [chain[idx] for idx in dict.fromkeys(i for i, _ in offsets[match.start():match.end()])]
                if not _same_column(involved):
                    continue
                if _BLOCKING.search(re.split(r"[。！？]", text[:match.start()])[-1]):
                    continue
                result = _scope_fields(row, match, issue, quote)
                if result:
                    fields, anchors = result
                    span = raw[offsets[match.start()][1]:offsets[match.end() - 1][1] + 1]
                    bboxes = [block["bbox"] for block in involved]
                    proof = {
                        "source_kind": "native_section_technical_level", "page_number": page["page_number"],
                        "block_ids": [block["id"] for block in involved], "bboxes": bboxes, "bbox_union": _bbox_union(bboxes),
                        "matched_text": span, "rule_version": VERSION,
                    }
                    anchors.update(issue_date=issuance, masthead=masthead, publisher=publisher)
                    found[tuple(proof["block_ids"]), span] = {
                        "rule": "dated_contract_technical_level",
                        "rule_version": VERSION,
                        "fields": fields,
                        "source_span": span,
                        "evidence": proof,
                        "metadata_anchors": anchors,
                    }
    return next(iter(found.values())) if len(found) == 1 else None
