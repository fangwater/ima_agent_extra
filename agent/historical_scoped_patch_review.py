"""Reopen a revised view when its archived patch supplied the last admission decision."""

from collections import defaultdict
import re

from .historical_independent_review_audit import _FIELDS, _receipt
from .historical_revision_projection import _ancestors
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .scoped_patch_review_policy import REASON

VERSION = "revision-projection-v1-scoped-patch-admission"
OLD_REASON = "verified_after_scoped_patch"


def _signature(row):
    # Alternate runs can produce different raw IDs for the same normalized claim.
    return _fingerprint({key: row.get(key) for key in (*_FIELDS["views"], "page_number", "evidence")})


def _scope_sources(scope, pdf, parent_path, parent, ids):
    if scope["pdf_sha256"] != pdf or not scope["registered_bundles"]:
        raise ValueError("Scoped patch review source identity is missing")
    protected = set(scope["operator_target_ids"])
    runs = scope["registered_bundles"]
    if protected.intersection({pdf, *ids, *(ref["run_id"] for ref in runs)}):
        raise ValueError("An operator decision exists for this report or selection")
    targets = {row["item_id"]: row for row in parent["views"] if row["item_id"] in ids}
    signatures = defaultdict(set)
    for iid, row in targets.items():
        signatures[_signature(row)].add(iid)
    aliases = defaultdict(set)
    for iid in ids:
        aliases[iid].add(iid)
    chain = _ancestors(parent_path, parent, pdf)
    registered = {local_path(ref["path"]): ref for ref in runs}
    if len(registered) != len(runs) or not chain.keys() <= registered.keys():
        raise ValueError("The frozen review scope does not cover each parent uniquely")
    expected_stages = set()
    for path, ref in registered.items():
        for name in ref["ordinary_stages"]:
            if not re.fullmatch(r"review-batch-[0-9]+", name):
                raise ValueError("Invalid archived ordinary review stage name")
            expected_stages.add(path.parent / "stages" / name)
        if sha256(path) != ref["sha256"]:
            raise ValueError("A frozen report reviewed alongside the patched claim changed")
        data = chain[path] if path in chain else read_json(path)
        if data["pdf_sha256"] != pdf or compute_run_id(data) != ref["run_id"]:
            raise ValueError("An alternate run does not belong to the same PDF")
        for row in data["views"]:
            related = signatures.get(_signature(row))
            if related:
                aliases[row["item_id"]].update(related)
    if aliases.keys() & protected:
        raise ValueError("An equivalent view has an operator decision")
    seen_stages = set()
    for ref in scope["ordinary_reviews"]:
        request = local_path(ref["request"])
        receipt = local_path(ref["receipt"])
        stage = request.parent
        if (stage not in expected_stages or stage in seen_stages or request.name != "request.json"
                or receipt != stage / "receipt.json"):
            raise ValueError("Independent review is outside the registered report scope")
        seen_stages.add(stage)
        meta, requested, decisions = _receipt(stage)
        if ((meta.get("request_file_sha256"), meta.get("receipt_file_sha256"))
                != (ref["request_sha256"], ref["receipt_sha256"])
                or read_json(request).get("stage") != stage.name.replace("-", "_")):
            raise ValueError("The archived ordinary review request or receipt changed")
        if meta["stage_status"] not in {"returned", "transport_receipt_failed"} or meta.get("simulated") is not False:
            raise ValueError("Independent review status is unproved")
        for claim in requested:
            if claim.get("item_id") in aliases:
                # Preserve the old admission until a separate review targeting
                # this exact candidate or its equivalent is reconciled.
                if meta["stage_status"] == "returned" or decisions.get(claim["item_id"]):
                    raise ValueError("An independent review addressed the patched view")
    if seen_stages != expected_stages:
        raise ValueError("An archived ordinary review is missing from the selection")
    return targets


