"""Project and replay pending-only comparison fields from original PDF evidence."""

from copy import deepcopy
import json

import pymupdf

from . import paired_comparison_columns as panels, paired_comparison_sign as panel_sign
from . import historical_comparison_scope_fields as narrative
from . import historical_comparison_table_continuation as continuation
from .fact_claim_recovery import _text
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-comparison-scope"
REVIEW_VERSION = "revision-projection-v2-comparison-scope"
PANELS_VERSION = "revision-projection-v3-comparison-scope"
SIGN_VERSION = "revision-projection-v4-comparison-scope"
PRICE_PANEL_VERSION = "revision-projection-v5-comparison-scope"
PENDING_CONTINUATION_DIAGNOSTIC = "comparison_table_continuation_field_review_required"
_ALLOWED_FIELDS = {"comparison_kind", "comparison_basis_text", "asof", "period_text", "statement"}
_PRIOR = {"revision_projection", "history_claim_projection", "page_field_projection",
          "report_edition_projection", "view_recovery_projection", "non_price_projection"}


def plausible(row, *, include_reviewed=False):
    status = row.get("review_status")
    if status == "needs_code_repair":
        return narrative.plausible(row) or continuation.plausible(row, include_reviewed=include_reviewed)
    return (include_reviewed and status in {"verified", "needs_revision"}
            and continuation.plausible(row, include_reviewed=True))


def _verify_native_span(page, proof):
    boxes = proof["evidence"]["bboxes"]
    clip = pymupdf.Rect()
    for x0, y0, x1, y1 in boxes:
        clip |= pymupdf.Rect(x0 * page.rect.width, y0 * page.rect.height, x1 * page.rect.width, y1 * page.rect.height)
    clip += (-.2, -.2, .2, .2)
    crop = page.get_textbox(clip)
    return crop if _text(crop).count(_text(proof["source_span"])) == 1 else None


def project_pending_comparison(row, pages, active_pages, document, *, grid_cache=None, include_reviewed=False):
    """Apply the same field proof to an ordinary projected fact or an archived one.

    The host passes the verified active page scope and the already-open PDF. The
    returned fact retains its original evidence. A table field proof from a
    fresh projection carries an explicit repair diagnostic before admission.
    """
    table = continuation.plausible(row, include_reviewed=include_reviewed)
    if not plausible(row, include_reviewed=include_reviewed) and not (row.get("review_status") == "ready_for_review" and table):
        return None
    number = row["page_number"]
    if number not in active_pages or number not in pages or not 1 <= number <= len(document):
        return None
    pdf_page = document[number - 1]
    if pdf_page.rotation:
        return None
    if table:
        if number - 1 not in active_pages or document[number - 2].rotation:
            return None
        if grid_cache is None:
            grid_cache = {}
        if number not in grid_cache:
            grid_cache[number] = continuation.document_grids(document[number - 2], pdf_page)
        proof = continuation.decision(row, *grid_cache[number], include_reviewed=include_reviewed)
    else:
        proof = narrative.decision(row, row.get("evidence"), pages[number])
        if proof:
            crop = _verify_native_span(pdf_page, proof)
            proof = {**proof, "native_crop": crop} if crop else None
    if not proof or not proof["fields"] or set(proof["fields"]) - _ALLOWED_FIELDS:
        return None
    projected = {**row, **proof["fields"]}
    if projected == row:
        return None
    if row["review_status"] in {"ready_for_review", "verified", "needs_revision"}:
        projected["diagnostics"] = [*row.get("diagnostics", ()), PENDING_CONTINUATION_DIAGNOSTIC]
        if row["review_status"] != "needs_revision":
            projected["review_status"] = "needs_code_repair"
        if row["review_status"] == "verified":
            projected["review_reason"] = "已按续表表头纠正日期，待独立复核。"
    return projected, proof


def reconcile_comparison_scope(facts, pages, pdf, digest):
    """Apply continued-table and native comparison proofs after first projection."""
    candidates = []
    for row in facts:
        number = row.get("page_number")
        if number not in pages:
            continue
        if continuation.plausible(row) and row.get("review_status") in {"needs_code_repair", "ready_for_review"}:
            if number - 1 in pages:
                candidates.append(row)
        elif plausible(row) and (row.get("evidence") or {}).get("source_kind", "").startswith("native_"):
            candidates.append(row)
    if not candidates:
        return facts
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Initial comparison scope original PDF checksum differs")
    replacements = {}
    grid_cache = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in candidates:
            result = project_pending_comparison(row, pages, pages, document, grid_cache=grid_cache)
            if result:
                corrected, proof = result
                corrected["comparison_scope_proof"] = {
                    "pdf_sha256": digest, "source_proof": proof, "admission": False,
                    "previous_fields": {key: row.get(key) for key in proof["fields"]},
                    "previous_review_status": row["review_status"],
                }
                replacements[row["item_id"]] = corrected
    return [replacements.get(row["item_id"], row) for row in facts]


