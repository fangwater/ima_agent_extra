"""Verify explicit comparable periods on the same native narrative measure."""

import re

from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _supported_date, _supported_source, _text
from .historical_fact_fields import _matches_scalar
from .historical_printed_comparison import (
    _BREAK, _CLAUSE, _CHANGE_KINDS, _DOWN, _RISK, _UP, _bound_lead, _metric_terms, _owner, _signed,
)
from .luna_digest_v2_router import bind_quote_to_page
from .verbatim_fact_fields import _metadata_anchors

VERSION = "historical-explicit-narrative-frequency-v1"
FREQUENCY = "comparison_frequency_not_explicit"
_BASIS = "comparison_basis_text_not_in_bound_evidence"
_REFERENCES = {
    "上周": "wow", "前一周": "wow", "上月": "mom", "前一月": "mom", "前月": "mom",
    "昨日": "dod", "前一日": "dod", "上一交易日": "dod", "前一交易日": "dod",
    "上一工作日": "dod", "前一工作日": "dod",
}
_REF = "|".join(sorted(_REFERENCES, key=len, reverse=True))
_UNIT = (r"个百分点|百分点|个基点|基点|BP|bp|万吨/日|万桶/日|美元/吨|元/吨|元/公斤|元/头|"
         r"万盎司|万吨|万桶|万重箱|万重量箱|万手|万头|吨/日|重箱|吨|桶|手|头|张|元|%")
_MOVE = re.compile(
    rf"(?P<reference>(?:相比|较|比)(?P<period>{_REF}))"
    rf"(?:环比|比)?(?:小幅|大幅)?(?P<direction>{_UP}|{_DOWN})"
    rf"(?P<amount>[+-]?(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d+)?)(?P<unit>{_UNIT})(?![/A-Za-z度级])"
)
_SCOPE = re.compile(r"如果|假设|若|未能|并未|预计|预测|预估|约|超过|以上|以下|分别")
_RATE = re.compile(r"开工率|利用率|占比|升贴水率|利润率")


def plausible(row):
    return (FREQUENCY in (row.get("diagnostics") or ()) and bool(_MOVE.search(_text(row.get("quote")))))


def _validated_amount(row, match):
    if not match:
        return False
    signed = _signed(match)
    return (
        signed is not None and row.get("measure_type") == _CHANGE_KINDS.get(match["unit"], "absolute_change")
        and _matches_scalar(row, match["amount"], match["unit"], sign=-1 if signed < 0 else 1)
    )


def decision(row, evidence, page, pages):
    """Return one field proposal only when the comparative phrase owns the scalar."""
    diagnostics = set(row.get("diagnostics") or ())
    if (not plausible(row) or diagnostics - {FREQUENCY, _BASIS}
            or row.get("kind") != "observed" or not evidence or not evidence.get("bboxes")
            or not evidence.get("source_kind", "").startswith("native_")
            or row.get("page_number") != page.get("page_number")
            or evidence.get("page_number") != page.get("page_number")
            or page.get("page_number") not in pages):
        return None
    window = _window(row, evidence, page)
    if not window:
        return None
    quote, before, after = map(_text, window)
    if _BREAK.search(quote):
        return None
    prior = _BREAK.split(before)[-1]
    sentence = prior + quote + _BREAK.split(after, maxsplit=1)[0]
    choices = [m for m in _MOVE.finditer(sentence)
               if len(prior) <= m.start() and m.end() <= len(prior) + len(quote) and _validated_amount(row, m)]
    if len(choices) != 1:
        return None
    match = choices[0]
    expected = _REFERENCES[match["period"]]
    if row.get("comparison_kind") != expected:
        return None
    basis = _text(row.get("comparison_basis_text"))
    if basis and basis != match["reference"] and not match[0].startswith(basis):
        return None
    lead = _bound_lead(sentence, match, _UNIT)
    stated = _text(row.get("statement")).rstrip("。")
    statement_matches = [m for m in _MOVE.finditer(stated) if _validated_amount(row, m)]
    if len(statement_matches) != 1:
        return None
    same = statement_matches[0]
    if (_REFERENCES[same["period"]] != expected or _signed(same) != _signed(match)
            or stated[same.end():] or _RISK.search(stated)):
        return None
    lead_terms = _metric_terms(lead)
    stmt_terms = _metric_terms(stated[:same.start()])
    declared_terms = _metric_terms(_text(row.get("subject")) + _text(row.get("metric")))
    if (not lead_terms or not stmt_terms or lead_terms[-1] != stmt_terms[-1] or lead_terms[-1] not in declared_terms
            or match["unit"] == "%" and _RATE.search(lead_terms[-1])):
        return None
    start = match.start() - len(lead)
    context = sentence[start:match.end()]
    prev_clause = _CLAUSE.split(sentence[:start].rstrip("，,、"))[-1]
    if (_SCOPE.search(context) or re.match(r"如果|若|假设|预计", prev_clause)
            or sentence[match.end():] and not _CLAUSE.match(sentence, match.end())):
        return None
    period = _text(row.get("period_text"))
    if (period and period not in lead or not _supported_date(row, page, pages, lead, context)
            or not _supported_source(row, page, pages, lead) or not _owner(row, lead, context)):
        return None
    literal = _literal_span(context, page)
    binding = bind_quote_to_page(literal, page) if literal else None
    if (not binding or not binding.get("bboxes") or not binding["source_kind"].startswith("native_")
            or _text(binding.get("matched_text")).count(context) != 1):
        return None
    anchors = _metadata_anchors(row, page, pages, context)
    if anchors is None:
        return None
    return {"rule": VERSION, "fields": {"quote": literal, "comparison_basis_text": match["reference"]},
            "evidence": binding, "source_span": literal, "metadata_anchors": anchors,
            "comparison_frequency": {"kind": expected, "reference": match["reference"]}}
