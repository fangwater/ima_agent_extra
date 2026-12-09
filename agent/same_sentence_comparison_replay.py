"""Replay a stale comparison diagnostic when the complete scalar is printed in one sentence."""

import re

from . import named_period_flow
from .bound_interval_claim import _literal_span, _window
from .fact_claim_recovery import _supported_date, _supported_source, _text
from .historical_native_fact_revision import native_source_crops
from .historical_fact_fields import _matches_scalar
from .historical_printed_comparison import _BREAK, _CLAUSE, _CHANGE_KINDS, _DOWN, _UP, _metric_terms, _owner, _signed
from .luna_digest_v2_contract import SOURCE_ROLES
from .luna_digest_v2_router import bind_quote_to_page
from .verbatim_fact_fields import _metadata_anchors

VERSION = "same-sentence-comparison-replay-v1"
REVISION = "revision-projection-v1-same-sentence-comparison-replay"
DIAGNOSTIC = "comparison_frequency_not_explicit"
PROOF_KEY = "same_sentence_comparison_replay_proof"
REVIEW_REASON = "printed_same_sentence_comparison_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "same_sentence_comparison_reprojection_required"
DERIVED_NULL_FIELDS = ()
NEEDS_REPORT_PAGES = True
REQUIRE_DIAGNOSTIC_FREE = True
REQUIRE_ORIGINAL_EXTRACTION = True
UNPROVED = "unchanged_comparison_not_proved_from_original_sentence"

_REFERENCES = {
    "dod": r"(?:较|比)(?:昨日|前日|上一日|上日|前一日|(?:上一|上个|上一个|前一|前一个)交易日)|日(?:度)?环比",
    "wow": r"(?:较|比)(?:上一周|上周|前一周)(?![一二三四五六日天]|同期)|周(?:度)?环比",
    "mom": r"(?:较|比)(?:上一月|上个月|上月|前一月|前月)(?!同期)|月(?:度)?环比",
    "yoy": r"(?:较|比)(?:去年|上年)同期|同比",
}
_UNIT = (r"个百分点|百分点|个基点|基点|BP|bp|万吨/日|万桶/日|美元/吨|元/吨|元/公斤|元/头|"
         r"万盎司|万吨|万桶|万重箱|万重量箱|万手|万头|吨/日|重箱|吨|桶|手|头|张|元|%")
_MOVE = re.compile(
    rf"(?P<basis>{'|'.join(f'(?P<{key}>{pattern})' for key, pattern in _REFERENCES.items())}|(?P<bare>环比))"
    rf"(?:环比)?(?:小幅|大幅)?(?P<direction>{_UP}|{_DOWN}|涨幅(?:为)?|跌幅(?:为)?|变动)?"
    rf"(?P<amount>[+-]?(?:\d{{1,3}}(?:,\d{{3}})+|\d+)(?:\.\d+)?)(?P<unit>{_UNIT})(?![\d/A-Za-z度级])"
)
_RATE_OR_RATIO = re.compile("开工率|利用率|占比|利润率|增速|升贴水率|同比增幅|同比降幅")
_PRICE = re.compile("涨幅|跌幅|涨跌幅|收盘价|结算价|报价|价格")
_VETO = re.compile(r"预计|预估|预测|假设|如果|若|有望|可能|未能|并未|(?<!合)约|超过|逾|至少|左右|附近|以上|以下|区间|分别|依次|或者|折合|承压")
_WEEK = re.compile(r"(本周|上周|当周|最新一周|周度)(?![一二三四五六日天])")
_OBSERVATION_DATE = re.compile(r"^(?:截至|截止)?(?:20\d{2}年)?\d{1,2}月\d{1,2}日(?:当周|收盘)?$")
_PRICE_LEVEL_UNIT = rf"(?:{_UNIT}|美分/蒲式耳|美分/磅|美分/英担|林吉特/吨|美元/盎司|元/克|元/千克)"
_LEVEL = re.compile(rf"(?:现为|为|报|达|至|录得|收于|收报)?\d+(?:\.\d+)?{_PRICE_LEVEL_UNIT}$")
_BOUND = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9.()#%/,:、+\-]+$")


def plausible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
        and row.get("kind") == "observed" and row.get("measure_type") in {"absolute_change", "relative_change", "rate_change"}
        and row.get("comparison_kind") in _REFERENCES and row.get("source_role") in (None, *SOURCE_ROLES)
        and (row.get("evidence") or {}).get("source_kind", "").startswith("native_")
        and not named_period_flow.plausible(row)
        and _MOVE.search(_text(row.get("quote"))) is not None
    )


def _amount(row, match, lead, *, stated=False):
    kind = next((key for key in _REFERENCES if match[key]), None)
    if match["bare"] and (_WEEK.search(lead) or stated and row["comparison_kind"] == "wow"):
        kind = "wow"
    sign = _signed(match)
    if match["direction"] and match["direction"].startswith(("涨幅", "跌幅")):
        sign = _signed({**match.groupdict(), "direction": match["direction"][0]})
    return (
        sign is not None and kind == row["comparison_kind"]
        and row["measure_type"] == _CHANGE_KINDS.get(match["unit"], "absolute_change")
        and _matches_scalar(row, match["amount"], match["unit"], sign=-1 if sign < 0 else 1)
    )


