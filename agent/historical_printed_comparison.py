"""Recover generic comparison wording from a uniquely bound native sentence."""

import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source, _text
from .historical_fact_fields import _matches_scalar, _number
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page
from .verbatim_fact_fields import _metadata_anchors

VERSION = "historical-printed-comparison-v1"
DIAGNOSTIC = "comparison_frequency_not_explicit"
_BASIS_DIAGNOSTIC = "comparison_basis_text_not_in_bound_evidence"
_BASE = r"环比(?:(?:较|比)?(?:上一期|前一期|上期|前期))?|(?:较|比)(?:上一期|前一期|上期|前期)"
_METRIC = re.compile(
    r"发运量|到港量|出货量|表观消费量|消费量|成交量|持仓量|核定产能利用率|产能利用率|"
    r"开工率|负荷|仓单量|仓单|库存量|库存|日耗|产量|产能|存栏|均价|收盘价|报价|价格|基差|价差|利润|毛利|运价"
)
_UP = r"增加|增长|上涨|上升|回升|上行|提高|上调|扩大|增|涨|升"
_DOWN = r"减少|下降|下跌|回落|下行|下调|降低|收窄|缩小|减|跌|降"
_MOVE = re.compile(
    rf"(?<!同)(?P<basis>{_BASE})(?:小幅|继续|再)?(?P<direction>{_UP}|{_DOWN}|变化|变动)?"
    r"(?P<amount>[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?P<unit>个百分点|百分点|个基点|基点|BP|bp|%|元/吨度|美元/吨|元/吨|元/公斤|元/头|"
    r"万吨/日|吨/日|万吨|万桶|万重箱|万平方米|万手|万头|重箱|吨|桶|手|头|张|天|元)"
    r"(?![/A-Za-z度级])"
)
_CHANGE_KINDS = {"%": "relative_change", "个百分点": "rate_change", "百分点": "rate_change",
                 "个基点": "rate_change", "基点": "rate_change", "BP": "rate_change", "bp": "rate_change"}
_BREAK = re.compile(r"[。！？；;•●▪➢]")
_CLAUSE = re.compile(r"[，、]|,(?!\d{3}(?!\d))")
_EXACT = re.compile(
    r"(?:周度?|月度?|日度?|季度?|年度?)环比|同比|环比(?:上周|上月|昨日)|"
    r"(?:较|比)(?:(?:上一|上个|前一|上|前)(?:交易日|工作日|日|周|月|季度|季|年)|昨[日天]|去年)"
    r"(?![期])"
)
_RISK = re.compile(r"如果|假设|若|未能|并未|预计|预测|预估|约|超过|以上|以下|区间|分别")
_TIME = re.compile(
    r"(?:本|上|当|前)(?:周|月|期|季|日)|周[一二三四五六日天]|"
    r"(?:月|周|日|季度)度|\d{1,2}月(?:\d{1,2}日)?|20\d{2}[-/]\d{1,2}|"
    r"截至|截止|今[日天]|昨[日天]|当前|最新"
)
_RATE_LEVEL = re.compile(r"开工率|利用率|负荷")
_INFERRED_FREQUENCY = re.compile(r"(?:日度?|周度?|月度?|季度?)环比")
_INFERRED_WEEK = re.compile(r"周度变化")
_WEEK_WINDOW = re.compile(r"周度|(?:本|上|当)周(?![一二三四五六日天])")
_DATE_CLAUSE = re.compile(
    r"(?:\d+[、.]?)?(?:自|截至|截止)(?:20\d{2}年)?\d{1,2}月\d{1,2}日(?:当周|收盘)?"
)
_ATTRIBUTION_CLAUSE = re.compile(r"(?:据|根据)[\u4e00-\u9fffA-Za-z]{2,18}(?:统计|数据显示|发布|公布)")
_EQUIVALENT_METRICS = {"库存量": "库存", "仓单量": "仓单"}
_AMBIGUOUS_WEEKDAY = re.compile(r"(?:本|上|当)周[一二三四五六](?:大品种|大地区|大产区)")


