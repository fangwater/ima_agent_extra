"""Immutable successors for source-checked revisions still awaiting review."""

from copy import deepcopy

import pymupdf

from .historical_condition_text_revision import VERSION as CONDITION_VERSION, propose_condition_revision
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, _fingerprint, _lineage_meta, adapt_route, build_pages_from_route
from .luna_digest_v2_contract import NON_PRICE_DIRECTION_REPAIR_V2, VIEW_GUARD_V10
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1"
_OTHER_PROJECTIONS = ("history_claim_projection", "page_field_projection", "report_edition_projection",
                      "view_recovery_projection", "non_price_projection")


def _ancestors(path, parent, pdf_digest):
    ancestry = {}
    while path not in ancestry:
        ancestry[path] = parent
        link = _lineage_meta(parent)
        if link is None:
            return ancestry
        path = local_path(link["parent_bundle"])
        parent = read_json(path)
        if (sha256(path), compute_run_id(parent), parent["pdf_sha256"]) != (
            link["parent_sha256"], link["parent_run"], pdf_digest,
        ):
            raise ValueError("Revision review ancestor differs from its pinned source")
    raise ValueError("Revision review ancestry contains a cycle")


def project_revisions(path, parent_run, products, references):
    """Replay receipt references; derive all successor fields from original data."""
    path = local_path(path)
    parent = read_json(path)
    if compute_run_id(parent) != parent_run or parent["admission_mode"].endswith("_no_review"):
        raise ValueError("Revision projection requires the original independently reviewed run")
    if not references or any(set(r) != {"item_id", "stage", "request_sha256", "receipt_sha256"} for r in references):
        raise ValueError("Revision references must identify only the original item and receipt")
    selected = {ref["item_id"]: ref for ref in references}
    if len(selected) != len(references):
        raise ValueError("Revision item references must be unique")
    originals = {row["item_id"]: row for row in parent["views"]}
    if len(originals) != len(parent["views"]) or not selected.keys() <= originals.keys():
        raise ValueError("Revision item identity differs from the parent")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Revision original PDF checksum differs")
    ancestry = _ancestors(path, parent, digest)
    archived_route = _archived_route(path, parent)
    if archived_route is None:
        raise ValueError("Revision source route is missing")
    route_path, route, route_digest = archived_route
    effective, edition = adapt_route(route, pdf, parent)
    effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    routed, _ = build_pages_from_route(effective)
    pages = {n: routed[n] for n in edition["active_pages"]}
    products = sorted(set(products or ()))
    options = {"report_products": products, "view_guard_version": VIEW_GUARD_V10,
               "view_repair_version": NON_PRICE_DIRECTION_REPAIR_V2}
    changes = {}
    proofs = []
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        for iid, ref in sorted(selected.items()):
            stage = local_path(ref["stage"], must_exist=False)
            reviewed_path = stage.parent.parent / "bundle.json"
            reported = ancestry.get(reviewed_path)
            if (reported is None or not stage.name.startswith("review-batch-") or stage.parent.name != "stages"
                    or reported["admission_mode"].endswith("_no_review")):
                raise ValueError("Revision stage is not an independent review on the pinned ancestry")
            row = originals[iid]
            number = row["page_number"]
            if number not in pages:
                raise ValueError("Revision source page is outside the active report edition")
            proof = propose_condition_revision(
                row, pages[number], pages, source[number - 1], digest, options,
                stage_path=stage, expected_request_sha256=ref["request_sha256"],
                expected_receipt_file_sha256=ref["receipt_sha256"],
            )
            if proof is None or proof["review"]["stage"]["request_version"] != reported["version"]:
                raise ValueError(f"Revision proof no longer validates: {iid}")
            candidate = proof["candidate"]
            if candidate["review_status"] != "review_required" or proof["admission"]:
                raise ValueError("Revision projection cannot admit a claim")
            changes[iid] = {**row, "condition_text": candidate["condition_text"],
                            "template_statement": candidate["template_statement"],
                            "review_status": candidate["review_status"], "review_reason": candidate["review_reason"]}
            proofs.append(proof)
    meta = {"rule_version": VERSION, "condition_rule_version": CONDITION_VERSION,
            "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": sha256(path),
            "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": route_digest,
            "edition_scope": edition, "products": products, "item_ids": sorted(changes),
            "references": [selected[iid] for iid in sorted(selected)], "proofs": proofs}
    successor = deepcopy(parent)
    for key in (*_OTHER_PROJECTIONS, "revision_projection"):
        successor.pop(key, None)
    successor.update(
        revision_projection=meta, version=f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}",
        views=[changes.get(row["item_id"], row) for row in successor["views"]],
        usage={**{k: 0 for k,v in parent.get("usage", {}).items() if type(v) is int},
               "source_extraction_usage": parent.get("usage", {})},
    )
    return successor


