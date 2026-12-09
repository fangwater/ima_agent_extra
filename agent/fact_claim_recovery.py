"""Bounded repairs for scalar facts with uniquely located source evidence."""

import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from .luna_digest_v2_fact_norm import resolve_fact_asof, standard_unit
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import _page_ocr_lines, normalize_binding_text

FACT_CLAIM_RECOVERY_VERSION = "fact-claim-recovery-v1"

_NUMBER = r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_CHANGE = r"日收跌|日收涨|下跌|上涨|下降|上升|回落|回升|减少|增加|下滑|收跌|收涨|下行|上行|扩大|缩小|收低|收高|增长|微涨|微跌|增|减|涨|跌|降|升"
_NEGATIVE = {"日收跌", "下跌", "下降", "回落", "减少", "下滑", "收跌", "下行", "缩小", "收低", "微跌", "减", "跌", "降"}
_POINT = r"个百分点|百分点|个基点|基点|个BP|BP|pct"
_REFERENCE = (
    r"(?:较上一(?:工作日|交易日|统计日|周|月)|较前一(?:工作日|交易日|周|月|夜)|较上年同期|较去年同期|"
    r"较(?:上|前)(?:周[一二三四五六日天]|周|月|日|夜)|较(?:昨|今)日|较上一期|"
    r"较\d{1,2}月\d{1,2}日|较周[一二三四五六日天])(?:的)?(?:(?:收盘|开盘|结算)(?:价)?)?|同比|环比"
)
_NON_EXACT = re.compile(r"未能|并未|并非|不是|(?:不|未|无)(?:" + _CHANGE + r")|超过|不足|不超过|以上|以下|至少|至多|[<>≥≤]")
_AMBIGUOUS_RATE = re.compile(r"开工|利用率|占比|比率|收益率|利率|税率|利润率|盈利率|集中度|含水率|履约率|出油率|报价率|空置率|概率|份额|分位|指数点")
_AMOUNT_METRIC = re.compile(r"价格|涨跌幅|涨幅|跌幅|利润|盈利|产量|销量|面积|产能|库存|消费|需求|供给|供应|排产|投资|进出口|出口|进口|销售额|成交|净值|持仓|运量|资金|订单|运费|报价|失业人数|就业人数")
_LEVEL_METRIC = re.compile(r"价|指数|利润|盈利|产量|销量|运行率|利用率|开工率|开工负荷|库存|仓单|成交量|供给|供应|就业人数|在产产能|(?:相对|之|的)?倍数|配额")
_CHANGE_METRIC = re.compile(r"变化(?:量|率)?$|变动(?:量|率)?$|涨跌|增幅|降幅|涨幅|跌幅|变化率|增加量|减少量|净投放|净回笼")
_TECH = r"压力|支撑|阻力"
_BREAK = r"[。！？；;]"
_CLAUSE_BREAK = r"(?:[，、。！？；;]|,(?!\d{3}(?!\d)))"


def _text(value):
    return normalize_binding_text(value or "").translate(str.maketrans("（）％", "()%"))


def _decimal(value):
    try:
        number = Decimal(str(value).replace(",", "").replace("−", "-"))
        return number if number.is_finite() else None
    except InvalidOperation:
        return None


def _bound_sentence(row, evidence, page):
    """Require one visual occurrence and a verbatim span in the supplied binding."""
    if (
        not evidence
        or not evidence.get("bboxes")
        or evidence.get("page_number") != page.get("page_number")
        or evidence.get("source_kind") not in ("native_block", "native_adjacent_blocks", "native_multi_blocks", "ocr_line", "ocr_adjacent_lines")
    ):
        return "", ""
    quote = _text(row.get("quote")).rstrip("。！？")
    proof = _text(evidence.get("matched_text"))
    if not quote or proof.count(quote) != 1:
        return "", ""
    if evidence["source_kind"].startswith("native"):
        units = page.get("blocks") or []
    else:
        units = [line for line in _page_ocr_lines(page) if not line.get("is_axis_tick")]
    if not units or _text("".join(unit.get("text") or "" for unit in units)).count(quote) != 1:
        return "", ""
    left, _, right = proof.partition(quote)
    return quote, re.split(_BREAK, left)[-1] + quote + re.split(_BREAK, right)[0]


