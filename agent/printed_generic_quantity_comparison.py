"""Retain a printed previous-period comparison without assigning its frequency."""

import re

from .bound_interval_claim import _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source
from .historical_fact_fields import _matches_scalar
from .historical_native_fact_revision import native_source_crops
from .historical_percentage_change import text
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .verbatim_fact_fields import _metadata_anchors

VERSION = "printed-generic-quantity-comparison-v1"
REVISION = "revision-projection-v1-printed-generic-quantity-comparison"
DIAGNOSTIC = "comparison_frequency_not_explicit"
PROOF_KEY = "printed_generic_quantity_comparison_proof"
REVIEW_REASON = "printed_generic_quantity_comparison_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_generic_quantity_reprojection_differs"
UNPROVED = "printed_generic_quantity_comparison_unproved"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_DIAGNOSTIC_FREE = KEEP_ROW_PROOF = NEEDS_REPORT_PAGES = True

_UP = r"增加|增长|增|上升|上涨"
_DOWN = r"减少|下滑|下降|减|下跌"
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,6})?"
_UNIT = r"万吨|吨|万桶|万张|万重箱|万重量箱|万手|万头|手|张|万车|辆|万台|万千升|千升|万吨/日|吨/日"
_METRIC = r"(?:净)?进口(?:量)?|出口(?:量)?|总库存|库存(?:量)?|到港(?:总量|量)?|(?:总)?产量|仓单(?:数量|量)?|(?:表观)?消费(?:量)?|销量|产销(?:量)?|成交量|发运(?:总量|量)?|(?:净)?持仓量"
_OWNER = re.compile(rf"(?P<owner>[\u3400-\u9fffA-Za-z0-9+.-]{{2,45}}?)(?P<metric>{_METRIC})(?:为|录得|至|达)?"
                    rf"(?:(?P<level>{_AMOUNT})(?P<unit>{_UNIT}))?$")
_CHANGE = re.compile(rf"环比(?P<direction>{_UP}|{_DOWN})?(?P<amount>[+-]?{_AMOUNT})(?P<unit>{_UNIT})(?=$|[。,;!?、])")
_CUTOFF = re.compile(r"[。;!?•●▪➢]")
_VETO = re.compile(r"预计|预估|预期|预测|假设|如果|若|或将|可能|约|接近|左右|附近|以上|以下|"
                   r"不少于|不足|超过|分别|依次|范围|尚未|并未")
_OTHER_REFERENCE = re.compile(
    r"周度|月度|日度|季度|年度|(?<!周期)周环比|月环比|日环比|年环比|同比|"
    r"本周|本月|本季|本年|上周|上月|上季|上年|昨日|前日|前一日|本期|当周|当月|当日|"
    r"上一个|上一|前一|前值|上一期|前一期|过去\d+|较|对比|以来"
)


def plausible(row):
    return (row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
            and row.get("kind") == "observed" and row.get("measure_type") == "absolute_change"
            and row.get("comparison_kind") in {"dod", "wow", "mom", "yoy"}
            and row.get("comparison_basis_text") == "环比" and re.fullmatch(_UNIT, text(row.get("unit")))
            and _CHANGE.search(text(row.get("quote")))
            and (row.get("evidence") or {}).get("source_kind") in {"native_block", "native_adjacent_blocks"})


def _sign(amount, verb):
    sign = -1 if re.fullmatch(_DOWN, verb or "") else 1 if re.fullmatch(_UP, verb or "") else None
    if amount.startswith(("+", "-")):
        shown = -1 if amount[0] == "-" else 1
        return shown if sign in {None, shown} else None
    return sign


def _decide(row, quote, before, statement):
    change = list(_CHANGE.finditer(quote))
    paraphrase = list(_CHANGE.finditer(statement))
    if len(change) != 1 or len(paraphrase) != 1:
        return None
    shown, stated = change[0], paraphrase[0]
    if stated.end() != len(statement) or shown["unit"] != stated["unit"] or shown["unit"] != text(row["unit"]):
        return None
    direction = _sign(shown["amount"], shown["direction"])
    if (direction is None or _sign(stated["amount"], stated["direction"]) != direction
            or not all(_matches_scalar(row, item["amount"], item["unit"], sign=direction) for item in (shown, stated))):
        return None
    lead = before + quote[:shown.start()]
    chosen = lead.rstrip("，,")
    source_name = _OWNER.search(chosen)
    claimed_name = _OWNER.fullmatch(statement[:stated.start()].rstrip("，,"))
    if (not source_name or not claimed_name or
            source_name["owner"] != claimed_name["owner"] or source_name["metric"] != claimed_name["metric"]
            or source_name["level"] and source_name["unit"] != row["unit"]):
        return None
    label = source_name["owner"] + source_name["metric"]
    measure = text(row.get("metric"))
    if source_name["metric"] not in measure and label not in text(row.get("subject")):
        return None
    if (_VETO.search(lead + shown[0] + statement) or _OTHER_REFERENCE.search(lead + statement)
            or len(re.findall(r"环比", lead + shown[0])) != 1):
        return None
    period, region = (text(row.get(key)) for key in ("period_text", "region"))
    if any(field and field not in lead for field in (period, region)):
        return None
    return lead, lead + shown[0], shown


def proof(row, page, physical, digest, prepared_ref=None, *, pages=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    evidence = row["evidence"]
    found = _window(row, evidence, page)
    if not found or bind_quote_to_page(row["quote"], page, allow_elision=False) != evidence:
        return None
    quote, before, _ = map(text, found)
    matched = evidence["matched_text"]
    normalized = text(matched)
    if normalized.count(quote) != 1:
        return None
    previous = _CUTOFF.split(before)[-1]
    prefix = _CUTOFF.split(normalized[:normalized.index(quote)])[-1]
    if not previous.endswith(prefix) or _VETO.search(previous) or _OTHER_REFERENCE.search(previous):
        return None
    decision = _decide(row, quote, prefix, text(row["statement"]).rstrip("。"))
    if not decision:
        return None
    lead, scoped, change = decision
    if (not _source_entity(row, evidence, lead, scoped)
            or not _supported_date(row, page, pages, lead, scoped)
            or not _supported_source(row, page, pages, lead)
            or normalized.count(scoped) != 1):
        return None
    start = normalized.index(scoped)
    offsets = [i for i, char in enumerate(matched) for _ in text(char)]
    literal = matched[offsets[start]:offsets[start + len(scoped) - 1] + 1]
    if bind_quote_to_page(literal, page, allow_elision=False) != evidence:
        return None
    anchors = _metadata_anchors(row, page, pages, lead)
    if anchors is None or anchors and not native_source_crops(physical.parent, {
        "source_span": literal, "evidence": evidence, "metadata_anchors": anchors,
    }, pages):
        return None
    native = native_literal_lines(physical, evidence, literal)
    if not native:
        return None
    mask = None
    if not all(native_line_visibility(physical, native)):
        mask = watermarked_native_line_proof(physical, native)
        if not mask:
            return None
    return {"rule_version": VERSION, "pdf_sha256": digest, "fields": {"comparison_kind": "explicit_reference"},
            "old_comparison_kind": row["comparison_kind"], "printed_comparison": change[0],
            "printed_literal": literal, "evidence": evidence, "native_lines": native,
            "watermark_proof": mask, "metadata_anchors": anchors}
