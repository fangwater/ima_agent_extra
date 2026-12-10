"""Revalidate a printed percentage interval under the current endpoint parser."""

from decimal import Decimal
import re

from .bound_interval_claim import _window
from .fact_claim_recovery import _supported_date, _supported_source
from .historical_native_fact_revision import native_source_crops
from .historical_percentage_change import text
from .luna_digest_v2_contract import _range_bounds
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .verbatim_fact_fields import _metadata_anchors

VERSION = "printed-percentage-intervals-v1"
REVISION = "revision-projection-v1-printed-percentage-intervals"
DIAGNOSTIC = "range_requires_bound_endpoints"
PROOF_KEY = "printed_percentage_interval_proof"
REVIEW_REASON = "printed_percentage_interval_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_percentage_interval_reprojection_differs"
UNPROVED = "printed_percentage_interval_scope_unproved"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_DIAGNOSTIC_FREE = KEEP_ROW_PROOF = NEEDS_REPORT_PAGES = True

_PERCENT = r"(?P<lower>\d{1,3}(?:\.\d{1,5})?)%(?:[-—–~至到])(?P<upper>\d{1,3}(?:\.\d{1,5})?)%"
_END = r"(?=(?:区间|范围|之间)?(?:不变)?(?:$|[,。;!?]))"
_CLAUSE = re.compile(r"[。;!?•●▪➢]")
_UNCERTAIN = re.compile(r"预计|预测|估计|或将|可能|意味着|如果|若|一旦|倘若|假如|假使|假定|假设|尚未|并未|尚待|计划|约")
_FED = r"美联储|美国联邦储备委员会|(?:美国)?(?:美联储)?联邦公开市场委员会(?:\(FOMC\))?|FOMC"
_FUND = r"联邦基金利率(?:的?目标区间)?"
_PLACE = r"(?:维持在|维持于|保持在|保持于)"
_DECISION = r"(?:\d{1,2}月)?(?:\d{1,2}日)?(?:议息会议)?(?:以\d{1,2}:\d{1,2}投票结果)?(?:决定|宣布|公布(?:\d{1,2}月)?议息决议)?"
_FED_HEAD = re.compile(
    rf"(?P<owner>{_FED}){_DECISION}"
    rf"(?:将{_FUND}{_PLACE}|(?:维持|保持){_FUND}(?:在|于|为)?|{_FUND}仍为)$"
)
_POLICY_SUBJECT = re.compile(rf"(?:(?:美国|美联储)?{_FUND}|美联储|联邦基金目标区间)")


def plausible(row):
    raw = text(row.get("raw_value_text"))
    match = re.fullmatch(_PERCENT, raw)
    return bool(match and row.get("diagnostics") == [DIAGNOSTIC]
                and row.get("review_status") == "needs_code_repair" and row.get("kind") == "observed"
                and row.get("measure_type") == "range" and row.get("value") is None and row.get("unit") == "%"
                and row.get("comparison_kind") in (None, "unknown") and not row.get("comparison_basis_text")
                and (row.get("evidence") or {}).get("source_kind") in {"native_block", "native_adjacent_blocks"}
                and raw in text(row.get("quote")) and raw in text(row.get("statement"))
                and _POLICY_SUBJECT.fullmatch(text(row.get("subject")))
                and (bounds := _range_bounds(raw)) and Decimal(0) <= bounds[0] < bounds[1] <= Decimal(100))


def _candidate(row, source, statement, anchor):
    raw = text(row["raw_value_text"])
    source_matches = list(re.finditer(re.escape(raw) + _END, source))
    statement_matches = list(re.finditer(re.escape(raw) + _END, statement))
    if len(source_matches) != 1 or len(statement_matches) != 1:
        return None
    shown, stated = source_matches[0], statement_matches[0]
    if not anchor[0] <= shown.start() < shown.end() <= anchor[1]:
        return None
    lead, claimed = source[:shown.start()], statement[:stated.start()]
    if _UNCERTAIN.search(lead) or _UNCERTAIN.search(claimed):
        return None
    fed, fed_claim = _FED_HEAD.search(lead), _FED_HEAD.search(claimed)
    if not (fed and fed_claim and re.fullmatch(
        r"联邦基金利率(?:目标区间)?|目标区间|利率(?:水平|区间|目标区间)?", text(row.get("metric"))
    )):
        return None
    # A policy decision identifies its named decider directly. Any intermediary
    # listed in the fact still needs a separate, explicit attribution.
    role_proved = row.get("source_role") == "data_producer" and text(row.get("source_name")) == fed["owner"]
    return lead, role_proved


def proof(row, page, physical, digest, prepared_ref=None, *, pages=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    evidence = row["evidence"]
    source = _window(row, evidence, page)
    if not source or bind_quote_to_page(row["quote"], page, allow_elision=False) != evidence:
        return None
    quote, before, after = map(text, source)
    lead = _CLAUSE.split(before)[-1]
    suffix = _CLAUSE.split(after, maxsplit=1)[0]
    local = lead + quote + suffix
    statement = text(row["statement"]).rstrip("。!?")
    bound = _candidate(row, local, statement, (len(lead), len(lead) + len(quote)))
    if not bound:
        return None
    owner_span, role_proved = bound
    if (not _supported_date(row, page, pages, owner_span, local)
            or not role_proved and not _supported_source(row, page, pages, owner_span)):
        return None
    period = text(row.get("period_text"))
    if period and period not in owner_span:
        return None
    raw = text(row["raw_value_text"])
    proof_span = owner_span + raw
    matched = evidence["matched_text"]
    normalized = text(matched)
    if normalized.count(proof_span) != 1:
        return None
    start = normalized.index(proof_span)
    offsets = [i for i, char in enumerate(matched) for _ in text(char)]
    native_span = matched[offsets[start]:offsets[start + len(proof_span) - 1] + 1]
    native_evidence = bind_quote_to_page(native_span, page, allow_elision=False) if native_span else None
    if native_evidence != evidence:
        return None
    anchors = _metadata_anchors(row, page, pages, proof_span)
    if anchors is None or anchors and not native_source_crops(physical.parent, {
        "source_span": native_span, "evidence": native_evidence, "metadata_anchors": anchors,
    }, pages):
        return None
    native = native_literal_lines(physical, native_evidence, native_span)
    if not native:
        return None
    mask = None
    if not all(native_line_visibility(physical, native)):
        mask = watermarked_native_line_proof(physical, native)
        if not mask:
            return None
    lo, hi = _range_bounds(raw)
    return {"rule_version": VERSION, "pdf_sha256": digest, "fields": {}, "evidence": evidence,
            "native_span": native_span, "native_lines": native, "watermark_proof": mask,
            "metadata_anchors": anchors, "printed_interval": {"lower": str(lo), "upper": str(hi), "unit": "%"},
            "printed_metric": "federal_funds_target"}