def _source_change(row, quote, *, allow_physical=False):
    """Find one signed movement directly attached to its number and written unit."""
    raw = _text(row.get("raw_value_text"))
    unit = _text(row.get("unit"))
    valid_value = _decimal(row.get("value"))
    supported_units = [r"%", _POINT]
    if allow_physical and unit and unit not in ("%", "百分比", "倍") and standard_unit(unit) not in ("bp", "pct_pt", "%"):
        supported_units.append(re.escape(unit))
    matches = []
    for match in re.finditer(
        rf"(?P<cue>{_CHANGE})(?:了|幅度为)?(?P<number>{_NUMBER})(?P<unit>{'|'.join(supported_units)})(?![/／\d.%])",
        quote,
        re.I,
    ):
        number = _decimal(match["number"])
        negative = match["cue"] in _NEGATIVE
        if (number < 0 and not negative) or (match["number"].startswith("+") and negative):
            continue
        signed = number.copy_abs().copy_negate() if negative else number
        full = match["number"] + match["unit"]
        if valid_value == signed and raw in (full, match["number"], str(signed), str(signed.copy_abs())):
            matches.append((match, signed))
    return matches[0] if len(matches) == 1 else (None, None)


def _local_metric_anchor(subject, metric, statement, sentence):
    if subject and subject in sentence and subject in statement:
        return True
    # Exact contract codes and structural metric terms can anchor a quote whose subject
    # is expanded by the extraction. A generic "涨跌幅" is not an instrument.
    codes = re.findall(r"[A-Z]{1,4}[0-9]{3,4}", subject + metric + statement)
    if any(code in sentence and code in statement for code in codes):
        return True
    for cue in (_LEVEL_METRIC, _AMOUNT_METRIC):
        for term in cue.findall(metric):
            if len(term) >= 2 and term in statement and term in sentence and term not in {"涨跌幅", "涨幅", "跌幅"}:
                return True
    return False


def _recover_change(row, quote, sentence, diagnostics):
    if not diagnostics.intersection({
        "rate_change_requires_percentage_points_or_bp", "absolute_change_requires_level_unit",
        "relative_change_requires_percent_unit", "comparison_frequency_not_explicit",
        "comparison_basis_text_not_in_bound_evidence",
    }):
        return {}
    metric = _text(row.get("metric"))
    statement = _text(row.get("statement"))
    subject = _text(row.get("subject"))
    if not _local_metric_anchor(subject, metric, statement, sentence):
        return {}
    if _NON_EXACT.search(sentence) or _NON_EXACT.search(statement):
        return {}
    move, _ = _source_change(row, quote, allow_physical=True)
    patch = {}
    if move:
        unit = move["unit"]
        stmt_move, _ = _source_change(row, statement, allow_physical=True)
        if unit == "%":
            if (_AMOUNT_METRIC.search(metric) and not _AMBIGUOUS_RATE.search(metric + sentence)
                    and stmt_move and stmt_move["unit"] == unit):
                patch.update(measure_type="relative_change", unit="%")
        elif re.fullmatch(_POINT, unit, re.I):
            if (re.search(r"率|指数|占比|极差|跑[赢输]|收益差|比例|负荷|利差", metric + quote)
                    and stmt_move and re.fullmatch(_POINT, stmt_move["unit"], re.I)):
                patch.update(measure_type="rate_change", unit=unit, raw_value_text=move["number"] + unit)
        elif stmt_move and stmt_move["unit"] == unit:
            patch.update(measure_type="absolute_change")

    # "环比" explicitly states a previous period while leaving its duration unspecified.
    # Weekday/date and previous-night comparisons also have an explicit source reference.
    if move and diagnostics.intersection({"comparison_frequency_not_explicit", "comparison_basis_text_not_in_bound_evidence"}):
        start = move.start()
        left = re.split(_CLAUSE_BREAK, quote[:start])[-1]
        refs = list(re.finditer(_REFERENCE, left))
        if len(refs) == 1 and not re.search(_REFERENCE, quote[start:]):
            ref = refs[0][0]
            if ref == "环比" and re.search(r"环比(?:上|前|去年)", left):
                return patch
            from .luna_digest_v2_contract import _COMPARISON_FREQUENCY, _is_comparison_frequency_explicit

            current = row.get("comparison_kind")
            basis = _text(row.get("comparison_basis_text"))
            if basis and basis not in quote and basis not in (ref, ref + move["cue"]):
                return patch
            period = _text(row.get("period_text"))
            candidate = {**row, **patch, "comparison_basis_text": ref,
                         "period_text": period if period in sentence else None}
            explicit_kinds = [
                kind for kind in _COMPARISON_FREQUENCY
                if _is_comparison_frequency_explicit(
                    {**candidate, "comparison_kind": kind}, quote, sentence_proof=left + move[0],
                )
            ]
            if current in explicit_kinds:
                patch["comparison_basis_text"] = ref
            elif len(explicit_kinds) == 1 and current in {"unknown", "explicit_reference"}:
                patch.update(comparison_basis_text=ref, comparison_kind=explicit_kinds[0])
            elif not explicit_kinds and (
                (re.fullmatch(r"较(?:上一|前一)(?:工作日|交易日|统计日)", ref) and current == "dod")
                or (ref == "环比" and current in {"dod", "wow", "mom", "unknown", "explicit_reference"})
                or (re.fullmatch(r"较(?:周[一二三四五六日天]|上周[一二三四五六日天]|\d{1,2}月\d{1,2}日|前夜|前一夜)(?:的)?(?:(?:收盘|开盘|结算)(?:价)?)?", ref)
                    and current != "yoy")
            ):
                patch.update(comparison_basis_text=ref, comparison_kind="explicit_reference")
    return patch


