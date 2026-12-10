"""Rebuild conditional supply review inputs from the signed notice and its original row."""
from hashlib import sha256 as hash_bytes

import pymupdf

from . import conditional_supply_scope as rule
from .historical_view_fields import _text
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY

VERSION = "independent-review-v10.14"
SOURCE_KEY = "conditional_supply_source"
NOTE = ("含 conditional_supply_source 的观点须核对封面刊期及署名，逐字检查市场逻辑栏的条件、"
        "期限与供给判断，并区分同排评级及随后交易策略的归属。原件明示的产能兑现不等于涨跌幅。\n")


def applies(row):
    return row.get("review_reason") == rule.REASON


def _receipt(row):
    repairs = row.get("code_repairs") or []
    step = repairs[-1] if repairs else {}
    if (not applies(row) or step.get("rule_version") not in {rule.VERSION, rule.WEEKEND_VERSION}
            or step.get("rule_version") != (step.get("source_proof") or {}).get("rule_version")):
        raise ValueError("Conditional supply requires its original repair receipt")
    return step


def verify_original(row, source_page, physical, digest):
    step = _receipt(row)
    original = {**row, **step["previous_review"], **step["previous_fields"], "code_repairs": row["code_repairs"][:-1]}
    proof = rule.prove(original, source_page, physical, digest,
                       weekend_observation=step["rule_version"] == rule.WEEKEND_VERSION)
    if proof != step["source_proof"] or not proof:
        raise ValueError("Conditional supply differs from the signed original section")
    corrected = rule.correct(original, proof)
    if any(row.get(key) != value for key, value in corrected.items()):
        raise ValueError("Conditional supply fields do not reproduce the section")
    return proof


def support_pages(proof):
    return {proof["issue"]["page_number"], proof["page_number"]}


def check_review_scope(row, pages, digest):
    proof = _receipt(row)["source_proof"]
    number = row.get("page_number")
    if (proof.get("pdf_sha256") != digest or proof.get("page_number") != number
            or proof.get("product") != row.get("target_product") or proof.get("admission") is not False
            or row.get("diagnostics") != [PHYSICAL_ONLY]
            or row.get("price_direction") is not None or row.get("price_implication") != "unknown"
            or row.get("statement") != proof["section"]["quote"] or proof["section"]["quote"] != _text(row.get("quote"))
            or row.get("condition_text") != proof["physical_forecast"]["condition"] or row.get("attribution_name") != proof["name"]):
        raise ValueError("Conditional supply pending extraction differs from its source proof")
    anchors = [proof["issue"], proof["source_credit"], proof["masthead"], *proof["signature"], *proof["table_headings"],
               proof["row"]["product"], proof["row"]["rating"], proof["section"]["logic_heading"],
               proof["section"]["quote_lines"], proof["section"]["strategy_heading"], proof["section"]["strategy_start"]]
    for anchor in anchors:
        page = pages.get(anchor["page_number"], {})
        if not page.get("image_sha256") or anchor["text"] not in _text(page.get("text")):
            raise ValueError("Conditional supply review lacks a printed source anchor or its original page image")
    if proof["rule_version"] == rule.WEEKEND_VERSION:
        session = proof["session"]
        text = _text(pages[number].get("text"))
        if any(anchor not in text for anchor in [session["first_observation"], *session["dated_metric_anchors"]]):
            raise ValueError("Weekend spot comparison or dated session metric missing from review page")
    return proof


def ordinary_review_inputs(rows, source_pages, pdf, digest, cache):
    sources, pages, images, blockers = {}, {}, {}, {}
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Conditional supply review PDF checksum differs")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in rows:
            iid, n = row["item_id"], row["page_number"]
            try:
                proof = verify_original(row, source_pages[n], doc[n - 1], digest)
                for number in sorted(support_pages(proof) - pages.keys()):
                    physical = doc[number - 1]
                    image = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                    checksum = hash_bytes(image).hexdigest()
                    target = cache / f"{number}-{checksum}.png"
                    if not target.exists():
                        write_bytes_atomic(target, image)
                    if sha256(target) != checksum:
                        raise ValueError("Conditional supply original review image differs")
                    pages[number] = {"page_number": number, "text": physical.get_text(), "image_sha256": checksum}
                    images[number] = str(target)
                sources[iid] = check_review_scope(row, pages, digest)
            except (ValueError, OSError, IndexError, KeyError, TypeError) as error:
                blockers[iid] = str(error)
    return sources, pages, images, blockers
