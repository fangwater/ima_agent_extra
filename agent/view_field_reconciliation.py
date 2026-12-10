"""Reconcile field evidence using the policies frozen with this extraction."""
from . import fresh_character_quote_locations, historical_price_field_correction, product_outlook_grid
from .view_projection_policy import (
    BASIS_VERSIONS, CAPTION_BODY_VERSIONS, CAPTION_STRATEGY_LOCATION_VERSIONS, LIMITED_PRICE_VERSIONS, REPORTED_PHYSICAL_VERSIONS, EMOTION_LOGIC_VERSIONS,
    SIGNED_PERIOD_RATING_VERSIONS, INVENTORY_VERSIONS, INVENTORY_BLOCK_VERSIONS, SOURCE_ORDER_VERSIONS, DATED_SUMMARY_VERSIONS, FRIDAY_SUMMARY_VERSIONS, OUTLOOK_LOGIC_VERSIONS, ITG_SOURCE_VERSIONS, ITG_PRODUCT_HOLD_VERSIONS, CONDITIONAL_INPUT_VERSIONS, INPUT_PRICE_LABEL_VERSIONS, PRINTED_ENERGY_VERSIONS,
    EMOTION_SUPPLEMENT_VERSIONS, CONDITIONAL_SUPPLY_VERSIONS, SCANNED_DAILY_COMMENT_VERSIONS, REPEATED_PRODUCT_RISK_VERSIONS,
    PRINTED_ENERGY_SUMMARY_VERSIONS, WEEKEND_SUPPLY_VERSIONS, NAMED_SUPPLY_SUPPORT_VERSIONS, CALENDAR_SPREAD_VERSIONS, LITHIUM_SUPPLY_CEILING_VERSION, NATIVE_DRIVER_VERSIONS, NATIVE_COVERAGE_VERSION, NATIVE_FAMILIES_VERSION, NATIVE_RELATIONS_VERSION,
    CONTRACT_OUTLOOK_VERSIONS, MARKET_SIDE_VERSIONS, MORNING_OUTLOOK_VERSIONS, SIDE_LABEL_RISK_ATTRIBUTION_VERSIONS, POSITION_OUTLOOK_GRID_VERSIONS, PUBLISHER_CREDIT_VERSIONS,
    PAIRED_RISK_VERSIONS, PHYSICAL_DRIVER_VERSIONS,
    PRODUCT_SENTIMENT_VERSIONS, SPREAD_VERSIONS, VOLATILITY_RISK_VERSIONS,
)