def _technical_instrument(subject, statement, evidence, quote):
    proof = _text(evidence.get("matched_text"))
    prefix = proof.split(quote, 1)[0]
    # A same-block product paragraph may continue after the first sentence.
    # Keep at most the immediate preceding clause and require its instrument to match.
    parts = re.split(r"[。！？；;]", prefix)
    local = "。".join(parts[-2:]) + quote
    canonical = PRODUCT_SYNONYMS.get(subject, subject)
    product = PRODUCT_CATALOG.get(canonical, {})
    symbol = product.get("symbol")
    symbols = re.findall(r"[A-Z]{1,4}(?=(?:\d{3,4}合约|期权标的))", local)
    if symbols:
        return bool(symbol and set(symbols) == {symbol} and (subject in statement or symbol in statement))

    names = {subject}
    names.update(alias for alias, name in PRODUCT_SYNONYMS.items() if name == canonical and len(alias) >= 2 and alias.isalpha())
    hits = [
        (local.rfind(name), name)
        for name in names if name and name in local and (name in statement or subject in statement)
    ]
    if not hits:
        return False
    offset, label = max(hits)
    trailing = local[offset + len(label):]
    return not any(
        len(other) >= 2 and other not in names and other not in label and other in trailing
        for other in PRODUCT_CATALOG
    )


