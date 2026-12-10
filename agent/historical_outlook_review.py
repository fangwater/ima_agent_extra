"""Re-prove complete outlook rating rows before independent review packaging."""

from . import contract_outlook_grid as outlook, morning_outlook_rows as morning, signed_period_rating as signed
from .historical_contract_outlook_revision import MORNING_VERSION, SIGNED_VERSION, VERSION, _extraction_sources, replay_contract_outlook
from . import printed_outlook_logic as logic, printed_outlook_logic_review as logic_review
from .historical_direction_origin import _source_stage
from .history_claim_projection import _lineage_meta, _read_archive, adapt_route
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, sha256
from .price_read_protection import OUTLOOK_ROW_PENDING


def _repair(row):
    if step := signed.receipt(row):
        return step
    matches = [entry for entry in row.get("code_repairs", ())
               if entry.get("rule_version") in {outlook.VERSION, morning.VERSION}
               and entry.get("code") == "bound_contract_outlook_rating_cells"]
    return matches[0] if len(matches) == 1 else None


def _original(row, repair):
    if repair["rule_version"] == signed.VERSION:
        return signed.original(row, repair)
    return {**row, "evidence": repair["source_proof"]["original_binding"],
            "review_status": repair["original_review_status"], "review_reason": repair["original_review_reason"],
            "diagnostics": repair["original_diagnostics"]}


def verified_outlooks(rows, path, bundle, route_path, route, route_sha, digest, document):
    archived = {row["item_id"]: row for row in bundle["views"]}
    selected = {row["item_id"]: row for row in rows
                if row.get("diagnostics") == [OUTLOOK_ROW_PENDING] and _repair(row)
                and row == archived.get(row["item_id"])}
    if not selected:
        return {}
    if (sha256(route_path) != route_sha or route.get("pdf_sha256") != digest
            or bundle.get("pdf_sha256") != digest or sha256(local_path(document.name)) != digest):
        raise ValueError("Outlook review PDF or route is not the pinned source")
    column_rows = [row for row in selected.values() if logic.receipt(row)]
    result = logic_review.historical_scopes(column_rows, bundle, route_path, route, document, digest)
    for row in column_rows:
        del selected[row["item_id"]]
    visited = set()
    while selected and (meta := _lineage_meta(bundle)):
        if path in visited or bundle["pdf_sha256"] != digest or meta.get("route_sha256", route_sha) != route_sha:
            raise ValueError("Outlook review lineage differs from the original source route")
        visited.add(path)
        if meta.get("rule_version") in {VERSION, MORNING_VERSION, SIGNED_VERSION}:
            replay = replay_contract_outlook(bundle)
            sources = replay["revision_projection"]["proofs"]
            for iid in selected.keys() & sources.keys():
                result[iid] = sources[iid]
                del selected[iid]
        else:
            from .luna_digest_v2_reproject import reproject_bundle_dir

            if reproject_bundle_dir(path.parent) != bundle:
                raise ValueError("Outlook review successor does not match its authorized projection")
        if selected:
            path = local_path(meta["parent_bundle"])
            bundle, parent_sha = _read_archive(path)
            if (parent_sha, compute_run_id(bundle), bundle["pdf_sha256"]) != (
                meta["parent_sha256"], meta["parent_run"], digest,
            ):
                raise ValueError("Outlook review predecessor differs from its pinned identity")
            prior = {row["item_id"]: row for row in bundle["views"]}
            selected = {iid: row for iid, row in selected.items() if prior.get(iid) == row}
    if not selected:
        return result

    # The ordinary no-review extraction keeps its original request and receipt
    # beside the route. Bind the target and contract from that response too.
    mapped, edition = adapt_route(route, document.name, bundle)
    active = set(edition["active_pages"])
    originals = {iid: _original(row, _repair(row)) for iid, row in selected.items() if row["page_number"] in active}
    if not originals:
        return result
    receipt_rows = [{**r, "contract": signed.printed_contract(r)} if _repair(selected[i])["rule_version"] == signed.VERSION else r
                    for i, r in originals.items()]
    receipts = _extraction_sources(path, compute_run_id(bundle), digest, bundle.get("report_date"), receipt_rows)
    for iid, original in originals.items():
        row = selected[iid]
        repair = _repair(row)
        if repair["rule_version"] == signed.VERSION:
            from .luna_digest_v2_reproject import build_pages_from_route

            policy = signed
            pages, _ = build_pages_from_route(mapped)
            binding = signed.prove(original, pages[1], document, signed.signed_issue(document, bundle.get("report_date")))
            if binding and not signed.permitted_support(binding, route.get("skipped_pages", ())):
                continue
        else:
            policy = morning if repair["rule_version"] == morning.VERSION else outlook
            binding = policy.analyze(original, document[original["page_number"] - 1], expected_issue=bundle.get("report_date"))
        if binding and binding == repair["source_proof"] and policy.correct(original, binding)["evidence"] == row["evidence"]:
            result[iid] = {"source_proof": binding, "extraction_receipt": receipts[iid],
                           "original_diagnostics": original["diagnostics"], "admission": False}
    return result


