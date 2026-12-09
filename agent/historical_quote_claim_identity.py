"""Prove a duplicate emitted under two pages of one original extraction request."""

from collections import defaultdict
import json

import pymupdf

from .historical_character_quote_binding import OriginalCharacterIndex, _indexed
from .historical_quote_index import OriginalQuoteIndex
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_initial import _hash
from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction
from .luna_digest_v2_router import compact_text, stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .view_projection_policy import REQUEST_COPIES as FRESH_VERSION, REQUEST_COPIES_KEY as FRESH_VERSION_KEY

VERSION = "historical-quote-request-page-duplicate-v1"
_FIELDS = {
    key: tuple(group["items"]["required"])
    for key, group in page_extraction_schema()["properties"].items() if key in {"facts", "views"}
}


def _norm(text):
    return _indexed(text or "")[0].rstrip("。!?,;")


def _stage_outputs(route_path, digest, wanted, *, required_version=None):
    """Index exact raw extractions under immutable request/receipt hashes."""
    found = defaultdict(list)
    for stage in sorted(route_path.parent.glob("stages/*")):
        request_path, receipt_path = stage / "request.json", stage / "receipt.json"
        if not request_path.is_file() or not receipt_path.is_file():
            continue
        if not stage.name.startswith(("text-chunk-", "text-views-chunk-", "dual-chunk-")):
            continue
        receipt = read_json(receipt_path)
        if receipt.get("status") != "returned":
            continue
        raw_pages = receipt.get("response", {}).get("pages")
        if not isinstance(raw_pages, list):
            continue
        located = []
        for raw_page in raw_pages:
            number = raw_page.get("page_number")
            for kind in _FIELDS:
                for row in raw_page.get(kind, []):
                    iid = stable_item_id(f"v2-{kind[:-1]}", digest, number, row)
                    if iid in wanted:
                        located.append((iid, number, row, kind))
        if not located:
            continue
        request = read_json(request_path)
        prompt = request.pop("prompt")
        request_hash = request.pop("request_sha256")
        if (required_version and required_version not in str(request.get("version") or "").split("+")[1:]):
            continue
        if (_hash(prompt) != request.get("prompt_sha256") or _hash(request) != request_hash
                or receipt.get("request_sha256") != request_hash or request.get("simulation")):
            continue
        _, marker, json_text = prompt.rpartition("Input JSON follows:")
        if not marker or request.get("images"):
            continue
        try:
            source = json.loads(json_text)
            source_pages = source["pages"]
            indexed = {page["page_number"]: page for page in source_pages}
            if len(indexed) != len(source_pages):
                continue
        except (ValueError, KeyError, TypeError):
            continue
        anchor = {
            "stage": relative(stage), "request_sha256": request_hash,
            "request_file_sha256": sha256(request_path), "receipt_file_sha256": sha256(receipt_path),
            "source_pages": indexed, "raw_page_numbers": [p.get("page_number") for p in raw_pages],
        }
        for iid, number, row, kind in located:
            found[iid].append((number, row, kind, anchor))
    return found


def _source_text(page):
    return [item.get("text", "") for field in ("blocks", "ocr_lines") for item in page.get(field, [])]


def _source_hits(stage, quote):
    hits = defaultdict(int)
    for no, page in stage["source_pages"].items():
        text = _source_text(page)
        if len(text) > 1:
            # Count only a supplied block or a truly adjacent source window, not a
            # loose page search that could skip unprinted clauses or table cells.
            text = ["\n".join(text)]
        hits[no] = sum(_norm(part).count(quote) for part in text)
    return {n: count for n, count in hits.items() if count}


def _same_rows(a, b, kind):
    return all(a.get(k) == b.get(k) for k in _FIELDS[kind])


def _contains(candidate, enclosing):
    return all(any(
        box[0] - .001 <= x0 < x1 <= box[2] + .001 and box[1] - .001 <= y0 < y1 <= box[3] + .001
        for box in enclosing
    ) for x0, y0, x1, y1 in candidate)


def _dominant_bitmap(page):
    width, height = page.rect.width, page.rect.height
    return any(pymupdf.Rect(image["bbox"]).get_area() >= .18 * width * height for image in page.get_image_info())


def _original_short_location(document, row, active):
    """Reuse strict literal characters for short quotes older evidence supports."""
    finding = OriginalQuoteIndex(document).locate(row["quote"], active)
    proof = finding.get("evidence")
    if not proof or not proof["active_edition_page"]:
        return None
    page = document[proof["page_number"] - 1]
    if page.rotation:
        return None
    width, height = page.rect.width, page.rect.height
    boxes = [[x0 / width, y0 / height, x1 / width, y1 / height] for x0,y0,x1,y1 in proof["bboxes"]]
    return {**proof, "bboxes": boxes, "coordinate_system": "display_normalized_top_left"}