def _recover_technical_level(row, quote, sentence, evidence, diagnostics):
    if row.get("measure_type") != "range" or row.get("metric_category") != "price" or not diagnostics.intersection({
        "range_requires_bound_endpoints", "range_cannot_have_scalar_value", "invalid_decimal_value",
    }):
        return {}
    if (row.get("comparison_kind") not in (None, "unknown") or row.get("comparison_basis_text")
            or row.get("kind") not in {"observed", "estimate"}):
        return {}
    metric = _text(row.get("metric"))
    statement = _text(row.get("statement"))
    subject = _text(row.get("subject"))
    if not subject or not _technical_instrument(subject, statement, evidence, quote):
        return {}
    if re.search(r"如果|若|一旦|突破|跌破|失守|并非|不是|预计|预测|目标|或将", statement + sentence):
        return {}
    unit = _text(row.get("unit"))
    raw = _text(row.get("raw_value_text"))
    pattern = rf"(?:短期|短线|近期)?(?P<role>{_TECH})(?:位|参考|缺口)?(?:关注|在|于|为)?(?P<n>{_NUMBER})"
    matches = [
        match for match in re.finditer(pattern + rf"(?P<unit>{re.escape(unit)})(?P<qualifier>附近|左右)?(?=$|[。！？；，,;])", quote)
        if raw == match["n"] and match["role"] in metric
    ]
    if len(matches) != 1:
        return {}
    match = matches[0]
    role = match["role"]
    qualifier = match["qualifier"] or ""
    if any(other in statement + metric for other in ("压力", "支撑", "阻力") if other != role):
        return {}
    stated = re.search(
        rf"{role}(?:位|参考|缺口)?(?:关注|在|于|为|约为)?(?P<n>{_NUMBER})"
        + re.escape(unit) + r"(?P<qualifier>附近|左右)?[。.]?$", statement,
    )
    if not stated or stated["n"] != match["n"]:
        return {}
    if bool(qualifier) != bool(stated["qualifier"] or "约为" in stated[0]):
        return {}
    if _decimal(row.get("value")) not in (None, _decimal(match["n"])):
        return {}
    return {"measure_type": "level", "value": format(_decimal(match["n"]), "f"), "kind": "estimate"}


def _recover_level(row, quote, sentence, diagnostics):
    if not diagnostics.intersection({
        "qualitative_state_cannot_have_scalar_value", "relative_change_requires_percent_unit",
        "range_cannot_have_scalar_value", "level_cannot_have_comparison_kind",
    }):
        return {}
    metric = _text(row.get("metric"))
    statement = _text(row.get("statement"))
    subject = _text(row.get("subject"))
    raw = _text(row.get("raw_value_text"))
    unit = _text(row.get("unit"))
    if not raw or not unit or not subject or subject not in statement or subject not in sentence:
        return {}
    if _NON_EXACT.search(statement + quote) or re.search(r"分别|依次|前值|市场预期|上限|下限|区间", statement):
        return {}
    number = raw.removesuffix(unit)
    value = _decimal(number)
    if value is None or value != _decimal(row.get("value")) or not re.fullmatch(_NUMBER, number):
        return {}
    payload = re.escape(number + unit)
    if not re.search(rf"(?<![\d.,%+-]){payload}(?![\d%/])", quote):
        return {}
    if not _LEVEL_METRIC.search(metric) or _CHANGE_METRIC.search(metric):
        return {}
    pattern = rf"(?P<head>[\u4e00-\u9fffA-Za-z0-9]+?)(?:为|达到|录得|收于|收报|报|至)?{payload}(?=$|[，。！？；,;(]|持平)"
    source = [match for match in re.finditer(pattern, quote) if _LEVEL_METRIC.search(match["head"])]
    target = [match for match in re.finditer(pattern, statement) if _LEVEL_METRIC.search(match["head"])]
    if len(source) != 1 or len(target) != 1:
        return {}
    if re.search(rf"(?:{_REFERENCE}|{_CHANGE})$", source[0]["head"]):
        return {}
    if re.search(rf"(?:{_REFERENCE}|{_CHANGE})$", target[0]["head"]):
        return {}
    patch = {"measure_type": "level"}
    if row.get("comparison_kind") not in (None, "unknown"):
        # A separate comparison clause can coexist with the observed level.
        basis = _text(row.get("comparison_basis_text"))
        if not basis or basis not in quote or basis in source[0][0]:
            return {}
        patch["comparison_kind"] = "unknown"
    return patch