def replay_projection(bundle):
    meta = bundle["revision_projection"]
    if meta["rule_version"] == "revision-projection-v4-native-driver-relations":
        from .historical_native_driver_relations import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v3-native-driver-families":
        from .historical_native_driver_families import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v2-native-driver-coverage":
        from .historical_native_driver_coverage import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-native-driver-claims":
        from .historical_native_driver_claims import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-invalid-ordinary-review":
        from .historical_ordinary_review_reopening import replay

        return replay(bundle)
    if meta["rule_version"] in {"revision-projection-v1-broader-hidden-divider-scope", "revision-projection-v1-short-divider-context"}:
        from .historical_divider_source_scope import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-visible-volatility-risk":
        from .historical_volatility_risk import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-position-outlook-grid":
        from .historical_position_outlook_grid import replay

        return replay(bundle)
    if meta["rule_version"] in {"revision-projection-v1-repeated-product-risk-row", "revision-projection-v1-single-page-risk-publisher-credit"}:
        from .historical_repeated_product_risk import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-side-label-risk-attribution":
        from .historical_side_label_risk_attribution import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-single-option-contract":
        from .historical_single_option_contract import replay

        return replay(bundle)
    if meta["rule_version"] in {"revision-projection-v1-scanned-daily-comment",
                                "revision-projection-v1-scanned-regional-supply"}:
        from .historical_scanned_daily_comment import replay

        return replay(bundle)
    if meta["rule_version"] in ("revision-projection-v1-numbered-risk-product-scope",
                                "revision-projection-v2-numbered-risk-product-scope"):
        from .historical_numbered_risk_product_scope import replay

        return replay(bundle)
    if meta["rule_version"] in {"revision-projection-v1-conditional-supply-section",
                                "revision-projection-v2-weekend-conditional-supply"}:
        from .historical_conditional_supply import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-side-label-risk-scope":
        from .historical_side_label_risk_scope import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v2-emotion-logic":
        from .historical_emotion_logic_supplement import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-emotion-logic":
        from .historical_emotion_logic import replay

        return replay(bundle)
    if meta["rule_version"] in ("revision-projection-v1-scoped-patch-price-outlook",
                                "revision-projection-v2-scoped-patch-price-outlook"):
        from .historical_qualified_price_outlook import replay

        return replay(bundle)
    if meta["rule_version"] in ("revision-projection-v1-scanned-futures-return",
                                "revision-projection-v1-printed-operating-rate-level"):
        from . import printed_operating_rate_level, scanned_futures_return
        from .historical_native_fact_revision import replay

        rule = scanned_futures_return if meta["rule_version"] == scanned_futures_return.REVISION else printed_operating_rate_level
        return replay(rule, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-futures-observation-window":
        from . import printed_futures_observation_window
        from .historical_native_fact_revision import replay

        return replay(printed_futures_observation_window, bundle)
    if meta["rule_version"] == "revision-projection-v1-same-sentence-comparison-replay":
        from . import same_sentence_comparison_replay
        from .historical_native_fact_revision import replay

        return replay(same_sentence_comparison_replay, bundle)
    if meta["rule_version"] == "revision-projection-v1-aluminum-inventory-series":
        from .historical_aluminum_inventory_series import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-regional-inventory-endpoints":
        from . import regional_inventory_delta
        from .historical_native_fact_revision import replay

        return replay(regional_inventory_delta, bundle)
    if meta["rule_version"] in {"revision-projection-v1-option-volatility-state",
                                "revision-projection-v1-reopened-option-volatility-state"}:
        from . import option_volatility_state
        from .historical_native_fact_revision import replay

        return replay(option_volatility_state, bundle)
    if meta["rule_version"] in {"revision-projection-v2-option-volatility-state",
                                "revision-projection-v2-reopened-option-volatility-state"}:
        from . import named_option_volatility_state
        from .historical_native_fact_revision import replay

        return replay(named_option_volatility_state, bundle)
    if meta["rule_version"] in {"revision-projection-v1-printed-previous-session-prices",
                                "revision-projection-v1-reopened-printed-previous-session-prices"}:
        from . import printed_previous_session_prices
        from .historical_native_fact_revision import replay

        return replay(printed_previous_session_prices, bundle)
    if meta["rule_version"] in {"revision-projection-v1-printed-previous-session-lot-levels",
                                "revision-projection-v1-reopened-printed-previous-session-lot-levels"}:
        from . import printed_previous_session_lot_levels
        from .historical_native_fact_revision import replay

        return replay(printed_previous_session_lot_levels, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-previous-session-price-glyph":
        from . import printed_previous_session_price_glyph
        from .historical_native_fact_revision import replay

        return replay(printed_previous_session_price_glyph, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-warning-ratio":
        from . import printed_warning_ratio
        from .historical_native_fact_revision import replay

        return replay(printed_warning_ratio, bundle)
    if meta["rule_version"] in {"revision-projection-v1-printed-previous-session-lots",
                                "revision-projection-v1-reopened-printed-previous-session-lots"}:
        from . import printed_previous_session_lots
        from .historical_native_fact_revision import replay

        return replay(printed_previous_session_lots, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-daily-lot-comparison":
        from . import printed_daily_lot_comparison
        from .historical_native_fact_revision import replay

        return replay(printed_daily_lot_comparison, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-contract-open-interest":
        from . import printed_contract_open_interest
        from .historical_native_fact_revision import replay

        return replay(printed_contract_open_interest, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-quantity-percentage":
        from . import printed_quantity_percentage
        from .historical_native_fact_revision import replay

        return replay(printed_quantity_percentage, bundle)
    if meta["rule_version"] == "revision-projection-v1-weekly-inventory-list":
        from . import weekly_inventory_list
        from .historical_native_fact_revision import replay

        return replay(weekly_inventory_list, bundle)
    if meta["rule_version"] == "revision-projection-v1-weekly-production-breakdown":
        from . import named_period_flow
        from .historical_native_fact_revision import replay

        return replay(named_period_flow, bundle)
    if meta["rule_version"] == "revision-projection-v1-scoped-patch-admission":
        from .historical_scoped_patch_review import replay
        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-visible-page-quote-boxes":
        from .historical_view_quote_geometry import replay
        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-flat-comparison-level":
        from . import printed_flat_comparison_level
        from .historical_native_fact_revision import replay

        return replay(printed_flat_comparison_level, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-regional-profit-level":
        from . import printed_regional_profit_level
        from .historical_native_fact_revision import replay

        return replay(printed_regional_profit_level, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-percentage-intervals":
        from . import printed_percentage_intervals
        from .historical_native_fact_revision import replay

        return replay(printed_percentage_intervals, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-energy-unit-levels":
        from . import printed_energy_unit_levels
        from .historical_native_fact_revision import replay

        return replay(printed_energy_unit_levels, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-pct-rate-changes":
        from . import printed_pct_rate_changes
        from .historical_native_fact_revision import replay

        return replay(printed_pct_rate_changes, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-yoy-movement-type":
        from . import printed_yoy_movement_type
        from .historical_native_fact_revision import replay

        return replay(printed_yoy_movement_type, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-generic-quantity-comparison":
        from . import printed_generic_quantity_comparison
        from .historical_native_fact_revision import replay

        return replay(printed_generic_quantity_comparison, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-rebased-inventory-breakdown":
        from . import printed_rebased_inventory_breakdown
        from .historical_native_fact_revision import replay

        return replay(printed_rebased_inventory_breakdown, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-negative-level-tokens":
        from . import printed_negative_level_tokens
        from .historical_native_fact_revision import replay

        return replay(printed_negative_level_tokens, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-property-parallel-yoy":
        from . import printed_property_parallel_yoy
        from .historical_native_fact_revision import replay

        return replay(printed_property_parallel_yoy, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-prior-settlement-close":
        from . import printed_prior_settlement_close
        from .historical_native_fact_revision import replay

        return replay(printed_prior_settlement_close, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-numbered-contract-close":
        from . import printed_numbered_contract_close
        from .historical_native_fact_revision import replay

        return replay(printed_numbered_contract_close, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-dated-close-comparison":
        from .historical_dated_close_comparison import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-receipt-total-level":
        from . import printed_receipt_total_level
        from .historical_native_fact_revision import replay

        return replay(printed_receipt_total_level, bundle)
    if meta["rule_version"] == "revision-projection-v1-symbol-section-futures-return":
        from . import section_symbol_return
        from .historical_native_fact_revision import replay

        return replay(section_symbol_return, bundle)
    if meta["rule_version"] == "revision-projection-v1-product-section-session-return":
        from . import section_session_return
        from .historical_native_fact_revision import replay

        return replay(section_session_return, bundle)
    if meta["rule_version"] == "revision-projection-v1-quoted-futures-return":
        from . import quoted_futures_return
        from .historical_native_fact_revision import replay
        return replay(quoted_futures_return, bundle)
    if meta["rule_version"] in {"revision-projection-v1-contract-outlook-rating-row",
                               "revision-projection-v1-morning-outlook-rows", "revision-projection-v1-signed-period-rating"}:
        from .historical_contract_outlook_revision import replay_contract_outlook

        return replay_contract_outlook(bundle)
    if meta["rule_version"] == "revision-projection-v1-itg-daily-strategy-product-hold":
        from .historical_itg_daily_strategy_product_hold import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-named-supply-price-support":
        from .historical_named_supply_price_support import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v3-printed-energy-summary-product":
        from .historical_printed_energy_summary_product import replay
        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-egg-summary-repeat":
        from .historical_egg_summary_repeat import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-lithium-supply-ceiling":
        from .historical_lithium_supply_ceiling import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-calendar-spread":
        from .historical_calendar_spread import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-energy-detail-product":
        from .historical_printed_energy_detail import replay
        return replay(bundle)
    if meta["rule_version"] in {"revision-projection-v1-conditional-input-demand", "revision-projection-v2-conditional-input-demand"}:
        from .historical_conditional_input_demand import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v2-printed-outlook-logic-columns":
        from .historical_printed_outlook_logic import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-paired-risk-scope":
        from .historical_paired_risk_revision import replay_paired_risk_revisions

        return replay_paired_risk_revisions(bundle)
    if meta["rule_version"] in {"revision-projection-v1-printed-inventory-verdict",
                                 "revision-projection-v2-printed-inventory-numbered-block"}:
        from .historical_printed_inventory_verdict import replay

        return replay(bundle)
    if meta["rule_version"] in {"revision-projection-v1-printed-inventory-dated-summary",
                                "revision-projection-v2-printed-inventory-dated-summary-friday"}:
        from .historical_dated_inventory_summary import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-product-sentiment-list-scope":
        from .historical_product_sentiment_revision import replay_product_sentiment_revisions

        return replay_product_sentiment_revisions(bundle)
    if meta["rule_version"] == "revision-projection-v1-physical-driver-price-fields":
        from .historical_physical_driver_revision import replay_physical_driver_revisions
        return replay_physical_driver_revisions(bundle)
    if meta["rule_version"] == "revision-projection-v1-reported-physical-side":
        from .historical_reported_physical_side import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-market-side-attribution":
        from .historical_market_side_revision import replay_market_side_revisions
        return replay_market_side_revisions(bundle)
    if meta["rule_version"] in {"revision-projection-v1-observation-window", "revision-projection-v2-observation-window"}:
        from . import observation_window_fields
        from .historical_native_fact_revision import replay
        return replay(observation_window_fields, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-coarse-fact-date":
        from . import coarse_fact_date
        from .historical_native_fact_revision import replay
        return replay(coarse_fact_date, bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-percent-return":
        from . import printed_percent_return
        from .historical_native_fact_revision import replay
        return replay(printed_percent_return, bundle)
    if meta["rule_version"] == "revision-projection-v1-calendar-scalar":
        from .historical_calendar_scalar_revision import replay_calendar_scalars
        return replay_calendar_scalars(bundle)
    if meta["rule_version"] == "revision-projection-v1-printed-pulp-range":
        from .historical_pulp_range_revision import replay_ranges
        return replay_ranges(bundle)
    if meta["rule_version"] in {"revision-projection-v1-comparison-scope", "revision-projection-v2-comparison-scope",
                               "revision-projection-v3-comparison-scope", "revision-projection-v4-comparison-scope",
                               "revision-projection-v5-comparison-scope"}:
        from .historical_comparison_scope_revision import replay_comparison_scope
        return replay_comparison_scope(bundle)
    if meta["rule_version"] == "revision-projection-v1-spread-evidence":
        from .historical_spread_evidence_revision import replay_spread_revisions
        return replay_spread_revisions(bundle)
    if meta["rule_version"] == "revision-projection-v1-scanned-basis-forecast-field":
        from .historical_scanned_basis_revision import replay_scanned_basis_revisions
        return replay_scanned_basis_revisions(bundle)
    if meta["rule_version"] == "revision-projection-v1-quote-request-duplicate":
        from .historical_quote_claim_identity import replay_duplicate_revision

        return replay_duplicate_revision(bundle)
    if meta["rule_version"] == "revision-projection-v1-view-method-note":
        from .historical_view_method_note import replay_projection as replay_method_note

        return replay_method_note(bundle)
    if meta["rule_version"] == "revision-projection-v1-rating-legends":
        from .historical_rating_legends import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-independent-level-fields":
        from .historical_independent_level_revision import replay_independent_levels

        return replay_independent_levels(bundle)
    if meta["rule_version"] == "revision-projection-v1-comparison-grid":
        from .historical_comparison_grid_revision import replay_comparison_grid

        return replay_comparison_grid(bundle)
    if meta["rule_version"] == "revision-projection-v1-percentage-change":
        from .historical_percentage_revision import replay_percentage_revisions

        return replay_percentage_revisions(bundle)
    if meta["rule_version"] == "revision-projection-v1-partial-price-field":
        from .historical_price_field_revision import replay_price_field_revisions

        return replay_price_field_revisions(bundle)
    if meta["rule_version"] == "revision-projection-v1-basis-forecast-field":
        from .historical_basis_field_revision import replay_basis_field_revisions

        return replay_basis_field_revisions(bundle)
    if meta["rule_version"] == "revision-projection-v1-source-bound-view":
        from .historical_source_bound_view_revision import replay_view_revisions

        return replay_view_revisions(bundle)
    if meta["rule_version"] in {"revision-projection-v1-caption-body-location", "revision-projection-v1-caption-strategy-location"}:
        from .historical_caption_prose_revision import replay

        return replay(bundle)
    if meta["rule_version"] == "revision-projection-v1-product-outlook-grid":
        from .historical_product_outlook_grid import replay_grid

        return replay_grid(bundle)
    if meta["rule_version"] == "revision-projection-v1-issue-date-exclusion":
        from .historical_issue_date_facts import replay_issue_date_exclusions

        return replay_issue_date_exclusions(bundle)
    if meta["rule_version"] == "revision-projection-v1-dated-ocr-cell":
        from .historical_dated_ocr_cell_revision import replay_dated_ocr_revision

        return replay_dated_ocr_revision(bundle)
    if meta["rule_version"] == "revision-projection-v1-quarterly-fact":
        from .historical_quarterly_fact_revision import replay_quarterly_projection

        return replay_quarterly_projection(bundle)
    expected = project_revisions(meta["parent_bundle"], meta["parent_run"], meta["products"], meta["references"])
    if expected != bundle:
        raise ValueError("Revision projection does not reproduce the archived child")
    return expected
