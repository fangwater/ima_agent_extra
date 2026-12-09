"""Attach the original raster source to review of printed lot comparisons."""

from . import printed_daily_lot_comparison as rule
from .scanned_basis_prepared import load_scanned_basis_prepared_ref

VERSION = "independent-review-v10.15"
SOURCE_KEY = "daily_lot_comparison_source"
NOTE = (
    "核对原页图中的合约或看涨/看跌期权所属品种，"
    "区分成交量与持仓量，并核对较前日的手数和增减方向。"
    "原文昨日仅作相对观察期，不填写日历日期。\n"
)


def applies(row):
    return row.get("review_reason") == rule.REVIEW_REASON or rule.PROOF_KEY in row


def _source(row):
    prior = {**row, "review_status": "needs_code_repair", "diagnostics": [rule.DIAGNOSTIC]}
    receipt = row.get(rule.PROOF_KEY) or {}
    proof = receipt.get("source_proof") or {}
    expected = rule.bind_claim(prior, (row.get("evidence") or {}).get("matched_text"))
    if (
        row.get("item_type") != "fact" or row.get("review_status") != "review_required"
        or row.get("diagnostics") != [] or not expected
        or any(proof.get(k) != v for k, v in expected.items())
        or not proof.get("prepared_ref") or not proof.get("physical_source")
    ):
        raise ValueError("Daily lot comparison requires its original lot and owner proof")
    return prior, proof, expected


def review_source(row, page):
    prior, proof, expected = _source(row)
    if not page.get("image_sha256") or page.get("page_number") != prior["page_number"]:
        raise ValueError("Daily lot comparison requires the original page image")
    return {**expected, "bbox": proof["physical_source"]["bbox"]}


def verify_original(row, document, page, route_page):
    prior, proof, _ = _source(row)
    review_source(row, page)
    snapshot = load_scanned_basis_prepared_ref(proof["prepared_ref"])
    reproduced = rule.verify_claim(prior, document[prior["page_number"] - 1], route_page, [snapshot])
    original = {k: v for k, v in proof.items() if k not in {"fields", "prepared_ref"}}
    if reproduced != original:
        raise ValueError("Daily lot comparison differs from the archived original render")