def _recover_qualitative_spread(row, quote, sentence, evidence, diagnostics):
    """A delivery-month spread label is an instrument, with no numeric spread observation."""
    if (
        row.get("measure_type") != "range"
        or "range_requires_bound_endpoints" not in diagnostics
        or row.get("value") is not None
        or row.get("unit")
        or row.get("comparison_kind") not in (None, "unknown")
        or row.get("comparison_basis_text")
    ):
        return {}
    match = re.fullmatch(
        r"(?P<label>(?:[1-9]|1[0-2])[-–—](?:[1-9]|1[0-2]))(?:月)?(?:合约)?价差"
        r"(?:小幅|略有|有所)?(?:收缩|扩大|走阔|收窄|持平)",
        quote,
    )
    if not match or _text(row.get("raw_value_text")) not in {"", match["label"]}:
        return {}
    subject = _text(row.get("subject"))
    statement = _text(row.get("statement"))
    if (
        not subject
        or not statement.rstrip("。").endswith(quote)
        or not re.search(r"价差|月差", _text(row.get("metric")))
        or re.search(r"预计|若|可能|暂无|尚未|并未|不是|没有", sentence)
    ):
        return {}
    if subject not in sentence:
        # For a standalone spread sentence, require independent matching anchors
        # on both sides with the adjacent quoted contract and its product alias.
        product = PRODUCT_CATALOG.get(PRODUCT_SYNONYMS.get(subject, subject), {})
        symbol = product.get("symbol")
        if not symbol or not symbol.isalpha():
            return {}
        before, _, after = _text(evidence.get("matched_text")).partition(quote)
        previous = re.split(_BREAK, before.rstrip("。！？；;"))[-1]
        following = re.split(_BREAK, after.lstrip("。！？；;"))[0]
        codes = set(re.findall(r"[A-Z]{1,4}(?=\d{3,4}(?!\d))", previous))
        aliases = {subject, *(name for name, canonical in PRODUCT_SYNONYMS.items() if canonical == subject)}
        if codes != {symbol} or not any(following.startswith(alias) and alias in statement for alias in aliases):
            return {}
    return {"measure_type": "qualitative_state", "raw_value_text": quote}


def _recover_point_delta(row, quote, diagnostics):
    """Swap an accidentally copied level for the separately quoted point change."""
    if row.get("measure_type") != "rate_change" or not diagnostics.intersection({
        "raw_value_text_not_in_bound_evidence", "decimal_differs_from_raw_value_text",
        "signed_change_contradicts_bound_evidence",
    }):
        return {}
    pattern = re.compile(
        rf"(?P<cue>{_CHANGE})(?P<number>{_NUMBER})(?P<unit>{_POINT})(?![\d.%])", re.I
    )
    source = list(pattern.finditer(quote))
    target = list(pattern.finditer(_text(row.get("statement"))))
    if len(source) != 1 or len(target) != 1:
        return {}
    source, target = source[0], target[0]
    number = _decimal(source["number"])
    absent_unit = _text(row.get("raw_value_text")).lstrip("+−-")
    if (
        number is None or number < 0
        or number != _decimal(target["number"])
        or target["cue"] != source["cue"]
        or standard_unit(source["unit"].replace("个BP", "BP")) != standard_unit(target["unit"].replace("个BP", "BP"))
        or absent_unit not in {source["number"], source["number"] + source["unit"]}
    ):
        return {}
    old_value = _decimal(row.get("value"))
    signed = number.copy_negate() if source["cue"] in _NEGATIVE else number
    if old_value != signed:
        before = quote[:source.start()]
        levels = list(re.finditer(rf"(?<![\d.,])({_NUMBER})%", before))
        if len(levels) != 1 or old_value != _decimal(levels[0][1]) or _text(row.get("unit")) != "%":
            return {}
    return {
        "value": format(signed, "f"),
        "unit": source["unit"].replace("个BP", "BP"),
        "raw_value_text": source["number"] + source["unit"],
    }


def _recover_date(row, quote, diagnostics):
    if "invalid_asof_iso_date" not in diagnostics:
        return {}
    old = _text(row.get("asof"))
    if not re.fullmatch(r"20\d{6}", old):
        return {}
    parsed = resolve_fact_asof(None, quote, raw_value_text=row.get("raw_value_text"))
    if not parsed or parsed.replace("-", "") != old:
        return {}
    if re.search(r"预计|预测|较|同比|原定|计划|发布于", quote):
        return {}
    return {"asof": parsed}


