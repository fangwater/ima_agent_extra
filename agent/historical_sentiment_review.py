"""Re-bind numbered driver sections before packaging an independent review."""
from .cached_view_evidence import load_cached_view_pages
from . import product_sentiment_list_scope as sentiment


def _repair(row):
    matches = [entry for entry in row.get("code_repairs", ()) if entry.get("rule_version") == sentiment.VERSION
               and entry.get("code") == "bound_product_sentiment_list_scope"]
    return matches[0] if len(matches) == 1 else None


def verified_scopes(rows, route_path, digest, document):
    if not rows:
        return {}
    from . import printed_inventory_verdict as inventory, printed_inventory_review
    from . import named_supply_price_support_review as named_support
    from . import dated_inventory_summary, dated_inventory_review, printed_lithium_supply_ceiling_review as lithium
    dated = [row for row in rows if dated_inventory_summary.receipt(row)]
    scopes = {}
    named = [row for row in rows if named_support.requires(row)]
    lithium_rows = [row for row in rows if lithium.requires(row)]
    if named or lithium_rows:
        from .history_claim_projection import adapt_route, build_pages_from_route
        from .paths import read_json

        route = read_json(route_path)
        _, edition = adapt_route(route, document.name, route)
        active = set(edition["active_pages"]) - {page["page_number"] for page in route.get("skipped_pages", ())}
        pages, _ = build_pages_from_route(route)
        for row in named:
            number = row["page_number"]
            if number in active and number in pages:
                issue = row["code_repairs"][-1]["source_proof"]["publisher_cover"]["issue"]
                scope, _ = named_support.verify_original(row, route, route_path, pages[number], document, active, issue)
                scopes[row["item_id"]] = scope
        for row in lithium_rows:
            if 1 not in active or 1 not in pages:
                raise ValueError("Lithium supply ceiling original page is outside the edition")
            scope, _ = lithium.verify_original(row, document, pages[1], active, route_path, digest)
            scopes[row["item_id"]] = scope
        rows = [row for row in rows if not named_support.requires(row) and not lithium.requires(row)]
        if not rows:
            return scopes
    if dated:
        from .historical_dated_inventory_summary import eligible_edition
        from .luna_digest_v2_reproject import build_pages_from_route
        from .paths import read_json

        route = read_json(route_path)
        if eligible_edition(route, document.name, route):
            pages, _ = build_pages_from_route(route)
            cover = dated_inventory_summary._cover(document[0], None)
            for row in dated:
                proof = dated_inventory_review.review_scope(row, pages[2], document, cover)
                if proof:
                    scopes[row["item_id"]] = proof
        rows = [row for row in rows if not dated_inventory_summary.receipt(row)]
    inventory_rows = [row for row in rows if inventory.receipt(row)]
    if inventory_rows:
        from .history_claim_projection import adapt_route
        from .luna_digest_v2_reproject import build_pages_from_route
        from .paths import read_json

        route = read_json(route_path)
        effective, edition = adapt_route(route, document.name, route)
        skipped = {s["page_number"] for s in effective.get("skipped_pages", ())}
        active = set(edition["active_pages"]) - skipped
        routed, _ = build_pages_from_route(effective)
        cover = inventory.cover_source(document[0])
        for row in inventory_rows:
            n = row["page_number"]
            if 1 not in skipped and n in active and n in routed:
                scope = printed_inventory_review.review_scope(row, routed[n], document[n-1], cover)
                if scope:
                    scopes[row["item_id"]] = scope
        rows = [row for row in rows if not inventory.receipt(row)]
        if not rows:
            return scopes
    numbers = {row["page_number"] for row in rows}
    pages = load_cached_view_pages(route_path, digest, page_numbers=numbers)
    for row in rows:
        repair = _repair(row)
        number = row["page_number"]
        if not repair or number not in pages or not 1 <= number <= len(document):
            continue
        original = {**row, "review_status": repair.get("original_review_status"),
                    "diagnostics": repair.get("original_diagnostics")}
        checked = sentiment.proof(original, pages[number], document[number - 1])
        if checked and checked == repair.get("source_proof"):
            scopes[row["item_id"]] = checked
    return scopes


def check_review_scope(row, scope, contexts):
    if scope.get("rule_version") == "independent-review-v10-named-supply-price-support":
        from .named_supply_price_support_review import check_scope

        return check_scope(row, scope, contexts, scope["pdf_sha256"])
    from . import printed_lithium_supply_ceiling_review as lithium
    if scope.get("rule_version") == lithium.VERSION:
        return lithium.check_scope(row, scope, contexts, scope["pdf_sha256"])
    from .dated_inventory_summary import VERSIONS as dated_versions
    if scope.get("rule_version") in dated_versions:
        from .dated_inventory_review import check_context
        return check_context(row, scope, contexts)
    if scope.get("rule_version") in {"printed-inventory-verdict-v1", "printed-inventory-verdict-v2-numbered-block"}:
        from .printed_inventory_review import check_context
        return check_context(row, scope, contexts)
    repair = _repair(row)
    if (row.get("item_type") != "view" or row.get("review_reason") not in {sentiment.PENDING_REASON, "missing_review_decision"}
            or not repair or repair.get("source_proof") != scope or scope.get("rule_version") != sentiment.VERSION
            or scope.get("admission") is not False or scope.get("page_number") != row.get("page_number")
            or scope.get("target_product") != sentiment._canonical(row.get("target_product"))
            or scope.get("sentiment") != {"bearish": "利空", "bullish": "利多"}.get(row.get("price_implication"))
            or not scope.get("selected_lines") or not scope.get("original_binding")
            or any(row["evidence"].get(key) != value for key, value in scope["original_binding"].items())):
        raise ValueError("Independent review lacks the matching source-backed product scope proof")
    numbers = {scope["page_number"]}
    if cover := scope.get("cover_attribution"):
        numbers.add(cover["page_number"])
    if any(not contexts.get(n, {}).get("image_sha256") for n in numbers):
        raise ValueError("Product scope review requires every supporting original page image")
