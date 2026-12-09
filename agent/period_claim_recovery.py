"""Remove invalid date precision only after proving the unchanged observation."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from .luna_digest_v2_router import _native_column_flows, bind_quote_to_page, normalize_binding_text

VERSION = "period-claim-recovery-v1"

_NUM = r"\d+(?:\.\d+)?"
_PERIOD = r"(?P<cutoff>截至)?(?P<year>20\d{2})年(?:(?P<month>1[0-2]|[1-9])月份?)?"
_PERIOD_FIELD = re.compile(_PERIOD)
_ANCHOR = re.compile(
    rf"(?:(?:据|根据)(?P<attribution>[\u3400-\u9fffA-Za-z]{{2,30}}?)(?:显示|统计)，)?"
    rf"(?<![\d/至到较-]){_PERIOD}(?![\d年月日号/-])，?"
)
_NOUN = r"[\u3400-\u9fff]{2,48}?"
_UNIT = r"个百分点|万吨|万辆|万台|元/吨|亿吨|吨|辆|台|%"
_LEVEL = re.compile(rf"(?P<metric>{_NOUN})(?:为|达到)?(?P<number>{_NUM})(?P<unit>{_UNIT})")
_SIGNED_BASIS = r"环比上月|较上年同期|较上年|较20\d{2}-20\d{2}年同期均值"
_SIGNED = re.compile(rf"(?P<basis>{_SIGNED_BASIS})(?P<sign>[+-])(?P<number>{_NUM})(?P<unit>{_UNIT})")
_WORD_CHANGE = re.compile(
    rf"(?P<basis>同比|环比(?:(?P<previous_month>1[0-2]|[1-9])月\((?P<prior>{_NUM})%\))?)"
    rf"(?P<direction>上升|增长|增加|下降|回落|减少)(?P<number>{_NUM})(?P<unit>{_UNIT})"
)
_PUNCT = str.maketrans({"％": "%", "（": "(", "）": ")", ",": "，", "；": ";", "−": "-"})
_CATEGORY = {
    "产量": "production",
    "商品量": "supply",
    "进口量": "supply",
    "出口量": "supply",
    "销量": "demand",
    "库存预警指数": "inventory",
    "景气指数": "demand",
}
_BREAK = re.compile("[。！？]")
_COUNTRIES = ("中国", "我国")


def _text(value):
    return normalize_binding_text(value or "").translate(_PUNCT)


def _period_key(match):
    return (match["cutoff"], int(match["year"]), int(match["month"]) if match["month"] else None)


def _date_code(period):
    _, year, month = period
    return f"{year}-{month:02d}" if month else str(year)


def _source_sentence(row, evidence, page):
    quote = _text(row.get("quote")).rstrip("。！？")
    if (
        not quote
        or not evidence
        or evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
        or evidence.get("page_number") != page.get("page_number")
        or not evidence.get("bboxes")
        or _text(evidence.get("matched_text")).count(quote) != 1
    ):
        return None
    bound = bind_quote_to_page(row.get("quote"), page)
    if not bound or any(bound.get(key) != evidence.get(key) for key in ("block_ids", "bboxes", "page_number")):
        return None
    blocks = [block for block in page.get("blocks", []) if block.get("text") and block.get("bbox")]
    ids = tuple(evidence["block_ids"])
    chains = _native_column_flows(blocks)
    covered = {block["id"] for chain in chains for block in chain}
    occurrences = sum(_text("".join(block["text"] for block in chain)).count(quote) for chain in chains)
    occurrences += sum(_text(block["text"]).count(quote) for block in blocks if block["id"] not in covered)
    if occurrences != 1:
        return None
    windows = []
    for chain in chains:
        chain_ids = [block["id"] for block in chain]
        if ids[0] not in chain_ids:
            continue
        start = chain_ids.index(ids[0])
        stop = start + len(ids)
        if tuple(chain_ids[start:stop]) == ids:
            windows.append(chain[max(0, start - 5):stop + 4])
    if len(windows) > 1:
        return None
    if not windows and len(ids) == 1:
        windows = [[block for block in blocks if block["id"] == ids[0]]]
    if not windows:
        return None
    whole = _text("".join(block["text"] for block in windows[0]))
    if whole.count(quote) != 1:
        return None
    left, _, right = whole.partition(quote)
    return _BREAK.split(left)[-1] + quote + _BREAK.split(right)[0], quote


def _country_prefix(metric):
    return next((prefix for prefix in _COUNTRIES if metric.startswith(prefix)), "")


def _metric_forms(label, inherited):
    prefix = _country_prefix(label)
    return {label, label.removeprefix(prefix)} if prefix else {label, inherited + label}


def _subject_proved(row, label, inherited):
    metric = inherited + label if inherited and not _country_prefix(label) else label
    metric = metric.replace("月度", "").replace("年度", "")
    subject = _text(row.get("subject"))
    return len(subject) >= 2 and (metric.startswith(subject) or (
        not _country_prefix(subject) and metric.removeprefix(_country_prefix(metric)).startswith(subject)
    ))


def _number_proved(row, raw, unit, negative):
    try:
        printed = Decimal(raw)
        expected = -printed if negative else printed
        if Decimal(str(row.get("value"))) != expected or _text(row.get("unit")) != unit:
            return False
    except InvalidOperation:
        return False
    row_raw = _text(row.get("raw_value_text"))
    if unit == "%":
        row_raw = row_raw.removesuffix("%")
    if row_raw.startswith(("+", "-")):
        if row_raw.startswith("-") != negative:
            return False
        row_raw = row_raw[1:]
    return row_raw == raw


def _basis_and_direction(match, month):
    basis = match["basis"]
    if match.re is _SIGNED:
        negative = match["sign"] == "-"
        if basis == "环比上月":
            return ("mom", basis, negative, "absolute_change", ("减少",) if negative else ("增加",))
        comparison = "explicit_reference" if basis.endswith("同期均值") else "yoy"
        return (comparison, basis, negative, "absolute_change", ("低", "减少") if negative else ("高", "增加"))
    prefix = "同比" if basis.startswith("同比") else "环比"
    previous_month = match["previous_month"]
    if previous_month and (month is None or int(previous_month) != (month - 1 or 12)):
        return None
    direction = match["direction"]
    measure = {"%": "relative_change", "个百分点": "rate_change"}.get(match["unit"])
    if measure is None:
        return None
    return (
        "yoy" if prefix == "同比" else "mom",
        basis + direction,
        direction in {"下降", "回落", "减少"},
        measure,
        (direction,),
    )


def _observation_proved(row, entry, quote, inherited, period):
    pieces = entry.split("，")
    base = _LEVEL.fullmatch(pieces[0])
    if not base:
        return False
    label = base["metric"]
    if not _subject_proved(row, label, inherited):
        return False
    category = next((v for suffix, v in _CATEGORY.items() if label.endswith(suffix)), None)
    if row.get("metric_category") != category:
        return False
    metrics = _metric_forms(label, inherited)
    statement = _text(row.get("statement")).rstrip("。")
    stated_period = _PERIOD_FIELD.match(statement)
    if stated_period:
        if _period_key(stated_period) != period:
            return False
        statement = statement[stated_period.end():].lstrip("，")
    measure = row.get("measure_type")
    if measure == "level":
        if (
            not quote.endswith(pieces[0])
            or _text(row.get("metric")) not in metrics
            or row.get("comparison_kind") != "unknown"
            or row.get("comparison_basis_text")
            or not _number_proved(row, base["number"], base["unit"], False)
        ):
            return False
        return any(
            statement == metric + verb + base["number"] + base["unit"]
            for metric in metrics for verb in ("", "为", "达到")
        )
    candidates = [piece for piece in pieces[1:] if piece == quote]
    if len(candidates) != 1:
        return False
    matched = _SIGNED.fullmatch(quote) or _WORD_CHANGE.fullmatch(quote)
    if not matched:
        return False
    details = _basis_and_direction(matched, period[2])
    if not details:
        return False
    comparison, basis, negative, expected_measure, directions = details
    suffix = {"yoy": "同比变化", "mom": "环比变化"}.get(comparison)
    accepted_metrics = metrics | {metric + suffix for metric in metrics} if suffix else metrics
    if (
        measure != expected_measure
        or row.get("comparison_kind") != comparison
        or _text(row.get("comparison_basis_text")) != basis
        or _text(row.get("metric")) not in accepted_metrics
        or not _number_proved(row, matched["number"], matched["unit"], negative)
    ):
        return False
    statement_basis = matched["basis"]
    if matched.re is _WORD_CHANGE and statement_basis.startswith("环比"):
        statement_basis = "环比"
    return any(
        statement == metric + statement_basis + direction + matched["number"] + matched["unit"]
        for metric in metrics for direction in directions
    )


def recover(row, evidence, page, diagnostics):
    """Keep the written month or year and clear asof when its entire claim is proved."""
    if set(diagnostics) != {"invalid_asof_iso_date"} or row.get("kind") != "observed":
        return {}
    period_field = _PERIOD_FIELD.fullmatch(_text(row.get("period_text")))
    if not period_field or row.get("asof") != _date_code(_period_key(period_field)):
        return {}
    period = _period_key(period_field)
    source = _source_sentence(row, evidence, page)
    if not source:
        return {}
    sentence, quote = source
    anchors = list(_ANCHOR.finditer(sentence))
    if len(anchors) != 1:
        return {}
    anchor = anchors[0]
    if _period_key(anchor) != period:
        return {}
    name = _text(row.get("source_name"))
    if name:
        if anchor["attribution"] != name or row.get("source_role") != "data_producer":
            return {}
    elif anchor["attribution"] or row.get("source_role") != "unknown":
        return {}
    before = sentence[:anchor.start()]
    if re.search(r"据|根据|较|同比|预计|预测|假设|若|计划", before):
        return {}
    entries = sentence[anchor.end():].split(";")
    first = _LEVEL.fullmatch(entries[0].split("，")[0])
    if not first:
        return {}
    inherited = _country_prefix(first["metric"]) if _subject_proved(row, first["metric"], "") else ""
    proved = [
        entry for entry in entries
        if _observation_proved(row, entry, quote, inherited, period)
    ]
    return {"asof": None} if len(proved) == 1 else {}