def recover(row, evidence, page, diagnostics):
    """Return field edits for independent re-projection and semantic review."""
    quote, sentence = _bound_sentence(row, evidence, page)
    if not quote:
        return {}
    diagnostics = set(diagnostics)
    patch = _recover_technical_level(row, quote, sentence, evidence, diagnostics)
    if not patch:
        patch = _recover_qualitative_spread(row, quote, sentence, evidence, diagnostics)
    if not patch and not _NON_EXACT.search(sentence + _text(row.get("statement"))):
        patch = _recover_point_delta(row, quote, diagnostics)
    if not patch:
        patch = _recover_change(row, quote, sentence, diagnostics)
    if not patch:
        patch = _recover_level(row, quote, sentence, diagnostics)
    patch.update(_recover_date(row, quote, diagnostics))
    return {key: value for key, value in patch.items() if value != row.get(key)}


_METADATA_FULL_DATE = re.compile(r"(?<!\d)(20\d{2})(?:年(\d{1,2})月(\d{1,2})日|[-./](\d{1,2})[-./](\d{1,2}))(?!\d)")
_METADATA_MONTH_DAY = re.compile(r"(?<!\d)(0?[1-9]|1[0-2])月(0?[1-9]|[12]\d|3[01])日")
_METADATA_ISSUE = re.compile(r"日报|晨报|早报|晚报|周报|日评|周评|周度报告|日度报告|期货研究|报告日期|发布日期|出刊日期|发布时间|交易提示|策略报告")
_METADATA_PRIOR = re.compile(r"(?:较|相比|相较|与|前值|去年|上年|同期|由|从)$")
_METADATA_ENTITY = re.compile(r"(?:[A-Z]{1,4}\d{3,4}|[\u4e00-\u9fff]{1,10}(?:公司|集团|企业|银行|交易所|协会))")
_ATTRIBUTION = re.compile(r"数据(?:显示|表明|确认)|公布|发布|统计|测算|调研|披露|预测|预计|估算|报告(?:称|指出)|称|认为")


def _metadata_span(row, evidence):
    quote = _text(row.get("quote")).rstrip("。！？")
    proof = _text(evidence.get("matched_text"))
    if not quote or proof.count(quote) != 1:
        return "", ""
    before, _, after = proof.partition(quote)
    left = re.split(_BREAK, before)[-1]
    right = re.split(_BREAK, after)[0]
    # Preserve the source clause for date and attribution checks, but test entity
    # ownership specifically before the value's own occurrence.
    context = left + quote + right
    raw = _text(row.get("raw_value_text"))
    if raw:
        raw_pattern = re.escape(raw)
        if raw[0].isdigit() or raw[0] in "+−-":
            raw_pattern = r"(?<![\d.%])" + raw_pattern
        if raw[-1].isdigit():
            raw_pattern += r"(?![\d.])"
        matches = list(re.finditer(raw_pattern, quote))
        unit = _text(row.get("unit"))
        if len(matches) != 1 and row.get("measure_type") == "level" and unit and not raw.endswith(unit):
            matches = [match for match in matches if quote[match.end():].startswith(unit)]
        if len(matches) != 1:
            return "", ""
        lead = left + quote[:matches[0].start()]
    else:
        lead = left + quote
    return lead, context