def project(parent_path, parent_run, scope_path, digest, ids):
    path, scope_path = local_path(parent_path), local_path(scope_path)
    parent, scope = read_json(path), read_json(scope_path)
    if (not ids or len(ids) != len(set(ids)) or sha256(scope_path) != digest
            or parent_run != compute_run_id(parent) or scope["parent_run"] != parent_run
            or set(ids) - set(scope["candidate_ids"])):
        raise ValueError("Patched review selection differs from its frozen parent or scope")
    pdf = parent["pdf_sha256"]
    if sha256(local_path(parent["pdf_path"])) != pdf:
        raise ValueError("The original report file changed")
    selected = _scope_sources(scope, pdf, path, parent, set(ids))
    if set(selected) != set(ids):
        raise ValueError("The current run is missing a scoped patch output")
    route = _archived_route(path, parent)
    if not route or route[2] != scope["route_sha256"]:
        raise ValueError("Original extraction route is unproved")
    original_path = route[0].with_name("bundle.json")
    if relative(original_path) != scope["origin_bundle"]:
        raise ValueError("Patched view origin differs from the selected route")
    original = read_json(original_path)
    outputs = {r["item_id"]: r for r in original["views"]}
    stage = original_path.parent / "stages/view-patch-0"
    meta, inputs, returned = _receipt(stage, marker='{"items":', response_key="patches")
    responses = read_json(stage / "receipt.json").get("response", {}).get("patches", [])
    if (meta["stage_status"] != "returned" or meta.get("simulated") is not False
            or read_json(stage / "request.json").get("stage") != "scoped_view_patch"
            or meta["request_file_sha256"] != scope["patch_request_sha256"]
            or meta["receipt_file_sha256"] != scope["patch_receipt_sha256"]):
        raise ValueError("The accepted proposal lacks its real, pinned patch request and receipt")
    changes = {}
    proofs = {}
    for iid, row in selected.items():
        links = [o for o in original["view_patch_outcomes"] if o.get("patched_item_id") == iid]
        if (row.get("review_status") != "verified" or row.get("review_reason") != OLD_REASON
                or row.get("diagnostics") or row != outputs.get(iid) or len(links) != 1
                or links[0].get("status") != "verified"):
            raise ValueError("The current view is not the direct accepted output of the archived patch")
        previous = links[0]["item_id"]
        if previous in scope["operator_target_ids"]:
            raise ValueError("An operator decision exists for the original view")
        submitted = [r for r in inputs if r.get("item_id") == previous]
        proposed = [r for r in responses if r.get("item_id") == previous]
        if (previous == iid or len(submitted) != 1 or len(proposed) != 1 or len(returned.get(previous, [])) != 1
                or set(proposed[0]) != {"item_id", "patched_view"} or not proposed[0]["patched_view"]
                or proposed[0]["patched_view"] == submitted[0]["view"]
                or submitted[0]["page_number"] != row["page_number"]
                or stable_item_id("v2-view", pdf, row["page_number"], proposed[0]["patched_view"]) != iid):
            raise ValueError("Patch request, response, and final item ID do not describe the same view")
        changes[iid] = {**row, "review_status": "review_required", "review_reason": REASON}
        proofs[iid] = {"original_item_id": previous, "proposal_sha256": _fingerprint(proposed[0]["patched_view"]),
                       "original_review": {"review_status": row["review_status"], "review_reason": OLD_REASON},
                       "source_view_sha256": _fingerprint(row), "admission": False}
    metadata = {"rule_version": VERSION, "parent_run": parent_run, "parent_bundle": relative(path),
                "parent_sha256": sha256(path), "pdf_sha256": pdf, "route_sha256": route[2],
                "scope_path": relative(scope_path), "scope_sha256": digest, "item_ids": sorted(changes),
                "fact_ids": [], "proofs": proofs}
    child = complete_view_successor(parent, metadata, changes)
    child["counts"]["views_verified"] = sum(r["review_status"] == "verified" for r in child["views"])
    return child


def replay(child):
    meta = child["revision_projection"]
    expected = project(meta["parent_bundle"], meta["parent_run"], meta["scope_path"], meta["scope_sha256"], meta["item_ids"])
    if expected != child:
        raise ValueError("The revised scoped patch admission does not reproduce")
    return expected