def screen(row):
    """Classify the stored row before opening its archives."""
    diagnostics = set(row.get("diagnostics") or ())
    evidence = row.get("evidence") or {}
    if DIAGNOSTIC not in diagnostics:
        return "outside_frequency_diagnostic"
    if row.get("comparison_kind") not in {"dod", "wow", "mom"}:
        return "outside_generic_prior_period"
    if not evidence.get("source_kind", "").startswith("native_") or "|" in str(row.get("quote")):
        return "table_or_non_native"
    quote = _text(row.get("quote"))
    source = _text(evidence.get("matched_text"))
    if not re.search(_BASE, quote):
        if re.search(r"变动", quote):
            return "change_without_prior_period"
        return "no_generic_comparison_in_quote"
    if row.get("kind") != "observed" or row.get("measure_type") not in {
        "absolute_change", "relative_change", "rate_change"
    }:
        return "non_scalar_or_non_observed"
    if not _MOVE.search(source):
        return "no_attached_supported_unit"
    if not diagnostics <= {DIAGNOSTIC, _BASIS_DIAGNOSTIC}:
        return "additional_diagnostics"
    return "candidate"


def _signed(match):
    amount = _number(match["amount"])
    direction = match["direction"] or ""
    if re.fullmatch(_DOWN, direction):
        return None if match["amount"].startswith("+") else -abs(amount)
    if re.fullmatch(_UP, direction):
        return None if amount < 0 else amount
    if match["amount"].startswith(("+", "-", "−")):
        return amount
    return None


def _owner(row, lead, span):
    declared = _text(row.get("subject")) + _text(row.get("statement"))
    products = {product for product in PRODUCT_CATALOG if len(product) >= 2 and product in declared}
    printed = {product for product in PRODUCT_CATALOG if product in lead}
    printed.update(product for label, product in PRODUCT_SYNONYMS.items() if len(label) >= 2 and label in lead)
    return products <= printed and _source_entity(row, {"matched_text": span}, lead, span)


def _metric_terms(text):
    return [_EQUIVALENT_METRICS.get(term, term) for term in _METRIC.findall(text)]


def _bound_lead(sentence, ref, units):
    """Extend over a level and contiguous date/attribution clauses."""
    before = sentence[:ref.start()]
    clauses = _CLAUSE.split(before)
    index = len(clauses) - 1
    if not _METRIC.search(clauses[index]):
        if clauses[index] or index == 0:
            return ""
        index -= 1
        if not _METRIC.search(clauses[index]) or not re.search(rf"\d(?:{units})$", clauses[index]):
            return ""
    while index and (
        _DATE_CLAUSE.fullmatch(clauses[index - 1]) or _ATTRIBUTION_CLAUSE.fullmatch(clauses[index - 1])
    ):
        index -= 1
    return before[-sum(map(len, clauses[index:])) - (len(clauses) - index - 1):]