def _metric(row, source, statement):
    found, stated = _metric_terms(source), _metric_terms(statement)
    declared = _metric_terms(_text(row.get("subject")) + _text(row.get("metric")))
    if found or stated:
        if found and stated and found[-1] == stated[-1] and found[-1] in declared:
            return True
        # A comparison metric can name the comparator without repeating the owner metric.
        return bool(found and stated and found[-1] == stated[-1] and found[-1] in _text(row.get("subject")))
    metric = _text(row.get("metric"))
    return bool(row.get("metric_category") == "price" and _PRICE.search(metric))


def _owning_prefix(source, statement, row):
    if not statement or not _BOUND.fullmatch(statement.replace("，", ",")):
        return False
    period = _text(row.get("period_text"))
    # The preceding clause must contain the printed owner. An intervening
    # level value may be omitted from the standalone comparison statement.
    parts = _CLAUSE.split(source.rstrip(",，"))
    if not parts:
        return False
    label = re.sub(r"^(?:截至|截止)(?:20\d{2}年)?\d{1,2}月\d{1,2}日(?:当周|收盘)?", "", parts[-1])
    if not label:
        return False
    options = {label, _LEVEL.sub("", label)}
    for candidate in tuple(options):
        for prefix in (period, "国内", period + "国内"):
            if prefix and candidate.startswith(prefix):
                options.add(candidate.removeprefix(prefix))
    if statement in options:
        return True
    # A dated statement may repeat the nearest preceding, explicitly dated clause.
    if len(parts) >= 2 and _OBSERVATION_DATE.fullmatch(parts[-2]):
        return any(statement == parts[-2] + "," + option for option in options)
    return False

def analyze(row, page, pages):
    if not plausible(row) or page.get("page_number") != row.get("page_number"):
        return "not_eligible", None
    evidence = row["evidence"]
    window = _window(row, evidence, page)
    if not window or bind_quote_to_page(row["quote"], page) != evidence:
        return "original_evidence_drift", None
    quote, before, after = map(_text, window)
    if _BREAK.search(quote):
        return "mixed_sentence", None
    prefix = _BREAK.split(before)[-1]
    sentence = prefix + quote + _BREAK.split(after, maxsplit=1)[0]
    candidates = [match for match in _MOVE.finditer(sentence)
                  if len(prefix) <= match.start() and match.end() <= len(prefix) + len(quote) and _amount(row, match, sentence[:match.start()])]
    statement = _text(row.get("statement")).rstrip("。")
    stated = list(_MOVE.finditer(statement))
    if len(candidates) != 1 or len(stated) != 1 or not _amount(row, stated[0], statement[:stated[0].start()], stated=True) or stated[0].end() != len(statement):
        return "scalar_direction_or_comparison_unproved", None
    shown, restated = candidates[0], stated[0]
    lead = sentence[:shown.start()]
    summary_lead = statement[:restated.start()]
    end = sentence[shown.end():]
    if (_VETO.search(lead + shown[0] + summary_lead) or _VETO.search(end.split(",", maxsplit=1)[0])
            or end and not _CLAUSE.match(end) and not re.match(r"(?:至|到)\d", end)):
        return "scope_or_measure_conflict", None
    basis = _text(row.get("comparison_basis_text"))
    if basis and not shown[0].startswith(basis):
        return "basis_outside_printed_comparison", None
    if row["measure_type"] == "relative_change" and _RATE_OR_RATIO.search(lead + summary_lead):
        return "ratio_versus_points_unproved", None
    if shown["bare"] and not _WEEK.search(_CLAUSE.split(lead.rstrip(",，"))[-1]):
        return "weekly_label_not_attached_to_the_printed_owner", None
    if not _metric(row, lead, summary_lead) or not _owning_prefix(lead, summary_lead, row):
        return "owner_or_metric_phrase_changed", None
    span = sentence[:shown.end()]
    period = _text(row.get("period_text"))
    owning_row = {**row, "statement": row["statement"] + " " + _text(row.get("metric"))}
    region = _text(row.get("region"))
    if (period and period not in lead or region and region not in lead or not _owner(owning_row, lead, span)
            or not _supported_date(row, page, pages, lead, span) or not _supported_source(row, page, pages, lead)):
        return "subject_date_or_attribution_unproved", None
    literal = _literal_span(span, page)
    binding = bind_quote_to_page(literal, page) if literal else None
    if not binding or not binding.get("bboxes") or not binding["source_kind"].startswith("native_"):
        return "complete_sentence_cannot_rebind", None
    anchors = _metadata_anchors(row, page, pages, span)
    if anchors is None:
        return "edition_or_attribution_anchor_unproved", None
    return "source_supported", {
        "rule_version": VERSION, "rule": "unchanged_scalar_comparison_explicit_in_printed_sentence",
        "fields": {}, "source_span": literal, "evidence": binding, "original_evidence": evidence,
        "printed_reference": shown["basis"], "printed_scalar": shown["amount"] + shown["unit"],
        "metadata_anchors": anchors,
    }


def proof(row, page, pdf_page, digest, prepared_ref=None, *, pages=None):
    pages = pages or {page["page_number"]: page}
    _, result = analyze(row, page, pages)
    if not result:
        return None
    crops = native_source_crops(pdf_page.parent, result, pages)
    return {**result, "native_crops": crops} if crops else None
