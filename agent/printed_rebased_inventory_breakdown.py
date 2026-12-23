"""Bind a generic comparison in a printed lithium inventory reconciliation."""

import re

from . import printed_generic_quantity_comparison as generic
from .bound_interval_claim import _window
from .historical_fact_fields import _matches_scalar, _number
from .historical_percentage_change import text
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof

VERSION = "printed-rebased-inventory-breakdown-v1"
REVISION = "revision-projection-v1-printed-rebased-inventory-breakdown"
DIAGNOSTIC = generic.DIAGNOSTIC
PROOF_KEY = "printed_rebased_inventory_breakdown_proof"
REVIEW_REASON = "printed_rebased_inventory_breakdown_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_rebased_inventory_breakdown_reprojection_differs"
UNPROVED = "printed_rebased_inventory_subtotal_or_comparison_unproved"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_DIAGNOSTIC_FREE = KEEP_ROW_PROOF = True

_PERIOD = "更新口径后"
_LABELS = ("碳酸锂上游库存", "正极厂库存", "贸易库存", "电芯厂及其他库存", "总库存")
_LABEL = "|".join(_LABELS)
_PART = re.compile(rf"(?P<label>{_LABEL})(?P<level>{generic._AMOUNT})吨[,，]"
                   rf"(?P<change>环比(?P<delta>[+-]{generic._AMOUNT})吨)")
_PLAIN_PART = rf"(?:{_LABEL}){generic._AMOUNT}吨,环比[+-]{generic._AMOUNT}吨"
_LIST = re.compile(rf"{_PERIOD}[,:]{_PLAIN_PART}(?:[;,]{_PLAIN_PART}){{4}}(?=$|。)")



def plausible(row):
    return bool(generic.plausible(row) and row.get("unit") == "吨" and text(row.get("period_text")) == _PERIOD
                and not any(row.get(k) for k in ("asof", "source_name", "region", "price_basis"))
                and row.get("source_role") in {None, "unknown"} and
                text(row.get("subject")) in {*_LABELS[1:], "碳酸锂总库存"})


def _select(row, source):
    groups = list(_LIST.finditer(source))
    if len(groups) != 1:
        return None
    group, = groups
    if re.split(r"[。;!?]", source[:group.start()])[-1]:
        return None
    members = list(_PART.finditer(group[0]))
    if tuple(part["label"] for part in members) != _LABELS:
        return None
    amounts = [{key: _number(part[key]) for key in ("level", "delta")} for part in members]
    if any(sum(entry[k] for entry in amounts[:-1]) != amounts[-1][k] for k in ("level", "delta")):
        return None
    if any(entry["level"] < 0 or entry["level"] - entry["delta"] < 0 for entry in amounts):
        return None
    subj = text(row["subject"]).removeprefix("碳酸锂")
    metric = text(row.get("metric"))
    target = next((part for part in members if part["label"] == subj), None)
    if not target or metric not in {"库存变化", "环比变化", "库存变动", subj + "变化"}:
        return None
    quote = text(row.get("quote")).rstrip("。")
    if quote not in target[0] or target["change"] not in quote or source.count(quote) != 1:
        return None
    statement = text(row.get("statement")).rstrip("。")
    sign = -1 if target["delta"].startswith("-") else 1
    if not _matches_scalar(row, target["delta"], "吨", sign=sign):
        return None
    labels = {subj, "碳酸锂" + subj, _PERIOD + subj, _PERIOD + "碳酸锂" + subj}
    reported = generic._CHANGE.search(statement)
    if (not reported or reported.end() != len(statement) or statement[:reported.start()] not in labels
            or generic._sign(reported["amount"], reported["direction"]) != sign
            or not _matches_scalar(row, reported["amount"], "吨", sign=sign)):
        return None
    return group, target, amounts


def proof(row, page, physical, digest, prepared_ref=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    evidence = row["evidence"]
    if not _window(row, evidence, page) or bind_quote_to_page(row["quote"], page, allow_elision=False) != evidence:
        return None
    matched = evidence["matched_text"]
    source = text(matched)
    selection = _select(row, source)
    if not selection:
        return None
    group, target, amounts = selection
    offsets = [i for i, char in enumerate(matched) for _ in text(char)]
    literal = matched[offsets[group.start()]:offsets[group.end() - 1] + 1]
    if bind_quote_to_page(literal, page, allow_elision=False) != evidence:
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
            "old_comparison_kind": row["comparison_kind"], "printed_literal": literal, "printed_change": target["change"],
            "printed_members": [{key: format(value, "f") for key, value in row.items()} for row in amounts],
            "evidence": evidence, "native_lines": native, "watermark_proof": mask}
