"""Recover the immutable first extraction and scoped patch that produced a current row."""

import json

from .historical_quote_claim_identity import _norm, _stage_outputs
from .luna_digest_initial import _hash
from .luna_digest_v2_router import stable_item_id
from .paths import read_json, relative, sha256


class ScopedPatchProvenance:
    def __init__(self, route_path, digest, parent, item_ids):
        self.digest = digest
        self.links = {}
        self.first = {}
        self.receipt = {}
        self.items = []
        self.path = route_path.parent / "stages" / "view-patch-0"
        self.outcomes = [result for result in parent.get("view_patch_outcomes", ())
                         if result.get("patched_item_id") in item_ids and result.get("status") == "code_validated"]
        if not self.outcomes:
            return
        request_path, receipt_path = self.path / "request.json", self.path / "receipt.json"
        request, receipt = read_json(request_path), read_json(receipt_path)
        prompt, request_hash = request.pop("prompt"), request.pop("request_sha256")
        if (request.get("simulation") or request.get("images") or _hash(prompt) != request.get("prompt_sha256")
                or _hash(request) != request_hash or receipt.get("request_sha256") != request_hash
                or receipt.get("status") != "returned"):
            return
        _, marker, tail = prompt.rpartition("Input JSON follows:")
        if not marker:
            return
        self.items = json.loads(tail)["items"]
        self.links = receipt["response"]["patches"]
        self.first = _stage_outputs(route_path, digest, {link["item_id"] for link in self.outcomes})
        self.receipt = {"stage": relative(self.path), "request_sha256": request_hash,
                        "request_file_sha256": sha256(request_path), "receipt_file_sha256": sha256(receipt_path)}

    def prove(self, row):
        matches = [outcome for outcome in self.outcomes if outcome["patched_item_id"] == row["item_id"]]
        if len(matches) != 1 or not self.receipt:
            return None
        first_id = matches[0]["item_id"]
        earlier = self.first.get(first_id, [])
        submitted = [claim for claim in self.items if claim["item_id"] == first_id]
        returned = [claim["patched_view"] for claim in self.links if claim["item_id"] == first_id]
        if len(earlier) != 1 or len(submitted) != 1 or len(returned) != 1:
            return None
        number, raw, kind, earlier_source = earlier[0]
        patched, request_item = returned[0], submitted[0]
        quote = _norm(row["quote"])
        if (kind != "views" or number != row["page_number"] or request_item["page_number"] != number
                or earlier_source["raw_page_numbers"].count(number) != 1
                or _norm(request_item["view"]["quote"]) != _norm(raw["quote"])
                or stable_item_id("v2-view", self.digest, number, patched) != row["item_id"]
                or not quote or _norm(patched["quote"]) != quote
                or quote not in _norm(request_item.get("matched_text"))
                or not any(quote in _norm(block["text"]) for block in request_item["blocks"])):
            return None
        return {
            "first_extraction": {key: value for key, value in earlier_source.items() if key != "source_pages"}
            | {"item_id": first_id, "raw_row": raw}, "scoped_patch": self.receipt
            | {"request_item": request_item, "response_item": patched},
        }