def _review_pins(route_path, selected):
    pins = {}
    for path in sorted((route_path.parent / "stages").glob("review-*/receipt.json")):
        receipt = read_json(path)
        if receipt.get("status") != "returned":
            continue
        for prior in (receipt.get("response") or {}).get("decisions", ()):
            key = prior["item_id"]
            if key not in selected:
                continue
            if key in pins:
                raise ValueError("Comparison scope original review has more than one decision")
            pins[key] = {"artifact": relative(path), "sha256": sha256(path),
                         "request_sha256": receipt["request_sha256"], "decision": prior}
    return pins


def _visual_receipts(route_path, route, pages, digest, wanted, *, verify_image=False):
    """Recover old table rectangles and row identities from the original visual requests."""
    from .luna_digest_initial import _hash
    from .luna_digest_v2_contract import project_visual_table_facts

    receipts = {}
    for task in route.get("table_tasks", ()):
        table_id, number = task["table_id"], task["page_number"]
        if (number, table_id) not in wanted or task.get("mode") != "visual_table":
            continue
        stage = route_path.parent / "stages" / (task["task_id"] + "-visual")
        request_file, receipt_file = stage / "request.json", stage / "receipt.json"
        if not (request_file.is_file() and receipt_file.is_file()):
            continue
        request, receipt = read_json(request_file), read_json(receipt_file)
        prompt = request.pop("prompt")
        claimed = request.pop("request_sha256")
        if (request.get("stage") != "vtable_" + table_id or request.get("simulation")
                or _hash(request) != claimed or _hash(prompt) != request.get("prompt_sha256")
                or receipt.get("status") != "returned" or receipt.get("request_sha256") != claimed):
            continue
        _, separator, content = prompt.rpartition("Input metadata follows:")
        if not separator:
            continue
        metadata = json.loads(content)
        box = metadata.get("table_bbox")
        if (not box or len(box) != 4 or metadata.get("table_id") != table_id or metadata.get("page_number") != number):
            continue
        tables = [t for t in pages[number]["tables"] if t.get("id") == table_id]
        if len(tables) != 1 or tables[0].get("bbox") not in (None, box):
            continue
        tables[0]["bbox"] = box
        original = project_visual_table_facts(receipt["response"], tables[0], pages[number], digest)
        pin = {"request": relative(request_file), "request_sha256": sha256(request_file),
               "receipt": relative(receipt_file), "receipt_sha256": sha256(receipt_file)}
        if verify_image:
            images = request.get("images")
            if not metadata.get("image_is_crop") or images != [task.get("image_path")] or not images[0]:
                continue
            image = local_path(images[0])
            if relative(image).split("/")[:2] != ["artifacts", digest]:
                continue
            pin.update(image=relative(image), image_sha256=sha256(image))
        for row in original["facts"]:
            receipts[row["item_id"]] = (row, pin)
    return receipts


