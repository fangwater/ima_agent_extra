"""Trace an admitted price field through a real extraction and its later scoped patch."""

import json

from .historical_direction_origin import _source_stage
from .historical_quote_claim_identity import _FIELDS, _norm, _same_rows, _source_hits, _stage_outputs
from .history_claim_projection import _read_archive
from .limited_price_outlook import DIAGNOSTIC
from .luna_digest_initial import _hash
from .luna_digest_v2_router import stable_item_id
from .paths import local_path, relative


def _patch_stage(stage, version):
    request, request_file = _read_archive(local_path(stage / "request.json"))
    receipt, receipt_file = _read_archive(local_path(stage / "receipt.json"))
    prompt = request.pop("prompt")
    key = request.pop("request_sha256")
    if (request["stage"] != "scoped_view_patch" or request["version"] != version or request.get("images")
            or request.get("simulation") is not False or _hash(prompt) != request["prompt_sha256"]
            or _hash(request) != key or (receipt["request_sha256"], receipt["stage"], receipt["version"])
            != (key, request["stage"], version)):
        raise ValueError("Price patch request and receipt do not match")
    if receipt["status"] != "returned":
        return None
    _, marker, data = prompt.partition("\nInput JSON follows:\n")
    if not marker:
        raise ValueError("Price patch request lacks its source items")
    return (json.loads(data)["items"], receipt["response"]["patches"],
            {"stage": relative(stage), "request_sha256": key, "request_file_sha256": request_file,
             "receipt_file_sha256": receipt_file})


def trace(route_path, parent, row, printed):
    iid, number, digest = row["item_id"], row["page_number"], parent["pdf_sha256"]
    outcomes = [entry for entry in parent.get("view_patch_outcomes", ()) if entry.get("patched_item_id") == iid]
    if len(outcomes) != 1 or outcomes[0]["status"] != "code_validated":
        return None
    old_id = outcomes[0]["item_id"]
    matches = _stage_outputs(route_path, digest, {old_id}).get(old_id, [])
    if len(matches) != 1:
        return None
    page, raw, kind, anchor = matches[0]
    if (page != number or kind != "views" or stable_item_id("v2-view", digest, number, raw) != old_id
            or raw.get("quote") != row["quote"] or raw.get("target_product") != row["target_product"]
            or raw.get("price_direction") != printed or raw.get("price_implication") != {"up":"bullish", "down":"bearish"}[printed]
            or anchor["raw_page_numbers"].count(number) != 1 or _source_hits(anchor, _norm(row["quote"])).get(number) != 1):
        return None
    _, projected, extraction = _source_stage(local_path(anchor["stage"], must_exist=False))
    original = [v for p in projected.get("pages", [projected]) for v in p.get("views", ()) if v["item_id"] == old_id]
    if (len(original) != 1 or not _same_rows(raw, original[0], "views")
            or original[0]["diagnostics"] != [DIAGNOSTIC] or original[0]["page_number"] != number):
        return None
    records = []
    for stage in sorted((route_path.parent / "stages").glob("view-patch-*")):
        data = _patch_stage(stage, extraction["version"])
        if not data:
            continue
        items, patches, source = data
        inputs = [item for item in items if item["item_id"] == old_id]
        outputs = [item for item in patches if item["item_id"] == old_id]
        if not inputs and not outputs:
            continue
        if len(inputs) != 1 or len(outputs) != 1:
            return None
        before, after = inputs[0], outputs[0].get("patched_view")
        if (before.get("diagnostics") != [DIAGNOSTIC] or before.get("page_number") != number
                or not _same_rows(before["view"], raw, "views") or not after or not _same_rows(after, row, "views")
                or stable_item_id("v2-view", digest, number, after) != iid
                or _norm(before["matched_text"]).count(_norm(raw["quote"])) != 1
                or _norm("".join(b["text"] for b in before["blocks"])).count(_norm(raw["quote"])) != 1):
            return None
        records.append({"original_item_id": old_id, "patched_item_id": iid,
                        "original_extraction": extraction, "patch_receipt": source, "patch_outcome": outcomes[0],
                        "original_diagnostics": before["diagnostics"], "original_fields": raw,
                        "patch_field_changes": {k: {"from": raw.get(k), "to": after.get(k)}
                                                for k in _FIELDS["views"] if raw.get(k) != after.get(k)}})
    return records[0] if len(records) == 1 else None
