"""Propose comparison fields for a native statement with a generic prior period."""

import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _text
from .historical_fact_fields import _matches_scalar
from .historical_printed_comparison import _BREAK, _EXACT, _RISK
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "historical-comparison-scope-fields-v1"
DIAGNOSTIC = "comparison_frequency_not_explicit"
_FIXED = {"dod", "wow", "mom", "yoy"}
_GENERIC_REFERENCE = r"环比(?:较?(?:前值|上期|上一期|前一期))?|较(?:前值|上期|上一期|前一期)"
_QUALITATIVE = re.compile(
    rf"(?P<basis>{_GENERIC_REFERENCE})(?P<state>持平|不变|持稳|上涨|下跌|上升|下降|回升|回落|"
    r"增加|减少|大增|大降|走高|走低)(?=$|[，,、])"
)
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_LEVEL = re.compile(
    rf"(?:为|报收|报|达)?{_NUMBER}(?:%|万吨|万桶|吨|桶|元/吨|美元/吨|元/公斤|张|天|元)$"
)
_SEPARATOR = re.compile(r"[，、]|,(?!\d{3}(?!\d))")
_NAMED_CADENCE = re.compile(r"(?:月|周|日|季|年)度|(?:周|月|年)均|(?:周|月|年)(?:产量|库存|变化)")
_SCOPE_RISK = re.compile(r"虽|若|或将|预判|尚未|继续观察|[与和及、]|分别")
_WORD = re.compile(r"[\u3400-\u9fffA-Za-z0-9#()/·&.+-]+")
_METRIC_SUFFIX = re.compile(r"(?:环比)?(?:变化|变动|变幅|变动情况)$|环比$")
_ISSUE = re.compile(
    r"^(?:截至(?:20\d{2}年)?\d{1,2}月\d{1,2}日|本周|上周|当周|今[日天]|昨[日天]|周[一二三四五六日])"
)
_WINDOWS = {
    "本周": "wow", "当周": "wow", "周内": "wow",
    "本月": "mom", "当月": "mom", "月内": "mom",
    "年初至今": "yoy", "今年": "yoy", "年内": "yoy",
}
_RETURN = re.compile(
    rf"(?P<window>{'|'.join(_WINDOWS)})"
    rf"(?P<owner>[\u3400-\u9fffA-Za-z0-9]{{0,30}}?)累计"
    rf"(?P<direction>上涨|下跌|增加|减少)(?P<number>{_NUMBER})(?P<unit>%|万吨|吨|元/吨|元)"
    r"(?=$|[，,、])"
)
_OTHER_BENCHMARK = re.compile(r"相比|同期|对比|相对|环比|同比|较|为基准|为基期|以.*计")


def plausible(row):
    if (DIAGNOSTIC not in (row.get("diagnostics") or ()) or row.get("comparison_kind") not in _FIXED
            or row.get("kind") != "observed"):
        return False
    quote = _text(row.get("quote")).rstrip("。！？；;")
    if row.get("measure_type") == "qualitative_state":
        return row.get("value") is None and bool(_QUALITATIVE.search(quote))
    return row.get("measure_type") in {"relative_change", "absolute_change"} and bool(_RETURN.search(quote))


def _name(phrase):
    return _ISSUE.sub("", phrase).rstrip("也仍均则")


def _scope(row, lead, statement_lead):
    printed = _name(lead)
    stated = _name(statement_lead)
    owner = _text(row.get("subject"))
    metric = _METRIC_SUFFIX.sub("", _text(row.get("metric")))
    return (
        len(owner) >= 2 and owner in printed and owner in stated
        and printed == stated and _WORD.fullmatch(printed)
        and (metric in printed if metric else printed == owner)
    )