def reconcile_initial_views(rows, pages, pdf, digest, products, guard, *, run_review, section_version=None, route=None):
    options = {"report_products": products, "view_guard_version": guard}
    if section_version in PHYSICAL_DRIVER_VERSIONS:
        from .physical_driver_price_fields import reconcile_initial_views as reconcile_physical_drivers

        rows = reconcile_physical_drivers(rows, pages, pdf, digest, products)
    rows = historical_price_field_correction.reconcile_initial_views(rows, pages, pdf, digest, options)
    revised = product_outlook_grid.reconcile_initial_views(rows, pages, pdf, digest, options)
    if not run_review:
        for before, row in zip(rows, revised, strict=True):
            if row is not before:
                row.update(review_status="review_required", review_reason="product_outlook_grid_awaiting_independent_review")
    revised = fresh_character_quote_locations.reconcile_initial_views(revised, pages, pdf, digest, options)
    if section_version in BASIS_VERSIONS:
        from .basis_forecast_reconciliation import reconcile_basis_fields
        revised = reconcile_basis_fields(revised, pages, pdf, digest)
    if section_version in SPREAD_VERSIONS:
        from .scanned_basis_reconciliation import PREPARED_REF_KEY, reconcile_scanned_basis
        from .spread_evidence_projection import reconcile_spread_fields

        revised = reconcile_spread_fields(revised, pages, pdf, digest, options)
        if route:
            revised = reconcile_scanned_basis(revised, pages, pdf, digest, route, route.get(PREPARED_REF_KEY))
    if section_version in MARKET_SIDE_VERSIONS:
        from .market_side_attribution import reconcile_market_side_views

        revised = reconcile_market_side_views(revised, pages, pdf, digest)
    if section_version in PRODUCT_SENTIMENT_VERSIONS:
        from .product_sentiment_list_scope import reconcile_initial_views as reconcile_sentiment_lists

        revised = reconcile_sentiment_lists(revised, pages, pdf, digest, run_review=run_review)
    if section_version in CONTRACT_OUTLOOK_VERSIONS:
        from .contract_outlook_grid import reconcile_initial_views as reconcile_contract_outlooks

        revised = reconcile_contract_outlooks(revised, pages, pdf, digest, run_review=run_review)
    if section_version in PAIRED_RISK_VERSIONS:
        from .paired_risk_scope import reconcile_initial_views as reconcile_paired_risks

        revised = reconcile_paired_risks(revised, pages, pdf, digest)
    if section_version in MORNING_OUTLOOK_VERSIONS:
        from .morning_outlook_rows import reconcile_initial_views as reconcile_morning_outlooks

        revised = reconcile_morning_outlooks(revised, pages, pdf, digest, run_review=run_review)
    if section_version in CAPTION_BODY_VERSIONS:
        from .caption_prose_binding import reconcile_initial_views as reconcile_caption_body

        revised = reconcile_caption_body(revised,pages,pdf,digest)
    if section_version in CAPTION_STRATEGY_LOCATION_VERSIONS:
        from .caption_strategy_location import reconcile as reconcile_caption_strategy

        revised = reconcile_caption_strategy(revised, pages, pdf, digest)
    if section_version in LIMITED_PRICE_VERSIONS:
        from .limited_price_projection import reconcile_initial_views as reconcile_price_limits

        revised = reconcile_price_limits(revised, pages, pdf, digest)
    if section_version in REPORTED_PHYSICAL_VERSIONS and route:
        from .reported_physical_side import reconcile

        selected = {task["page_number"] for task in route["page_tasks"]}
        selected.difference_update(page["page_number"] for page in route.get("skipped_pages", ()))
        active_pages = {n: pages[n] for n in selected if n in pages}
        revised = reconcile(revised, active_pages, pdf, digest)
        if section_version in EMOTION_LOGIC_VERSIONS:
            from . import emotion_logic_scope, numbered_risk_product_scope

            revised = emotion_logic_scope.reconcile(revised, active_pages, pdf, digest, products)
            revised = numbered_risk_product_scope.reconcile(
                revised, active_pages, pdf, digest, selected, run_review=run_review
            )
        if section_version in EMOTION_SUPPLEMENT_VERSIONS:
            from .emotion_logic_scope_supplement import reconcile as reconcile_cleared_contract

            revised = reconcile_cleared_contract(revised, active_pages, pdf, digest, products)
        if section_version in CONDITIONAL_SUPPLY_VERSIONS:
            from . import conditional_supply_scope, side_label_risk_scope

            revised = conditional_supply_scope.reconcile(revised, active_pages, pdf, digest,
                                                         allow_weekend=section_version in WEEKEND_SUPPLY_VERSIONS)
            revised = side_label_risk_scope.reconcile(revised, active_pages, pdf, digest, selected, run_review=run_review)
        if section_version in SCANNED_DAILY_COMMENT_VERSIONS:
            from .scanned_daily_comment_scope import reconcile as reconcile_daily_comments

            revised = reconcile_daily_comments(revised, active_pages, pdf, digest, route, run_review=run_review)
        if section_version in REPEATED_PRODUCT_RISK_VERSIONS:
            from .repeated_product_risk_row import reconcile as reconcile_repeated_risk

            revised = reconcile_repeated_risk(revised, active_pages, pdf, digest, selected, run_review=run_review)
        if section_version in SIDE_LABEL_RISK_ATTRIBUTION_VERSIONS:
            from .side_label_risk_attribution import reconcile as reconcile_report_attribution

            declaration_only = {task["page_number"] for task in route.get("skipped_pages", ())
                                if task["reason"] == "disclaimer_or_legal_boilerplate"}
            revised = reconcile_report_attribution(revised, active_pages, pdf, digest, selected, declaration_only)
        if section_version in POSITION_OUTLOOK_GRID_VERSIONS:
            from .position_outlook_grid import reconcile as reconcile_position_outlook

            revised = reconcile_position_outlook(revised, active_pages, pdf, digest, route)
        if section_version in PUBLISHER_CREDIT_VERSIONS:
            from .publisher_credit_risk import reconcile as separate_publisher_credit

            revised = separate_publisher_credit(revised, active_pages, pdf, digest, selected, run_review=run_review)
        if section_version in VOLATILITY_RISK_VERSIONS:
            from .ruled_two_sided_volatility_risk import reconcile as reconcile_volatility_risk

            revised = reconcile_volatility_risk(revised, active_pages, pdf, digest, selected, run_review=run_review)
        if section_version in SIGNED_PERIOD_RATING_VERSIONS:
            from .signed_period_rating import reconcile as reconcile_signed_ratings

            revised = reconcile_signed_ratings(revised, active_pages, pdf, digest, route)
        if section_version in INVENTORY_VERSIONS:
            from .printed_inventory_verdict import reconcile as reconcile_inventory

            revised = reconcile_inventory(revised, active_pages, pdf, digest, route)
            if section_version in INVENTORY_BLOCK_VERSIONS:
                revised = reconcile_inventory(revised, active_pages, pdf, digest, route, block_layout=True)
        if section_version in DATED_SUMMARY_VERSIONS:
            from .dated_inventory_summary import reconcile as reconcile_dated_inventory

            revised = reconcile_dated_inventory(revised, active_pages, pdf, digest, route,
                                                allow_friday=section_version in FRIDAY_SUMMARY_VERSIONS)
        if section_version in SOURCE_ORDER_VERSIONS:
            from . import printed_single_option_contract, scanned_regional_supply

            revised = scanned_regional_supply.reconcile(revised, active_pages, pdf, digest, route)
            revised = printed_single_option_contract.reconcile_initial(revised, active_pages, pdf, digest)
        if section_version in OUTLOOK_LOGIC_VERSIONS:
            from .printed_outlook_logic import reconcile as reconcile_outlook_logic

            revised = reconcile_outlook_logic(revised, active_pages, pdf, digest, route)
        if section_version in ITG_SOURCE_VERSIONS:
            from .itg_daily_strategy_ordinary import reconcile_prepared

            revised = reconcile_prepared(
                revised, active_pages, pdf, digest, route,
                hold_products=section_version in ITG_PRODUCT_HOLD_VERSIONS,
            )
        if section_version in CONDITIONAL_INPUT_VERSIONS:
            from .conditional_input_projection import reconcile as reconcile_conditional_demand

            revised = reconcile_conditional_demand(revised, active_pages, pdf, digest, route,
                                                   price_labels=section_version in INPUT_PRICE_LABEL_VERSIONS)
        if section_version in PRINTED_ENERGY_VERSIONS:
            from .printed_energy_detail import reconcile as reconcile_energy_detail

            revised = reconcile_energy_detail(revised, active_pages, pdf, digest, route)
        if section_version in PRINTED_ENERGY_SUMMARY_VERSIONS:
            from .printed_energy_summary_ordinary import reconcile as reconcile_energy_summary

            revised = reconcile_energy_summary(revised, active_pages, pdf, digest)
        if section_version in NAMED_SUPPLY_SUPPORT_VERSIONS:
            from .named_supply_price_support_ordinary import reconcile as reconcile_named_support

            revised = reconcile_named_support(revised, active_pages, pdf, digest, active_pages=selected)
        if section_version in CALENDAR_SPREAD_VERSIONS:
            from .printed_calendar_spread import reconcile as reconcile_calendar_spreads

            revised = reconcile_calendar_spreads(revised, active_pages, pdf, digest, route)
        if section_version in NATIVE_DRIVER_VERSIONS:
            from .native_driver_projection import reconcile as reconcile_native_drivers

            revised = reconcile_native_drivers(revised, active_pages, pdf, digest, products)
        if section_version in (NATIVE_COVERAGE_VERSION, NATIVE_FAMILIES_VERSION, NATIVE_RELATIONS_VERSION):
            from .native_driver_coverage import reconcile as reconcile_native_coverage

            revised = reconcile_native_coverage(revised, active_pages, pdf, digest, products)
        if section_version in (NATIVE_FAMILIES_VERSION, NATIVE_RELATIONS_VERSION):
            from .native_driver_families import reconcile as reconcile_native_families

            revised = reconcile_native_families(revised, active_pages, pdf, digest, products)
        if section_version == NATIVE_RELATIONS_VERSION:
            from .native_driver_relations import reconcile as reconcile_native_relations

            revised = reconcile_native_relations(revised, active_pages, pdf, digest, products)
        if section_version == LITHIUM_SUPPLY_CEILING_VERSION:
            from .printed_lithium_supply_ceiling_ordinary import reconcile as reconcile_lithium_ceiling

            revised = reconcile_lithium_ceiling(revised, active_pages, pdf, digest, selected)
    return revised