def analyze(row, evidence, page, pages):
    """Return a deterministic disposition and proof for the historical census."""
    status = screen({**row, "evidence": evidence})
    if status != "candidate":
        return status, None
    window = _window(row, evidence, page)
    if not window:
        return "original_binding_unavailable", None
    quote, left, right = map(_text, window)
    sentence_left = _BREAK.split(left)[-1]
    sentence_right = _BREAK.split(right, maxsplit=1)[0]
    sentence = sentence_left + quote + sentence_right
    if _BREAK.search(quote):
        return "competing_reference_or_uncertain_context", None
    quote_end = len(sentence_left) + len(quote)
    refs = [
        ref for ref in _MOVE.finditer(sentence)
        if len(sentence_left) <= ref.start() and ref.end() <= quote_end
    ]
    if len(refs) != 1:
        return "comparison_amount_not_unique_in_sentence", None
    ref = refs[0]
    unit = ref["unit"]
    value = _signed(ref)
    if (
        value is None or row["measure_type"] != _CHANGE_KINDS.get(unit, "absolute_change")
        or not _matches_scalar(row, ref["amount"], unit, sign=-1 if value < 0 else 1)
    ):
        return "unit_sign_or_value_mismatch", None

    statement = _text(row.get("statement"))
    stated = list(_MOVE.finditer(statement))
    if (
        len(stated) != 1 or _EXACT.search(statement) or _RISK.search(statement)
        or stated[0]["basis"] not in {ref["basis"], "环比" if ref["basis"].startswith("环比") else ref["basis"]}
        or stated[0]["unit"] != unit or _signed(stated[0]) != value
    ):
        return "statement_mismatch", None

    level_units = r"%|元/吨度|美元/吨|元/吨|元/公斤|元/头|万吨|万桶|万重箱|吨|桶|手|头|张|天|元"
    lead = _bound_lead(sentence, ref, level_units)
    metrics = _metric_terms(lead)
    claim_metrics = _metric_terms(statement[:stated[0].start()])
    labelled = _metric_terms(_text(row.get("subject")) + _text(row.get("metric")))
    if not metrics or not claim_metrics or metrics[-1] != claim_metrics[-1] or metrics[-1] not in labelled:
        return "metric_outside_comparison_clause", None
    if unit == "%" and _RATE_LEVEL.search(metrics[-1]):
        return "rate_percent_could_be_percentage_points", None

    start = ref.start() - len(lead)
    local_end = _CLAUSE.search(sentence, ref.end())
    local = sentence[start:local_end.start() if local_end else len(sentence)]
    if _EXACT.search(local) or _RISK.search(local):
        return "competing_reference_or_uncertain_context", None
    before_lead = _CLAUSE.split(sentence[:start].rstrip("，,、"))
    if before_lead and re.match(r"如果|若|假设", before_lead[-1]):
        return "competing_reference_or_uncertain_context", None
    end = ref.end()
    continuation = re.match(rf"(?:至|到)[+−-]?\d+(?:\.\d+)?(?:{level_units})", sentence[end:])
    if continuation:
        end += continuation.end()
    if end < len(sentence) and not _CLAUSE.match(sentence, end):
        return "comparison_amount_has_unparsed_suffix", None
    normalized = sentence[start:end]
    period = _text(row.get("period_text"))
    measured_lead = re.split(r"[:：]", lead)[-1]
    if (
        (period and period not in lead) or not _TIME.search(measured_lead)
        or _AMBIGUOUS_WEEKDAY.search(measured_lead)
        or not _supported_date(row, page, pages, lead, normalized)
    ):
        return "observation_period_unproven", None
    if not _owner(row, lead, normalized) or not _supported_source(row, page, pages, lead):
        return "owner_or_attribution_unproven", None
    basis = _text(row.get("comparison_basis_text"))
    if basis and basis != ref["basis"] and not (
        (basis == period and basis in lead) or ref[0].startswith(basis)
    ):
        return "unsupported_existing_benchmark", None

    span = _literal_span(normalized, page)
    bound = bind_quote_to_page(span, page) if span else None
    if not bound or not bound.get("bboxes") or _text(bound.get("matched_text")).count(normalized) != 1:
        return "source_span_not_uniquely_bound", None
    anchors = _metadata_anchors(row, page, pages, normalized)
    if anchors is None:
        return "metadata_anchor_unbound", None
    fields = {"comparison_kind": "explicit_reference", "comparison_basis_text": ref["basis"]}
    metric = row["metric"]
    patched_metric = _INFERRED_FREQUENCY.sub("环比", metric)
    if not _WEEK_WINDOW.search(measured_lead):
        patched_metric = _INFERRED_WEEK.sub("变化", patched_metric)
    if patched_metric != metric:
        fields["metric"] = patched_metric
    if span != row["quote"]:
        fields["quote"] = span
    return "proved", {
        "fields": fields, "rule": "printed_generic_prior_period",
        "rule_version": VERSION, "source_span": span, "evidence": bound,
        "metadata_anchors": anchors, "diagnostic_overrides": [],
    }


def decision(row, evidence, page, pages):
    return analyze(row, evidence, page, pages)[1]