def _prove_pair(row, other, kind, stage_outputs, document, index, active, pages, digest, options=None):
    source_number, target_number = row["page_number"], other["page_number"]
    attempted, canonical = stage_outputs.get(row["item_id"], ()), stage_outputs.get(other["item_id"], ())
    if len(attempted) != 1 or len(canonical) != 1:
        return "unique_raw_extraction_unproved", None
    (attempt, raw, raw_kind, stage), (actual, target, target_kind, target_stage) = attempted[0], canonical[0]
    if (stage != target_stage or raw_kind != kind or target_kind != kind or attempt != source_number
            or actual != target_number or stage["raw_page_numbers"].count(attempt) != 1
            or stage["raw_page_numbers"].count(actual) != 1):
        return "same_original_request_or_declared_pages_unproved", None
    if not (_same_rows(raw, target, kind) and _same_rows(row, raw, kind) and _same_rows(other, target, kind)):
        return "original_extraction_fields_differ", None
    if (source_number == target_number or source_number not in active or target_number not in active
            or source_number not in stage["source_pages"] or target_number not in stage["source_pages"]):
        return "active_edition_or_request_pages_unproved", None
    quote = _norm(raw["quote"])
    if len(quote) < 8:
        return "request_quote_too_short_for_anchor", None
    source_hits = _source_hits(stage, quote)
    if not source_hits:
        return "quote_absent_from_supplied_source", None
    if len(source_hits) > 1:
        return "quote_repeated_across_supplied_pages", None
    if source_hits.get(target_number, 0) != 1:
        return "canonical_request_anchor_not_unique", None
    origin = document[source_number - 1]
    physical_origin = compact_text(origin.get_text("text"))
    original_text = _norm(origin.get_text("text"))
    input_origin = _norm("".join(_source_text(stage["source_pages"][source_number])))
    if len(physical_origin) < 80 or len(input_origin) < 80 or _dominant_bitmap(origin):
        return "wrong_page_coverage_incomplete", None
    blocks = stage["source_pages"][source_number].get("blocks", [])
    anchors = sorted({_norm(block.get("text")) for block in blocks}, key=lambda text: (-len(text), text))
    matched_anchors = [text for text in anchors if len(text) >= 24 and text in original_text]
    if sum(len(text) for text in matched_anchors) < 48:
        return "wrong_page_input_not_bound_to_original", None
    if len(quote) < 12:
        proof = _original_short_location(document, raw, active)
    else:
        location = index.locate(raw["quote"], active)
        proof = location.get("evidence") if location["outcome"] == "original_character_location" else None
    if not proof or proof["page_number"] != target_number:
        return "unique_physical_target_anchor_unproved", None
    evidence = other.get("evidence") or {}
    if (evidence.get("page_number") != target_number or not evidence.get("source_kind", "").startswith("native_")
            or not evidence.get("block_ids") or not evidence.get("bboxes")
            or _norm(evidence.get("matched_text")).count(quote) != 1
            or not _contains(proof["bboxes"], evidence["bboxes"])):
        return "canonical_source_geometry_unproved", None
    if target_number not in pages:
        return "active_projection_page_unavailable", None
    projected, = project_page_extraction({kind: [target]}, pages[target_number], digest, **(options or {}))[kind]
    normal = projected.get("evidence") or {}
    binding_fields = ("source_kind", "page_number", "block_ids", "bboxes", "matched_text")
    if (projected.get("diagnostics") or not _same_rows(projected, other, kind)
            or any(normal.get(field) != evidence.get(field) for field in binding_fields)):
        return "normal_canonical_projection_differs", None
    return "strict_request_page_duplicate", {
        "rule_version": VERSION, "canonical_item_id": other["item_id"], "canonical_page": target_number,
        "original_declared_page": source_number, "matching_raw_fields": raw,
        "canonical_evidence": evidence, "physical_original_occurrence": proof,
        "canonical_normal_projection_sha256": _fingerprint(projected),
        "stage": {key:value for key,value in stage.items() if key not in {"source_pages", "raw_page_numbers"}},
        "input_page_sha256": {str(number): _fingerprint(stage["source_pages"][number])
                              for number in (source_number, target_number)},
        "physical_origin_text_sha256": _hash(physical_origin),
        "physical_origin_source_anchor_hashes": [_hash(text) for text in matched_anchors], "admission": False,
    }


