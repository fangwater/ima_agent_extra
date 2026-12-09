"""Bind explicitly scoped comparison facts without inferring a comparison frequency."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from .luna_digest_v2_router import (
    _native_column_flows,
    _normalized_chain_map,
    bind_quote_to_page,
    normalize_binding_text,
)

VERSION = "comparison-claim-recovery-v1"

_DIAGNOSTICS = {"comparison_frequency_not_explicit", "comparison_basis_text_not_in_bound_evidence"}
_NUM = r"\d+(?:\.\d+)?"
_PRODUCT = r"[\u3400-\u9fff]{1,14}"
_VENUE = r"[A-Z]{2,8}"
_MOVEMENT = r"上涨|下跌|上升|下降|增长|回落"
_SINGLE = re.compile(rf"(?P<venue>{_VENUE})?(?P<product>{_PRODUCT}?)(?:价格)?(?P<move>{_MOVEMENT})(?P<number>{_NUM})%")
_PARALLEL = re.compile(
    rf"(?P<venue>{_VENUE})?(?P<products>{_PRODUCT}?(?:、{_PRODUCT}?){{1,7}}?)(?:价格)?分别"
    rf"(?P<move>{_MOVEMENT})(?P<values>{_NUM}%(?:、{_NUM}%){{1,7}})"
)
_DATED_CHANGE = re.compile(
    rf"(?P<metric>{_NUM}%{_PRODUCT}市场均价)为{_NUM}元/吨，"
    rf"(?P<basis>较上周[一二三四五])下跌{_NUM}元/吨，跌幅(?P<number>{_NUM})%"
)
_DATE_SPAN = re.compile(r"本周[（(]20\d{2}\.\d{1,2}\.\d{1,2}-20\d{2}\.\d{1,2}\.\d{1,2}[）)]")
_SENTENCE = re.compile(r"[。！？]")
_NEGATIVE = {"下跌", "下降", "回落"}


def _text(value):
    return normalize_binding_text(value or "")


def _relative_value(row, number, negative):
    raw = _text(row.get("raw_value_text")).removesuffix("%")
    if raw.startswith(("-", "+")) and (raw.startswith("-") != negative):
        return False
    try:
        return (
            raw.lstrip("+-") == number
            and Decimal(str(row.get("value"))) == (-Decimal(number) if negative else Decimal(number))
        )
    except InvalidOperation:
        return False


def _source_sentence(row, evidence, page):
    if not evidence or evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}:
        return None
    quote = _text(row.get("quote")).rstrip("。！？")
    bound = bind_quote_to_page(row.get("quote") or "", page)
    if not quote or not bound or any(bound.get(key) != evidence.get(key) for key in ("block_ids", "page_number", "bboxes")):
        return None
    if evidence.get("page_number") != page.get("page_number") or not evidence.get("bboxes"):
        return None
    ids = tuple(evidence["block_ids"])
    blocks = [b for b in page.get("blocks", []) if b.get("text") and b.get("bbox")]
    chains = list(_native_column_flows(blocks))
    covered = {b["id"] for chain in chains for b in chain}
    chains.extend([b] for b in blocks if b["id"] not in covered)
    hit = []
    for chain in chains:
        text, mapping, raw = _normalized_chain_map(chain, "binding")
        if text.count(quote) > 1:
            return None
        start = text.find(quote)
        if start < 0:
            continue
        stop = start + len(quote)
        found_ids = tuple(dict.fromkeys(chain[i]["id"] for i, _ in mapping[start:stop]))
        if found_ids != ids:
            return None
        left = _SENTENCE.split(text[:start])[-1]
        right = _SENTENCE.split(text[stop:])[0]
        begin, end = start - len(left), stop + len(right)
        raw_sentence = raw[mapping[begin][1]:mapping[end - 1][1] + 1]
        prior = _SENTENCE.split(text[:begin].rstrip("。！？"))[-1]
        hit.append((text[begin:end], raw_sentence, quote, start - begin, prior))
    return hit[0] if len(hit) == 1 else None


def _dated_comparison(row, sentence, quote, prior):
    source = _DATED_CHANGE.fullmatch(sentence)
    if not source:
        return None
    period = _text(row.get("period_text"))
    subject = _text(row.get("subject"))
    if (
        not _DATE_SPAN.fullmatch(period)
        or _DATE_SPAN.findall(prior) != [period]
        or not subject or subject not in prior
        or not source["metric"].startswith(re.match(_NUM + "%", source["metric"])[0] + subject)
        or _text(row.get("metric")) != source["metric"]
        or not quote.startswith(source["basis"])
        or not quote.endswith("跌幅" + source["number"] + "%")
        or _text(row.get("statement")).rstrip("。") != source["metric"] + "跌幅" + source["number"] + "%"
        or not _relative_value(row, source["number"], True)
        or row.get("comparison_kind") not in {"wow", "explicit_reference"}
        or not _text(row.get("comparison_basis_text")).startswith(source["basis"])
    ):
        return None
    return {"comparison_kind": "explicit_reference", "comparison_basis_text": source["basis"]}


def _week_window_change(row, sentence, quote, offset):
    if (
        _text(row.get("period_text")) != "本周"
        or row.get("comparison_kind") not in {"wow", "unknown", "explicit_reference"}
        or "本周" not in sentence[:offset + 2]
        or re.search(r"较|相比|同比|环比|此前|此前一周|预计|预期|可能|如果|假设|有望", sentence)
    ):
        return None
    statement = _text(row.get("statement")).rstrip("。")
    subject, metric = _text(row.get("subject")), _text(row.get("metric"))
    if not re.fullmatch(_PRODUCT, subject):
        return None
    prices = sentence.partition("本周")[2]
    candidates = []
    cursor = sentence.index("本周") + 2
    for part in prices.split("，"):
        parallel = _PARALLEL.fullmatch(part)
        if parallel:
            products = parallel["products"].split("、")
            numbers = parallel["values"].split("、")
            if len(products) != len(numbers) or len(set(products)) != len(products):
                return None
            candidates.extend(
                (product, parallel["venue"] or "", parallel["move"], number.removesuffix("%"), cursor, cursor + len(part))
                for product, number in zip(products, numbers)
            )
        else:
            start = cursor
            for token in part.split("、"):
                if match := _SINGLE.fullmatch(token):
                    candidates.append((match["product"], match["venue"] or "", match["move"], match["number"],
                                       start, start + len(token)))
                start += len(token) + 1
        cursor += len(part) + 1
    proof = []
    for product, venue, move, number, start, end in candidates:
        inside_quote = offset <= start or (venue and start + len(venue) == offset)
        if product != subject or not inside_quote or not start < end <= offset + len(quote):
            continue
        if not _relative_value(row, number, move in _NEGATIVE):
            continue
        label = venue + product
        if metric not in {label + ending for ending in ("价格", "价格涨幅", "价格跌幅", "价格涨跌幅")}:
            continue
        if (metric.endswith("价格涨幅") and move in _NEGATIVE) or (metric.endswith("价格跌幅") and move not in _NEGATIVE):
            continue
        if statement in {label + word + move + number + "%" for word in ("本周", "价格本周")}:
            proof.append(label)
    if len(proof) != 1:
        return None
    return {"comparison_kind": "unknown", "comparison_basis_text": None}


def recover(row, evidence, page, diagnostics):
    """Return source-supported comparison edits and the complete native quotation."""
    errors = set(diagnostics)
    if (
        not errors or not errors <= _DIAGNOSTICS
        or row.get("kind") != "observed"
        or row.get("metric_category") != "price"
        or row.get("measure_type") != "relative_change"
        or row.get("unit") != "%"
        or row.get("asof")
        or row.get("source_name")
        or row.get("source_role") != "unknown"
    ):
        return None
    source = _source_sentence(row, evidence, page)
    if not source:
        return None
    sentence, raw, quote, offset, prior = source
    fields = _dated_comparison(row, sentence, quote, prior)
    if fields is None:
        fields = _week_window_change(row, sentence, quote, offset)
        raw = raw[raw.find("本周"):] if "本周" in raw else raw
    if fields is None or not bind_quote_to_page(raw, page):
        return None
    if all(row.get(key) == value for key, value in fields.items()):
        return None
    return fields, raw