def _evaluate(path, parent_run, item_ids, revision_version):
    if revision_version not in {VERSION, REVIEW_VERSION, PANELS_VERSION, SIGN_VERSION, PRICE_PANEL_VERSION}:
        raise ValueError("Unknown comparison scope revision version")
    include_reviewed = revision_version == REVIEW_VERSION
    path = local_path(path)
    parent = read_json(path)
    selected = set(item_ids)
    if not selected or len(selected) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Comparison scope revision requires a pinned parent and distinct fact IDs")
    by_id = {row["item_id"]: row for row in parent["facts"]}
    if len(by_id) != len(parent["facts"]) or not selected <= by_id.keys():
        raise ValueError("Comparison scope fact identity differs from the parent")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Comparison scope original PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        raise ValueError("Comparison scope original route is missing")
    route_path, route, route_hash = archive
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    pages, _ = build_pages_from_route(effective)
    active = set(edition["active_pages"])
    changes, proofs, rejected = {}, {}, {}
    visual = {}
    if revision_version in {PANELS_VERSION, SIGN_VERSION}:
        wanted = {(by_id[k]["page_number"], table_id) for k in selected
                  if (by_id[k].get("evidence") or {}).get("source_kind") == "visual_table_image"
                  for table_id in by_id[k]["evidence"].get("block_ids", ()) if by_id[k]["page_number"] in active}
        visual = _visual_receipts(route_path, effective, pages, digest, wanted)
    previous_reviews = {key for key in selected if include_reviewed and by_id[key]["review_status"] in {"verified", "needs_revision"}}
    review_pins = _review_pins(route_path, previous_reviews) if previous_reviews else {}
    if revision_version == PRICE_PANEL_VERSION:
        from . import printed_price_change_panel as price_panel

        candidates = [r for r in parent["facts"] if price_panel.plausible(r) and r["page_number"] in active]
        wanted = {(r["page_number"], table_id) for r in candidates for table_id in r["evidence"].get("block_ids", ())}
        visual = _visual_receipts(route_path, effective, pages, digest, wanted, verify_image=True)
        match_fields = ("quote", "statement", "evidence", "subject", "metric", "unit", "measure_type",
                        "asof", "period_text", "comparison_kind", "value", "raw_value_text")
        if any(r["item_id"] not in visual or any(r.get(k) != visual[r["item_id"]][0].get(k) for k in match_fields)
               for r in candidates):
            candidates = []
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Comparison scope original page count differs")
        grid_cache = {}
        if revision_version == PRICE_PANEL_VERSION:
            panel_results = price_panel.select(candidates, doc, active, price_panel.recipe_order(effective.get("table_tasks")))
        for key in sorted(selected):
            row = by_id[key]
            if revision_version in {PANELS_VERSION, SIGN_VERSION}:
                if (row.get("review_status") != "needs_code_repair"
                        or revision_version == PANELS_VERSION and panels.DIAGNOSTIC not in row["diagnostics"]
                        or revision_version == SIGN_VERSION and not panel_sign.plausible(row)):
                    rejected[key] = "outside_historical_comparison_diagnostic"
                    continue
                if row["evidence"]["source_kind"] == "visual_table_image":
                    fields = ("quote", "statement", "evidence", "subject", "metric", "unit", "measure_type",
                              "asof", "period_text", "comparison_kind", "value", "raw_value_text")
                    if key not in visual or any(row.get(k) != visual[key][0].get(k) for k in fields):
                        rejected[key] = "visual_table_request_or_original_claim_unpinned"
                        continue
                result = panels.project(row, pages, active, doc, grid_cache, sign_only=revision_version == SIGN_VERSION)
            elif revision_version == PRICE_PANEL_VERSION:
                result = panel_results.get(key)
            elif plausible(row, include_reviewed=include_reviewed):
                result = project_pending_comparison(row, pages, active, doc, grid_cache=grid_cache,
                                                    include_reviewed=include_reviewed)
            else:
                result = None
            if result is None:
                rejected[key] = "outside_proved_comparison_scope"
                continue
            projected, proof = result
            pin = review_pins.get(key)
            if key in previous_reviews and (
                not pin or pin["decision"]["decision"] != row["review_status"]
                or pin["decision"]["reason"] != row.get("review_reason")
            ):
                rejected[key] = "original_review_decision_unpinned"
                continue
            changes[key] = projected
            proofs[key] = {"source_proof": proof, "previous_fields": {k: row.get(k) for k in proof["fields"]},
                           "original_review": {k: v for k, v in row.items() if k.startswith("review_")},
                           "admission": False}
            if key in visual:
                proofs[key]["original_visual_request"] = visual[key][1]
            if pin:
                proofs[key]["original_review_receipt"] = pin
    rules = [narrative.VERSION, continuation.VERSION] + ([continuation.REOPENED_VERSION] if include_reviewed else [])
    if revision_version in {PANELS_VERSION, SIGN_VERSION}:
        rules = [panels.VERSION] + ([panel_sign.VERSION] if revision_version == SIGN_VERSION else [])
    if revision_version == PRICE_PANEL_VERSION:
        rules = [price_panel.VERSION]
    return parent, changes, rejected, {
        "rule_version": revision_version,
        "field_rules": rules,
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
        "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_hash,
        "edition_scope": edition, "pending_only": True, "proofs": proofs,
    }


def screen(path, parent_run, item_ids, *, revision_version=VERSION):
    """Return independently proved fact IDs and preserve nonmatching IDs for census."""
    _, changes, rejected, _ = _evaluate(path, parent_run, item_ids, revision_version)
    return sorted(changes), rejected


def project_comparison_scope(path, parent_run, products, item_ids, *, revision_version=VERSION):
    """Build a child with freshly reproduced proof for every selected fact."""
    parent, changes, rejected, metadata = _evaluate(path, parent_run, item_ids, revision_version)
    if rejected:
        raise ValueError(f"Comparison scope proofs failed: {sorted(rejected)}")
    metadata.update(products=sorted(set(products or ())), fact_ids=sorted(changes), item_ids=[])
    successor = deepcopy(parent)
    for key in _PRIOR:
        successor.pop(key, None)
    successor.update(
        revision_projection=metadata,
        version=f"{parent['version']}+{revision_version}.{_fingerprint(metadata)[:16]}",
        facts=[changes.get(row["item_id"], row) for row in parent["facts"]],
        repair_needed=[changes.get(row["item_id"], row) for row in parent.get("repair_needed", ())],
        usage={**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    if revision_version == REVIEW_VERSION:
        repair_ids = {row["item_id"] for row in successor["repair_needed"]}
        successor["repair_needed"].extend(changes[key] for key in sorted(changes) if key not in repair_ids)
        lost_admissions = sum(r["review_status"] == "verified" and r["item_id"] in changes for r in parent["facts"])
        successor["counts"] = {**parent["counts"], "repair_needed": len(successor["repair_needed"]),
                               "facts_verified": parent["counts"]["facts_verified"] - lost_admissions}
    return successor


def replay_comparison_scope(bundle):
    meta = bundle["revision_projection"]
    expected = project_comparison_scope(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["fact_ids"],
                                        revision_version=meta["rule_version"])
    if expected != bundle:
        raise ValueError("Comparison scope child differs from immutable replay")
    return expected
