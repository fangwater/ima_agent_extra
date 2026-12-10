"""Remove a literal pct unit from an otherwise proved percentage-point change."""

import re

from .bound_interval_claim import _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source
from .historical_fact_fields import _number
from .historical_native_fact_revision import native_source_crops
from .historical_percentage_change import text
from .luna_digest_v2_router import _native_column_flows, bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .verbatim_fact_fields import _metadata_anchors

VERSION = "printed-pct-rate-changes-v1"
REVISION = "revision-projection-v1-printed-pct-rate-changes"
DIAGNOSTIC = "raw_value_text_ambiguous_number"
PROOF_KEY = "printed_pct_rate_change_proof"
REVIEW_REASON = "printed_pct_rate_change_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_pct_rate_change_reprojection_differs"
UNPROVED = "printed_pct_change_owner_sign_or_frequency_unproved"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_DIAGNOSTIC_FREE = KEEP_ROW_PROOF = NEEDS_REPORT_PAGES = True

_NUM = r"\d{1,3}(?:\.\d{1,6})?"
_POSITIVE = r"增加|增长|上涨|上升|提高|提升"
_NEGATIVE = r"减少|下降|下跌|降低|回落"
_REF = r"环比上周|较上周|周环比|同比|环比"
_RATE_LABEL = re.compile(r"开工率|开工负荷|开工|装置负荷|综合负荷|产能利用率|鲜销率|库容率|毛利率|盈利率")
_PCT = re.compile(rf"(?<![0-9.+-])(?P<ref>{_REF})?(?P<move>{_POSITIVE}|{_NEGATIVE})?(?P<amount>[+-]?{_NUM})pct(?=$|[,)。;!?])", re.I)
_CLAIM = re.compile(rf"(?P<ref>{_REF})?(?P<move>{_POSITIVE}|{_NEGATIVE})(?P<amount>{_NUM})个?百分点(?=$|[,。;!?])")
_QUALIFIED = re.compile(r"预计|预期|预测|估算|约|近|超过|以下|以上|不足|高于|低于|至少|若|或将|假设|将要|计划|并未|尚未")
_BREAK = re.compile(r"[。;!?•●▪➢]")
_PARENTHESES = re.compile(rf"{_NUM}%\((?P<entry>(?:{_REF})?[+-]{_NUM}pct)\)$", re.I)


def plausible(row):
    raw = text(row.get("raw_value_text"))
    return bool(row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
                and row.get("kind") == "observed" and row.get("measure_type") == "rate_change"
                and row.get("unit") in {"百分点", "个百分点"} and re.fullmatch(rf"[+-]?{_NUM}pct", raw, re.I)
                and _number(row.get("value")) not in (None, 0)
                and row.get("comparison_kind") in {None, "unknown", "yoy", "wow"}
                and (row.get("evidence") or {}).get("source_kind") in {"native_block", "native_adjacent_blocks"})


def _direction(amount, verb):
    expected = -1 if re.fullmatch(_NEGATIVE, verb or "") else 1 if re.fullmatch(_POSITIVE, verb or "") else None
    if amount.startswith(("+", "-")):
        literal = -1 if amount[0] == "-" else 1
        return literal if expected in {None, literal} else None
    return expected