def audit_pairs(bundle_path, sources):
    """Independently replay all nominated exact-all-field counterparts."""
    path = local_path(bundle_path)
    parent = read_json(path)
    run = compute_run_id(parent)
    digest = parent["pdf_sha256"]
    if any(item["item"]["run_id"] != run or item["item"]["pdf_sha256"] != digest for item in sources):
        raise ValueError("Archived source identity differs from the current snapshot")
    archived = _archived_route(path, parent)
    if archived is None:
        raise ValueError("No original request route")
    route_path, route, route_digest = archived
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != digest or route.get("pdf_sha256") != digest:
        raise ValueError("Original PDF or route identity differs")
    effective, edition = adapt_route(route, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    active = set(edition["active_pages"])
    by_kind = {kind: {r["item_id"]: r for r in parent[kind]} for kind in _FIELDS}
    wanted = {item["item"]["item_id"] for item in sources}
    wanted.update(c["item_id"] for item in sources for c in item["candidates"])
    raw = _stage_outputs(route_path, digest, wanted)
    outcomes = []
    with pymupdf.open(pdf) as document:
        if document.page_count != parent["page_count"]:
            raise ValueError("Original PDF page count differs")
        index = OriginalCharacterIndex(document)
        for item in sources:
            target = item["item"]
            kind, iid = target["kind"], target["item_id"]
            row = by_kind[kind][iid]
            if any(target.get(key) != row.get(key) for key in ("quote", "statement", "page_number")):
                raise ValueError("Screened pending extraction differs from the archive")
            trials = []
            for c in item["candidates"]:
                other = by_kind[kind][c["item_id"]]
                if (row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != ["quote_not_found_on_page"]
                        or row.get("evidence") or other["review_status"] not in {"verified", "code_validated"}
                        or other.get("diagnostics")):
                    label, proof = "status_no_longer_eligible", None
                else:
                    label, proof = _prove_pair(row, other, kind, raw, document, index, active, pages, digest)
                trials.append({"canonical": other["item_id"], "outcome": label, "proof": proof})
            matched = [t["proof"] for t in trials if t["proof"]]
            outcomes.append({"item": target, "matches": trials,
                             "proposal": matched[0] if len(matched) == 1 else None})
    deps = {"bundle": relative(path), "bundle_sha256": sha256(path), "pdf": relative(pdf), "pdf_sha256": digest,
            "route": relative(route_path), "route_sha256": route_digest, "edition": edition}
    return deps, outcomes


REVISION_VERSION = "revision-projection-v1-quote-request-duplicate"
_PROJECTIONS = ("revision_projection", "history_claim_projection", "page_field_projection", "report_edition_projection",
                "view_recovery_projection", "non_price_projection")


def project_duplicate_revision(path, parent_run, links, products):
    from copy import deepcopy

    path = local_path(path)
    original = read_json(path)
    if compute_run_id(original) != parent_run or not links:
        raise ValueError("Duplicate revision requires the pinned original run")
    seen = set()
    items = []
    for ref in links:
        if set(ref) != {"item_id", "canonical_item_id", "kind"} or ref["kind"] not in _FIELDS:
            raise ValueError("Each duplicate reference must identify the two original claims")
        kind, iid = ref["kind"], ref["item_id"]
        pending = next((r for r in original[kind] if r["item_id"] == iid), None)
        if not pending or iid in seen:
            raise ValueError("Duplicate removal is missing or repeated")
        seen.add(iid)
        anchors = [
            {"item_id": other["item_id"]}
            for other in original[kind]
            if other["item_id"] != iid and other.get("review_status") in {"verified", "code_validated"}
            and all(pending.get(k) == other.get(k) for k in _FIELDS[kind] if k != "quote")
        ]
        items.append({
            "item": {"item_id": iid, "kind": kind, "run_id": parent_run, "pdf_sha256": original["pdf_sha256"],
                     **{key: pending[key] for key in ("quote", "page_number", "statement")}},
            "candidates": anchors,
        })
    source, trials = audit_pairs(path, items)
    proofs = {}
    for ref, outcome in zip(links, trials, strict=True):
        proof = outcome["proposal"]
        if not proof or proof["canonical_item_id"] != ref["canonical_item_id"]:
            raise ValueError(f"Same original source attribution no longer reproduces: {ref['item_id']}")
        proofs[ref["item_id"]] = proof

    result = deepcopy(original)
    for key in _PROJECTIONS:
        result.pop(key, None)
    removed = {kind: {r["item_id"] for r in links if r["kind"] == kind} for kind in _FIELDS}
    for kind in _FIELDS:
        result[kind] = [row for row in original[kind] if row["item_id"] not in removed[kind]]
        result["counts"][kind + "_total"] = len(result[kind])
        storage_key = "duplicate_facts" if kind == "facts" else "source_exclusions"
        if removed[kind]:
            result[storage_key] = [
                *result.get(storage_key, []),
                *[
                    {"item": row, "reason": "duplicate_wrong_request_page", "canonical_item_id": proofs[row["item_id"]]["canonical_item_id"],
                     "canonical_page": proofs[row["item_id"]]["canonical_page"], "rule_version": VERSION}
                    for row in original[kind] if row["item_id"] in removed[kind]
                ],
            ]
    result["repair_needed"] = [r for r in original["repair_needed"] if r["item_id"] not in seen]
    result["counts"]["repair_needed"] = len(result["repair_needed"])
    revision = {
        "rule_version": REVISION_VERSION, "duplicate_rule_version": VERSION, "parent_run": parent_run,
        "parent_bundle": source["bundle"], "parent_sha256": source["bundle_sha256"], "pdf_sha256": source["pdf_sha256"],
        "route_path": source["route"], "route_sha256": source["route_sha256"], "edition_scope": source["edition"],
        "products": sorted(set(products or ())), "item_ids": [], "fact_ids": [],
        "links": sorted(links, key=lambda r: (r["kind"], r["item_id"])), "duplicate_proofs": proofs, "admission": False,
    }
    result.update(revision_projection=revision,
                  version=f"{original['version']}+{REVISION_VERSION}.{_fingerprint(revision)[:16]}",
                  usage={**{k:0 for k,v in original.get("usage", {}).items() if type(v) is int},
                         "source_extraction_usage": original.get("usage", {})})
    return result


def replay_duplicate_revision(bundle):
    meta = bundle["revision_projection"]
    replayed = project_duplicate_revision(meta["parent_bundle"], meta["parent_run"], meta["links"], meta["products"])
    if replayed != bundle:
        raise ValueError("Request-page duplicate revision differs from source")
    return replayed



def reconcile_request_page_duplicates(facts, views, pages, pdf, digest, route_path, options):
    """Reuse sealed stages of the current marked extraction with no new calls."""
    rows = {"facts": facts, "views": views}
    candidates = {}
    for kind, all_items in rows.items():
        pending = [
            item for item in all_items
            if item.get("review_status") == "needs_code_repair" and item.get("diagnostics") == ["quote_not_found_on_page"]
            and not item.get("evidence") and item["page_number"] in pages
        ]
        if not pending:
            continue
        fields = tuple(key for key in _FIELDS[kind] if key != "quote")
        admitted = defaultdict(list)
        for item in all_items:
            if (item.get("review_status") in {"verified", "code_validated"} and not item.get("diagnostics")
                    and item["page_number"] in pages):
                admitted[_fingerprint({key: item.get(key) for key in fields})].append(item)
        for item in pending:
            targets = [target for target in admitted[_fingerprint({key: item.get(key) for key in fields})]
                       if target["page_number"] != item["page_number"]]
            if targets:
                candidates[item["item_id"]] = (kind, item, targets)
    if not candidates or not pdf:
        return facts, views, [], []

    from .prepare import PYMUPDF_LOCK

    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Request-page duplicate source PDF checksum differs")
    route_path = local_path(route_path)
    route = read_json(route_path)
    if route.get("pdf_sha256") != digest or route.get(FRESH_VERSION_KEY) != FRESH_VERSION:
        raise ValueError("Request-page duplicate route identity differs")
    wanted = set(candidates)
    wanted.update(item["item_id"] for _, _, targets in candidates.values() for item in targets)
    outputs = _stage_outputs(route_path, digest, wanted, required_version=FRESH_VERSION)
    if not outputs:
        return facts, views, [], []
    active = set(pages)
    removed = {"facts": [], "views": []}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        index = OriginalCharacterIndex(document)
        for iid, (kind, pending, targets) in candidates.items():
            matches = [
                proof for target in targets
                if (proof := _prove_pair(pending, target, kind, outputs, document, index,
                                          active, pages, digest, options)[1])
            ]
            if len(matches) != 1:
                continue
            proof = matches[0]
            removed[kind].append({
                "item": pending, "reason": "duplicate_wrong_request_page", "canonical_item_id": proof["canonical_item_id"],
                "canonical_page": proof["canonical_page"], "rule_version": FRESH_VERSION, "proof": proof,
            })

    def retained(kind):
        ids = {x["item"]["item_id"] for x in removed[kind]}
        return [item for item in rows[kind] if item["item_id"] not in ids]

    return retained("facts"), retained("views"), removed["facts"], removed["views"]
