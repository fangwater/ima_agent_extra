"""Route native close comparison evidence through ordinary independent review."""

from hashlib import sha256 as hash_bytes

import pymupdf

from . import printed_numbered_contract_close, printed_prior_settlement_close
from .historical_native_fact_revision import project_fact
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK

RULES = (printed_numbered_contract_close, printed_prior_settlement_close)


def active_rule(row):
    return next((rule for rule in RULES if row.get(rule.PROOF_KEY)), None)


def _initial_row(rule, row):
    if row["review_status"] == "ready_for_review" and not row["diagnostics"]:
        return {**row, "review_status": "needs_code_repair", "diagnostics": [rule.DIAGNOSTIC]}
    return row


def _project(rule, row, page, physical, digest, products):
    result = project_fact(rule, _initial_row(rule, row), page, physical, digest, products)
    if not result:
        return None
    revised, receipt = result
    receipt["original_review"] = {key: value for key, value in row.items() if key.startswith("review_")}
    receipt["ordinary_original_diagnostics"] = row["diagnostics"]
    return {**revised, rule.PROOF_KEY: {**receipt, "pdf_sha256": digest}}


def reconcile_initial(rows, pages, pdf, digest, products):
    candidates = [(rule, row) for row in rows if row["page_number"] in pages
                  for rule in RULES if rule.plausible(_initial_row(rule, row))]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Close comparison PDF checksum differs")
    revised = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for rule, row in candidates:
            number = row["page_number"]
            if 1 <= number <= len(document):
                changed = _project(rule, row, pages[number], document[number - 1], digest, products)
                if changed:
                    revised[row["item_id"]] = changed
    return [revised.get(row["item_id"], row) for row in rows]


def verify_review_source(rule, row, page, physical, digest, products):
    receipt = row[rule.PROOF_KEY]
    if receipt["pdf_sha256"] != digest:
        return None
    original = {**{key: value for key, value in row.items() if not key.startswith("review_")},
                **receipt["previous_fields"], **receipt["original_review"],
                "diagnostics": receipt["ordinary_original_diagnostics"]}
    return receipt if _project(rule, original, page, physical, digest, products) == row else None


def review_inputs(rows, pages, pdf, digest, products, directory):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Close comparison review PDF checksum differs")
    directory.mkdir(parents=True, exist_ok=True)
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in rows:
            rule, number = active_rule(row), row["page_number"]
            item = row["item_id"]
            if not rule or number not in pages or not 1 <= number <= len(document):
                blockers[item] = "Close comparison review page is outside the eligible source"
                continue
            physical = document[number - 1]
            receipt = verify_review_source(rule, row, pages[number], physical, digest, products)
            if not receipt:
                blockers[item] = "Close comparison review evidence no longer reproduces"
                continue
            if number not in images:
                raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                checksum = hash_bytes(raw).hexdigest()
                target = directory / f"{number}-{checksum}.png"
                if not target.exists():
                    write_bytes_atomic(target, raw, temp_dir=directory)
                if sha256(target) != checksum:
                    raise ValueError("Close comparison review image checksum differs")
                contexts[number] = {"page_number": number, "text": physical.get_text("text"), "image_sha256": checksum}
                images[number] = str(target)
            sources[item] = receipt
    return sources, contexts, images, blockers