def _match(row, quote, statement, before):
    entered = text(row["raw_value_text"])[:-3]
    stored = _number(row["value"])
    matches = list(_PCT.finditer(quote))
    paraphrases = list(_CLAIM.finditer(statement))
    if len(matches) != 1 or len(paraphrases) != 1:
        return None
    printed, stated = matches[0], paraphrases[0]
    direction = _direction(printed["amount"], printed["move"])
    if (direction is None or direction != _direction(stated["amount"], stated["move"])
            or abs(stored) != _number(printed["amount"].lstrip("+-")) or abs(stored) != _number(stated["amount"])
            or abs(stored) != abs(_number(entered)) or (stored < 0) != (direction < 0)
            or entered.startswith(("+", "-")) and _number(entered) != stored):
        return None
    lead = before + quote[:printed.start()]
    claim_lead = statement[:stated.start()]
    if _QUALIFIED.search(lead) or _QUALIFIED.search(claim_lead):
        return None
    metric = list(_RATE_LABEL.finditer(lead))
    stated_metric = _RATE_LABEL.findall(claim_lead)
    declared = _RATE_LABEL.findall(text(row.get("metric")) + text(row.get("subject")))
    if not metric or not stated_metric or metric[-1][0] not in declared or metric[-1][0] != stated_metric[-1]:
        return None
    ref = printed["ref"]
    if ref != stated["ref"]:
        return None
    basis, kind = text(row.get("comparison_basis_text")), row.get("comparison_kind")
    expected_kind = "yoy" if ref == "同比" else "wow" if ref in {"环比上周", "较上周", "周环比"} else None
    if expected_kind:
        if (kind, basis) != (expected_kind, ref):
            return None
    elif kind not in {None, "unknown"} or basis:
        return None
    if not ref and not _PARENTHESES.search(quote):
        return None
    immediate_owner = re.split(r"[,;。]", lead[:metric[-1].end()])[-1]
    if text(row["subject"]) not in immediate_owner:
        return None
    return printed, entered


def _literal(snippet, page):
    blocks = [row for row in page.get("blocks", ()) if row.get("bbox") and row.get("text")]
    runs = ["\n".join(row["text"] for row in chain) for chain in _native_column_flows(blocks)]
    runs.extend(row["text"] for row in blocks)
    literals = set()
    for raw in runs:
        normalized = text(raw)
        if normalized.count(snippet) == 1:
            start = normalized.index(snippet)
            offsets = [i for i, char in enumerate(raw) for _ in text(char)]
            literals.add(raw[offsets[start]:offsets[start + len(snippet) - 1] + 1])
    return literals.pop() if len(literals) == 1 else None


def proof(row, page, physical, digest, prepared_ref=None, *, pages=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    evidence = row["evidence"]
    found = _window(row, evidence, page)
    if not found or bind_quote_to_page(row["quote"], page, allow_elision=False) != evidence:
        return None
    quote, before, _ = map(text, found)
    prefix = _BREAK.split(before)[-1]
    period = text(row.get("period_text"))
    block = text(evidence["matched_text"])
    if block.count(quote) == 1:
        bounded_prefix = block[:block.index(quote)]
        if bounded_prefix and prefix.endswith(bounded_prefix) and (not period or period in bounded_prefix + quote):
            prefix = bounded_prefix
    matched = _match(row, quote, text(row["statement"]).rstrip("。"), prefix)
    if not matched:
        return None
    token, scalar = matched
    scoped = prefix + quote
    lead = prefix + quote[:token.start()]
    if (not _source_entity(row, evidence, lead, scoped) or not _supported_date(row, page, pages, lead, scoped)
            or not _supported_source(row, page, pages, lead)):
        return None
    if period and period not in lead:
        return None
    anchors = _metadata_anchors(row, page, pages, lead)
    if anchors is None:
        return None
    # Reproduce the owner, comparison unit and untouched metadata on paper.
    # If the original quote was short, bind its preceding words independently.
    source_span = _literal(scoped, page)
    source_evidence = bind_quote_to_page(source_span, page, allow_elision=False) if source_span else None
    if not source_evidence or not source_evidence["source_kind"].startswith("native_"):
        return None
    original = set(evidence["block_ids"])
    if not original <= set(source_evidence["block_ids"]):
        return None
    native = native_literal_lines(physical, source_evidence, source_span)
    if not native:
        return None
    mask = None
    if not all(native_line_visibility(physical, native)):
        mask = watermarked_native_line_proof(physical, native)
        if not mask:
            return None
    if anchors and not native_source_crops(physical.parent, {
        "source_span": row["quote"], "evidence": evidence, "metadata_anchors": anchors,
    }, pages):
        return None
    return {"rule_version": VERSION, "pdf_sha256": digest, "fields": {"raw_value_text": scalar},
            "printed_change": token[0], "old_raw_value_text": row["raw_value_text"], "evidence": evidence,
            "native_lines": native, "watermark_proof": mask, "metadata_anchors": anchors,
            "full_printed_span": source_span, "full_printed_evidence": source_evidence}