def _qualitative_fields(row, quote, left, sentence):
    matches = list(_QUALITATIVE.finditer(sentence))
    if len(matches) != 1 or _EXACT.search(sentence) or _RISK.search(sentence):
        return None
    match = matches[0]
    if not len(left) <= match.start() < match.end() <= len(left) + len(quote):
        return None
    state, basis = match["state"], match["basis"]
    stored_basis = _text(row.get("comparison_basis_text"))
    if (stored_basis not in {"", basis, match[0]}
            or _text(row.get("raw_value_text")) not in {"", state, match[0]}):
        return None
    parts = _SEPARATOR.split(sentence[:match.start()])
    lead = parts[-1]
    if not lead and len(parts) >= 2 and _LEVEL.search(parts[-2]):
        lead = parts[-2] + sentence[match.start() - 1]
    stated = _text(row.get("statement")).rstrip("。！？")
    stated_matches = list(_QUALITATIVE.finditer(stated))
    if len(stated_matches) != 1 or _EXACT.search(stated) or _RISK.search(stated):
        return None
    claim = stated_matches[0]
    if claim["state"] != state or claim["basis"] not in {basis, "环比" if basis.startswith("环比") else basis}:
        return None
    printed_name = _LEVEL.sub("", lead.rstrip("，,、"))
    if (
        not _scope(row, printed_name, stated[:claim.start()])
        or _SCOPE_RISK.search(printed_name)
        or _NAMED_CADENCE.search(printed_name + stated[:claim.start()])
    ):
        return None
    return lead + match[0], "qualitative_generic_prior_period", {
        "comparison_kind": "explicit_reference", "comparison_basis_text": basis,
    }


def _cumulative_fields(row, quote, left, sentence):
    matches = list(_RETURN.finditer(sentence))
    if len(matches) != 1:
        return None
    match = matches[0]
    if not len(left) <= match.start() < match.end() <= len(left) + len(quote):
        return None
    cadence, unit = match["window"], match["unit"]
    direction = -1 if match["direction"] in {"下跌", "减少"} else 1
    owner = _text(row.get("subject"))
    lead = sentence[:match.start()]
    if (
        not owner or row["comparison_kind"] != _WINDOWS[cadence]
        or row.get("measure_type") != ("relative_change" if unit == "%" else "absolute_change")
        or not _matches_scalar(row, match["number"], unit, sign=direction)
        or not (match["owner"] == owner and not lead or not match["owner"] and lead == owner)
        or _text(row.get("comparison_basis_text")) not in {"", cadence, cadence + "累计"}
        or _text(row.get("period_text")) not in {"", cadence}
        or "累计" not in _text(row.get("metric"))
        or _RISK.search(lead + match[0])
    ):
        return None
    statement = _text(row.get("statement")).rstrip("。！？")
    # Restrict the statement tail to the printed continuation. This prevents
    # changing the relation when the statement added a benchmark or new fact.
    if not statement.startswith(lead + match[0]) or not sentence.startswith(statement):
        return None
    if _OTHER_BENCHMARK.search(sentence):
        return None
    return lead + match[0], "cumulative_change_without_printed_benchmark", {
        "comparison_kind": "unknown", "comparison_basis_text": None,
    }


def decision(row, evidence, page):
    """Return a field proposal with native evidence and its original diagnostics."""
    if not plausible(row) or row.get("page_number") != page.get("page_number"):
        return None
    window = _window(row, evidence, page)
    if not window:
        return None
    quote, before, after = map(_text, window)
    if _BREAK.search(quote):
        return None
    left = _BREAK.split(before)[-1]
    sentence = left + quote + _BREAK.split(after, maxsplit=1)[0]
    assess = _qualitative_fields if row["measure_type"] == "qualitative_state" else _cumulative_fields
    proposal = assess(row, quote, left, sentence)
    if proposal is None:
        return None
    span, rule, fields = proposal
    # Preserve the previous evidence and status. A receipt certifies only
    # the comparison relation, independent of dates, attribution and admission.
    literal = _literal_span(span, page)
    bound = bind_quote_to_page(literal, page) if literal else None
    if not bound or not bound.get("source_kind", "").startswith("native_") or not bound.get("bboxes"):
        return None
    return {
        "rule_version": VERSION,
        "rule": rule,
        "fields": fields,
        "source_span": literal,
        "evidence": bound,
        "diagnostics": row["diagnostics"],
    }