def _source_entity(row, evidence, lead, context):
    subject = _text(row.get("subject"))
    statement = _text(row.get("statement"))
    metric = _text(row.get("metric"))
    if not subject:
        return False
    if re.search(_TECH, metric):
        return _technical_instrument(subject, statement, evidence, _text(row.get("quote")).rstrip("。！？"))

    codes = set(re.findall(r"[A-Z]{1,4}\d{3,4}", subject + " " + metric + " " + statement))
    named = {subject}
    canonical = PRODUCT_SYNONYMS.get(subject, subject)
    if canonical in PRODUCT_CATALOG:
        named.add(canonical)
        named.update(name for name, product in PRODUCT_SYNONYMS.items()
                     if product == canonical and len(name) >= 2 and re.search(r"[\u4e00-\u9fff]", name))
    # A product code can stand for its explicit instrument. A generic field
    # such as inventory cannot stand for an otherwise absent owner.
    if codes:
        named = codes
    hits = [(match.end(), label) for label in named
            for match in re.finditer(re.escape(label), lead) if label in statement or label in metric]
    # An explicit monthly marker between country and a named statistic is a
    # period annotation, not a change in ownership of the statistic.
    named_series = re.fullmatch(r"(美国|中国|日本|英国|德国|法国|印度|智利)(非农就业人数|就业人数|矿产铜)", subject)
    if named_series:
        region, series = map(re.escape, named_series.groups())
        scope = rf"{region}(?:20\d{{2}}年)?\d{{1,2}}月(?:\d{{1,2}}日)?{series}"
        hits.extend((match.end(), subject) for match in re.finditer(scope, lead))
    if not hits:
        if row.get("measure_type") == "qualitative_state" and re.search(r"价差|月差", metric):
            probe = {**row, "measure_type": "range", "raw_value_text": None}
            return bool(_recover_qualitative_spread(
                probe, _text(row["quote"]).rstrip("。！？"), context, evidence, {"range_requires_bound_endpoints"}
            ))
        return False
    end, label = max(hits, key=lambda hit: (hit[0], len(hit[1])))
    tail = lead[end:]
    if re.search(r"分别|依次|对比|相比|另一|后者|前者", tail):
        return False
    if re.search(r"(?:^|[，,、；;])[^，,、；;]{0,18}(?:库存|产量|开工率|销量|消费量|持仓)", tail):
        # A new named owner after a comma starts a different series. Repeating
        # the exact metric alone is insufficient to carry the earlier owner.
        for clause in re.split(_CLAUSE_BREAK, tail)[1:]:
            if re.match(r"[\u4e00-\u9fffA-Za-z]{1,12}(?:企业|公司|集团|银行|行业)(?:的)?(?:库存|产量|开工率|销量|持仓)", clause):
                return False
    if any(entity not in named for entity in _METADATA_ENTITY.findall(tail)):
        return False
    return not any(
        len(other) >= 2 and other not in named and other not in label and other in tail
        for other in PRODUCT_CATALOG
    )


def _header_lines(page):
    blocks = [
        block for block in page.get("blocks", ()) if block.get("bbox") and (
            block["bbox"][1] <= 0.21
            or (block["bbox"][1] <= 0.28 and re.match(
                r"^(?:报告日期|发布日期|出刊日期|发布时间)[:：]", _text(block.get("text"))
            ))
        )
    ]
    lines = [line for block in blocks for line in (block.get("text") or "").splitlines() if line.strip()]
    if not lines:
        lines = [line.get("text", "") for line in _page_ocr_lines(page) if line["bbox"][1] <= 0.21]
    return lines[:12]


def _issue_date(page, pages):
    dates = set()
    cover = pages.get(1, page)
    for source in (cover,) if cover is page else (cover, page):
        lines = _header_lines(source)
        masthead = " ".join(lines[:6])
        option_masthead = bool(lines and _text(lines[0]).endswith("期权") and "期货有限公司" in masthead)
        for line in lines:
            text = _text(line)
            hits = list(_METADATA_FULL_DATE.finditer(text))
            if len(hits) != 1:
                continue
            hit = hits[0]
            if not (
                _METADATA_ISSUE.search(text)
                or (hit[0] == text and (_METADATA_ISSUE.search(masthead) or option_masthead))
            ):
                continue
            parts = tuple(int(value) for value in hit.groups() if value)
            try:
                dates.add(date(*parts))
            except ValueError:
                continue
    return next(iter(dates)) if len(dates) == 1 else None


