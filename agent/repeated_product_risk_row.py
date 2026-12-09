"""Locate identical printed risk warnings in separately labelled product rows."""

from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .numbered_risk_product_scope import _inside, _paper_lines, candidate

VERSION = "repeated-product-risk-row-v1"
_RISK = "【风险提示】"
_STRATEGY = "【交易策略】"


def _printed_row(block, lines, quote):
    box = block["bbox"]
    body = [line for line in lines if _inside(line["bbox"], box)]
    if len(body) < 3 or "".join(line["text"] for line in body) != _text(block["text"]):
        return None
    coords = [line["bbox"] for line in body]
    bounds = (min(b[0] for b in coords), min(b[1] for b in coords),
              max(b[2] for b in coords), max(b[3] for b in coords))
    if any(abs(a - b) > .00001 for a, b in zip(bounds, box, strict=True)):
        return None
    strategy, risk = body[-2:]
    if (not strategy["text"].startswith(_STRATEGY) or not risk["text"].startswith(_RISK)
            or quote not in (risk["text"], risk["text"].removeprefix(_RISK))):
        return None
    # The product occupies a separate cell to the left of the text block.
    labels = [line for line in lines if line["text"] in PRODUCT_CATALOG
              and 0 < box[0] - line["bbox"][2] < .12
              and box[1] <= line["bbox"][1] < line["bbox"][3] <= box[3]]
    if len(labels) != 1 or labels[0]["text"] not in "".join(line["text"] for line in body[:-2]):
        return None
    return {"block_id": block["id"], "block_bbox": box, "product_label": labels[0],
            "strategy_line": strategy, "risk_line": risk}


def prove(row, page, physical):
    """Use both printed rows and the archived binding, without inferring a stance."""
    if (not candidate(row) or physical.rotation or physical.number + 1 != row["page_number"]
            or page["page_number"] != row["page_number"]):
        return None
    quote = _text(row["quote"])
    if len(quote.removeprefix(_RISK)) < 4:
        return None
    blocks = [block for block in page.get("blocks", ()) if quote in _text(block["text"])]
    if (len(blocks) != 2 or blocks[0]["id"] == blocks[1]["id"]
            or any(not block.get("bbox") or _text(block["text"]).count(quote) != 1 for block in blocks)):
        return None
    lines = _paper_lines(physical)
    if (_text(physical.get_text("text")).count(quote) != 2
            or sum(line["text"].count(quote) for line in lines) != 2):
        return None
    blocks.sort(key=lambda block: block["bbox"][1])
    first, second = blocks
    if (first["bbox"][3] >= second["bbox"][1] or abs(first["bbox"][0] - second["bbox"][0]) > .01):
        return None
    rows = [_printed_row(block, lines, quote) for block in blocks]
    if (not all(rows) or rows[0]["risk_line"]["text"] != rows[1]["risk_line"]["text"]
            or rows[0]["product_label"]["text"] == rows[1]["product_label"]["text"]
            or abs(rows[0]["product_label"]["bbox"][0] - rows[1]["product_label"]["bbox"][0]) > .01):
        return None
    original = row["evidence"]
    owners = [i for i, info in enumerate(rows) if info["product_label"]["text"] == row["target_product"]]
    if len(owners) != 1:
        return None
    correct = blocks[owners[0]]
    old = blocks[1 - owners[0]]
    if (original.get("block_ids") != [old["id"]] or original.get("bboxes") != [old["bbox"]]
            or original.get("matched_text") != old["text"]):
        return None
    location = {"source_kind": "native_block", "page_number": row["page_number"], "block_ids": [correct["id"]],
                "bboxes": [correct["bbox"]], "matched_text": correct["text"]}
    return {"rule_version": VERSION, "page_number": row["page_number"], "target_product": row["target_product"],
            "source_rows": rows, "original_binding": original, "location": location, "admission": False}


def original_receipt(matches, row, proof):
    """Both printed alternatives must have been available to the original extractor."""
    from .historical_quote_claim_identity import _norm, _same_rows, _source_hits

    if len(matches) != 1:
        return None
    number, raw, kind, stage = matches[0]
    if (number != row["page_number"] or kind != "views" or not _same_rows(raw, row, kind)
            or stage["raw_page_numbers"].count(number) != 1
            or _source_hits(stage, _norm(row["quote"])) != {number: 2}):
        return None
    texts = [_norm(block.get("text", "")) for block in stage["source_pages"][number].get("blocks", ())]
    for binding in (proof["original_binding"], proof["location"]):
        if texts.count(_norm(binding["matched_text"])) != 1:
            return None
    return {key: stage[key] for key in ("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256")}


REVIEW_REASON = "repeated_product_risk_row_review_pending"
REPAIR_REASON = "repeated_product_risk_row_other_fields_unproved"
REVIEW_CODE = "bound_repeated_product_risk_row"


def correct(row, proof, *, queue_review=False):
    from . import numbered_risk_product_scope as numbered

    revised = numbered.correct(row, proof, queue_review=queue_review)
    repair = revised["code_repairs"][-1]
    unresolved = {field: diagnostic.replace("numbered_risk_", "repeated_product_risk_", 1)
                  for field, diagnostic in repair["unproved_fields"].items()}
    repair.update(code=REVIEW_CODE, rule_version=VERSION, unproved_fields=unresolved)
    revised["review_reason"] = REPAIR_REASON if unresolved else REVIEW_REASON
    revised["diagnostics"] = [*unresolved.values(), *revised["diagnostics"][len(unresolved):]]
    return {**revised, "evidence": proof["location"]}


def reconcile(rows, pages, pdf, digest, active, *, run_review=False):
    import pymupdf
    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    candidates = [row for row in rows if candidate(row)
                  and row["page_number"] in active and row["page_number"] in pages]
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Repeated-risk source hash differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(document):
                raise ValueError("Repeated-risk page lies outside original PDF")
            if proof := prove(row, pages[number], document[number - 1]):
                changes[row["item_id"]] = correct(row, proof, queue_review=run_review)
    return [changes.get(row["item_id"], row) for row in rows]