def support_pages(scope):
    proof = scope["source_proof"]
    if proof.get("rule_version") == logic.VERSION:
        return {1, proof["page_number"]}
    if proof.get("rule_version") == signed.VERSION:
        return {p["page_number"] for p in proof["issue"]["pages"]}
    return {proof["page_number"], proof["issue"].get("page_number", 1)}


def check_review_scope(row, scope, contexts, digest):
    if logic.receipt(row):
        return logic_review.check_scope(row, scope, contexts, digest)
    repair = _repair(row)
    proof = scope.get("source_proof") or {}
    receipt = scope.get("extraction_receipt") or {}
    cells = proof.get("cells") or {}
    required = {"product_header", "rating_header", "product", "rating"}
    is_morning = repair and repair["rule_version"] == morning.VERSION
    policy = morning if is_morning else outlook
    target = (morning._target if is_morning else outlook._instrument)(row.get("target_product"))
    if repair and repair["rule_version"] == signed.VERSION:
        if (row.get("review_reason") not in {signed.REASON, "missing_review_decision"} or row.get("item_type") != "view"
                or row.get("diagnostics") != [OUTLOOK_ROW_PENDING] or scope.get("admission") is not False
                or not signed.review_source(row) or proof != repair.get("source_proof")
                or not receipt.get("receipt_file_sha256") or receipt.get("projected_page") != row.get("page_number")):
            raise ValueError("Signed outlook review requires the printed contract, period, signer and original receipt")
        policy = signed
    elif (row.get("item_type") != "view" or row.get("review_reason") not in {outlook.PENDING_REASON, "missing_review_decision"}
            or row.get("diagnostics") != [OUTLOOK_ROW_PENDING] or not repair
            or proof != repair.get("source_proof") or proof.get("rule_version") != policy.VERSION
            or proof.get("admission") is not False or scope.get("admission") is not False
            or proof.get("page_number") != row.get("page_number") or not proof.get("issue", {}).get("day")
            or proof.get("target") != target
            or proof.get("raw_contract") != row.get("contract") or not required <= cells.keys()
            or proof.get("unverified_driver_tags") or proof.get("statement_needs_review")
            or not receipt.get("receipt_file_sha256") or receipt.get("projected_page") != row.get("page_number")):
        raise ValueError("Independent review lacks the matching complete source-backed outlook proof")
    original = _original(row, repair)
    if (policy.correct(original, proof)["evidence"] != row.get("evidence")
            or row.get("evidence", {}).get("source_kind") != "native_outlook_table"):
        raise ValueError("Independent review outlook table evidence differs from the proved rating row")
    if any(not contexts.get(n, {}).get("image_sha256") for n in support_pages(scope)):
        raise ValueError("Outlook review requires the original issue and rating page images")
    try:
        response, _, anchor = _source_stage(local_path(receipt["stage"], must_exist=False))
        if any(receipt.get(key) != value for key, value in anchor.items()):
            raise ValueError("Outlook review extraction receipt differs from the pinned source")
        matches = [item for page in response["pages"] for item in page.get("views", ())
                   if stable_item_id("v2-view", digest, row["page_number"], item) == row["item_id"]]
        expected = {**original, "contract": signed.printed_contract(original)} if policy is signed else original
        if len(matches) != 1 or any(matches[0].get(key) != expected.get(key) for key in ("quote", "target_product", "contract")):
            raise ValueError("Outlook review extraction receipt does not prove the original target, contract and quote")
    except (OSError, KeyError, TypeError) as error:
        raise ValueError("Outlook review extraction receipt is unavailable") from error