def _supported_date(row, page, pages, lead, context):
    asof = row.get("asof")
    if asof is None:
        return True
    if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", str(asof)):
        return False
    try:
        expected = date.fromisoformat(str(asof))
    except ValueError:
        return False
    full = list(_METADATA_FULL_DATE.finditer(lead))
    if full:
        if len(full) != 1 or _METADATA_PRIOR.search(lead[:full[0].start()]):
            return False
        parts = tuple(int(value) for value in full[0].groups() if value)
        return parts == (expected.year, expected.month, expected.day) and not re.search(
            r"^(?:[-至到]\d|起至|至今)", lead[full[0].end():]
        )
    issue = _issue_date(page, pages)
    if issue is None:
        return False
    partial = list(_METADATA_MONTH_DAY.finditer(lead))
    if partial:
        if (
            len(partial) != 1
            or _METADATA_PRIOR.search(lead[:partial[0].start()])
            or any(year != str(issue.year) for year in re.findall(r"(20\d{2})年", lead))
        ):
            return False
        month, day = (int(value) for value in partial[0].groups())
        return (
            (expected.year, expected.month, expected.day) == (issue.year, month, day)
            and expected.month == issue.month
            and 0 <= (issue - expected).days <= 7
        )
    period = _text(row.get("period_text"))
    if _METADATA_MONTH_DAY.search(context) or re.search(r"\d{1,2}月|上周|下周|上月|去年|上年", period + lead):
        return False
    if period in {"今日", "当日", "本日", "昨日", "昨天"} and period in lead:
        reference = issue - timedelta(days=1) if period in {"昨日", "昨天"} else issue
        return expected == reference
    if row.get("kind") == "estimate" and re.search(_TECH, _text(row.get("metric"))):
        # Masthead issue date also dates the analyst's own level forecast when
        # no historical precision was supplied for the estimate.
        if expected != issue:
            return False
        if period in {"", "短期", "近期", "短线"}:
            return True
        weekday = "一二三四五六日"[issue.weekday()]
        return period == "周" + weekday and period in lead
    return False


def _supported_source(row, page, pages, lead):
    source = _text(row.get("source_name"))
    role = row.get("source_role") or "unknown"
    if not source:
        return role == "unknown"
    if len(source) < 2:
        return False
    source_pattern = re.escape(source)
    if re.fullmatch(r"[a-zA-Z0-9]+", source):
        source_pattern = r"(?<![a-zA-Z0-9])" + source_pattern + r"(?![a-zA-Z0-9])"
    if role == "report_publisher":
        headers = _text(" ".join(_header_lines(pages.get(1, page))))
        return re.search(source_pattern, headers, re.I) is not None
    for match in re.finditer(source_pattern, lead, re.I):
        before = lead[max(0, match.start() - 4):match.start()]
        after = lead[match.end():match.end() + 16]
        direct = re.match(r"(?:的|最新|日前){0,2}(?:" + _ATTRIBUTION.pattern + r")", after)
        heading = match.start() == 0 and after.startswith(("：", ":")) and _ATTRIBUTION.search(lead[match.end():])
        attribution_scope = lead[match.end():]
        if role == "data_producer" and not (
            direct and re.search(r"数据|发布|公布|统计|调研|披露|测算", direct[0])
        ):
            continue
        if direct or heading or re.search(r"(?:据|根据|援引|来源[:：])$", before):
            later = attribution_scope[direct.end():] if direct else attribution_scope
            if re.search(r"另据|另引|另有(?:调研|数据显示)|与此同时", later):
                continue
            if re.search(r"(?:协会|公司|机构|研究院|团队|[A-Za-z]{2,})[^，。！？；;]{0,4}(?:" + _ATTRIBUTION.pattern + ")", later):
                continue
            return True
    return False


def supported_metadata(row, page, pages):
    """Verify the candidate's date, owner, and attribution against its page evidence."""
    evidence = row.get("evidence") or {}
    if evidence.get("page_number") != page.get("page_number") or not evidence.get("bboxes"):
        return False
    lead, context = _metadata_span(row, evidence)
    if not context or not _source_entity(row, evidence, lead, context):
        return False
    if row.get("kind") == "observed" and re.search(r"如果|假设|若|一旦|尚未|并未", lead):
        return False
    date_lead = lead
    if re.search(_TECH, _text(row.get("metric"))):
        # A qualifying instrument heading immediately before the technical
        # level can date the same outlook paragraph.
        quote = _text(row.get("quote")).rstrip("。！？")
        prefix = _text(evidence.get("matched_text")).split(quote, 1)[0]
        preceding = re.split(_BREAK, prefix)[-2:-1]
        if preceding and _TECH not in preceding[0] and re.search(r"合约|期货|收盘", preceding[0]):
            date_lead = preceding[0] + "。" + lead
    return _supported_date(row, page, pages, date_lead, context) and _supported_source(row, page, pages, lead)
