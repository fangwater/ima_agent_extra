"""Trace a stored price direction back to a returned extraction and its host projection."""

from collections import defaultdict

from .history_claim_projection import _META_KEYS, _archived_route, _read_archive
from .luna_digest_initial import _hash
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, relative

FIELDS = ("topic_slot", "stance_type", "price_direction", "price_implication", "metric_direction",
          "direction", "target_product", "quote", "statement")


def _signature(row, field):
    return (field in row, row.get(field))


def compare(raw, projected, parent, current):
    """Missing fields and explicit nulls have distinct provenance."""
    changes = {}
    for label, before, after in (("projection", raw, projected), ("bundle", projected, parent),
                                 ("database", parent, current)):
        changes[label] = [field for field in FIELDS if _signature(before, field) != _signature(after, field)]
    if "price_direction" not in raw:
        origin = "missing_in_response"
    elif raw["price_direction"] is None:
        origin = "null_in_response"
    elif raw["price_direction"] == "unknown":
        origin = "unknown_in_response"
    elif any("price_direction" in step for step in changes.values()):
        origin = "direction_changed_after_response"
    else:
        origin = "direction_preserved_from_response"
    return origin, changes


def _source_stage(stage):
    request, request_digest = _read_archive(local_path(stage / "request.json"))
    receipt, receipt_digest = _read_archive(local_path(stage / "receipt.json"))
    prompt = request.pop("prompt")
    request_hash = request.pop("request_sha256")
    if (_hash(request) != request_hash or _hash(prompt) != request.get("prompt_sha256")
            or request.get("simulation") is not False or receipt.get("request_sha256") != request_hash
            or (receipt.get("stage"), receipt.get("version")) != (request.get("stage"), request.get("version"))):
        raise ValueError("Request and receipt provenance mismatch")
    if receipt.get("status") != "returned":
        return None
    projected, projected_digest = _read_archive(local_path(stage / "projected.json"))
    source = {"stage": relative(stage), "version": request["version"], "schema_sha256": request["schema_sha256"],
              "request_sha256": request_hash, "request_file_sha256": request_digest,
              "receipt_file_sha256": receipt_digest, "projected_file_sha256": projected_digest,
              "prompt_chars": len(prompt)}
    return receipt["response"], projected, source


def _matches(output, parents, wanted, pdf_sha):
    raw, projection, anchor = output
    indexed = {v["item_id"]: v for p in projection.get("pages", [projection])
               for v in p.get("views", []) if v["item_id"] in wanted}
    # The host can rebind a returned quote to another page before assigning the ID.
    page_numbers = {v["page_number"] for v in indexed.values()}
    for response_page in raw.get("pages", []):
        for view in response_page.get("views", []):
            for number in page_numbers:
                iid = stable_item_id("v2-view", pdf_sha, number, view)
                if iid in indexed:
                    origin, changes = compare(view, indexed[iid], parents[iid], wanted[iid])
                    yield iid, {**anchor, "returned_page": response_page.get("page_number"), "projected_page": number,
                                "returned_price_direction": view.get("price_direction"), "origin": origin,
                                "changed_fields": changes}


def audit_report(rows):
    first = rows[0]
    parent_path = local_path(first["bundle_path"])
    parent, parent_digest = _read_archive(parent_path)
    pdf_sha = first["pdf_sha256"]
    if compute_run_id(parent) != first["run_id"] or parent["pdf_sha256"] != pdf_sha:
        raise ValueError("Snapshot differs from archived report identity")
    if any((row["run_id"], row["pdf_sha256"], row["bundle_path"]) !=
           (first["run_id"], pdf_sha, first["bundle_path"]) for row in rows):
        raise ValueError("Mixed report identities")
    wanted = {row["item_id"]: row for row in rows}
    parents = {row["item_id"]: row for row in parent["views"] if row["item_id"] in wanted}
    if (len(wanted) != len(rows) or parents.keys() != wanted.keys()
            or any(wanted[iid]["page_number"] != parents[iid]["page_number"] for iid in wanted)):
        raise ValueError("Bundle and snapshot item identities differ")
    route = parent_path.with_name("route.json")
    if not route.is_file() or any(parent.get(key) for key in _META_KEYS):
        archived = _archived_route(parent_path, parent)
        route = archived[0] if archived else None
    candidates = defaultdict(list)
    stage_errors = []
    if route:
        for stage in sorted((route.parent / "stages").glob("*")):
            if not stage.name.startswith(("text-views-chunk-", "text-chunk-", "dual-chunk-", "recall-p")):
                continue
            try:
                output = _source_stage(stage)
            except (KeyError, OSError, ValueError) as exc:
                stage_errors.append({"stage": relative(stage), "error": str(exc)})
                continue
            if output:
                for iid, match in _matches(output, parents, wanted, pdf_sha):
                    candidates[iid].append(match)
    results = []
    for iid, row in wanted.items():
        matches = candidates[iid]
        outcome = matches[0]["origin"] if len(matches) == 1 else (
            "multiple_response_matches" if matches else "untraced")
        if stage_errors or not route:
            outcome = "incomplete_archive"
        results.append({"run_id": first["run_id"], "pdf_sha256": pdf_sha, "item_id": iid,
                        "bundle_sha256": parent_digest, "database_direction": row["price_direction"],
                        "report_year": row["report_date"][:4] if row.get("report_date") else "undated",
                        "source_kind": row["source_kind"], "outcome": outcome, "matches": matches,
                        "stage_errors": stage_errors})
    return results
