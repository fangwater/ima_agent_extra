"""Version markers shared by extraction, replay and the versioned job queue."""

QUARTERLY_COMPARISON = "quarterly-fact-comparison-v1"
PAGE_TEXT_EVIDENCE = "fresh-page-text-evidence-v1"
ISSUE_DATE_FACTS = "historical-issue-date-facts-v1"
TWO_FACT_GUARD_SUFFIX = f"+{QUARTERLY_COMPARISON}+{PAGE_TEXT_EVIDENCE}"
PERCENTAGE_CHANGE = "historical-percentage-change-v1"
THREE_FACT_GUARD_SUFFIX = f"{TWO_FACT_GUARD_SUFFIX}+{ISSUE_DATE_FACTS}"
DATED_OCR_CELLS = "historical-dated-ocr-cells-v1"
FOUR_FACT_GUARD_SUFFIX = f"{THREE_FACT_GUARD_SUFFIX}+{PERCENTAGE_CHANGE}"
FIVE_FACT_GUARD_SUFFIX = f"{FOUR_FACT_GUARD_SUFFIX}+{DATED_OCR_CELLS}"
STRUCTURE_V1 = "source-structure-facts-v1"
STRUCTURE_V2 = "source-structure-facts-v2"
STRUCTURE_V3 = "source-structure-facts-v3"
STRUCTURE_V4 = "source-structure-facts-v4"
STRUCTURE_V5 = "source-structure-facts-v5"
STRUCTURE_V6 = "source-structure-facts-v6"
STRUCTURE_V7 = "source-structure-facts-v7"
STRUCTURE_V8 = "source-structure-facts-v8"
STRUCTURE_V9 = "source-structure-facts-v9"
STRUCTURE_V10 = "source-structure-facts-v10"
STRUCTURE_V11 = "source-structure-facts-v11"
STRUCTURE_V12 = "source-structure-facts-v12"
STRUCTURE_V13 = "source-structure-facts-v13"
STRUCTURE_V14 = "source-structure-facts-v14"
STRUCTURE_V15 = "source-structure-facts-v15"
STRUCTURE_V16 = "source-structure-facts-v16"
STRUCTURE_V17 = "source-structure-facts-v17"
STRUCTURE_V18 = "source-structure-facts-v18"
STRUCTURE_V19 = "source-structure-facts-v19"
STRUCTURE_V20 = "source-structure-facts-v20"
STRUCTURE_V21 = "source-structure-facts-v21"
STRUCTURE_V22 = "source-structure-facts-v22"
STRUCTURE_V23 = "source-structure-facts-v23"
STRUCTURE_V24 = "source-structure-facts-v24"
STRUCTURE_V25 = "source-structure-facts-v25"
STRUCTURE_V26 = "source-structure-facts-v26"
STRUCTURE_V27 = "source-structure-facts-v27"
STRUCTURE_V28 = "source-structure-facts-v28"
STRUCTURE_V29 = "source-structure-facts-v29"
STRUCTURE_V30 = "source-structure-facts-v30"
STRUCTURE_V31 = "source-structure-facts-v31"
STRUCTURE_V32 = "source-structure-facts-v32"
STRUCTURE_V33 = "source-structure-facts-v33"
OPTION_REFERENCE_VERSIONS = (STRUCTURE_V18, STRUCTURE_V19, STRUCTURE_V20, STRUCTURE_V21, STRUCTURE_V22, STRUCTURE_V23, STRUCTURE_V24, STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33)
ALUMINUM_SERIES_STRUCTURE_VERSIONS = (STRUCTURE_V21, STRUCTURE_V22, STRUCTURE_V23, STRUCTURE_V24, STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33)
SOURCE_STRUCTURE = STRUCTURE_V32
STRUCTURE_VERSIONS = (STRUCTURE_V1, STRUCTURE_V2, STRUCTURE_V3, STRUCTURE_V4, STRUCTURE_V5, STRUCTURE_V6,
                      STRUCTURE_V7, STRUCTURE_V8, STRUCTURE_V9, STRUCTURE_V10, STRUCTURE_V11, STRUCTURE_V12,
                      STRUCTURE_V13, STRUCTURE_V14, STRUCTURE_V15, STRUCTURE_V16, STRUCTURE_V17, *OPTION_REFERENCE_VERSIONS)
SIX_FACT_GUARD_SUFFIX = f"{FIVE_FACT_GUARD_SUFFIX}+{STRUCTURE_V1}"
SEVEN_FACT_GUARD_SUFFIX = f"{FIVE_FACT_GUARD_SUFFIX}+{STRUCTURE_V2}"
EIGHT_FACT_GUARD_SUFFIX = f"{FIVE_FACT_GUARD_SUFFIX}+{STRUCTURE_V3}"
NINE_FACT_GUARD_SUFFIX = f"{FIVE_FACT_GUARD_SUFFIX}+{STRUCTURE_V4}"
TEN_FACT_GUARD_SUFFIX = f"{FIVE_FACT_GUARD_SUFFIX}+{STRUCTURE_V5}"
ELEVEN_FACT_GUARD_SUFFIX = f"{FIVE_FACT_GUARD_SUFFIX}+{STRUCTURE_V6}"
STRUCTURE_KEY = "source_structure_fact_version"
FACT_VERSION_SUFFIX = f"{FIVE_FACT_GUARD_SUFFIX}+{SOURCE_STRUCTURE}"


def apply_source_structure(facts, pages, pdf, digest, products, version, *, scanned_return_prepared_ref=None, visual_tasks=None,
                           option_reference_prepared_ref=None, dated_close_prepared_ref=None):
    from .historical_comparison_structure import reconcile_initial_facts
    from .rating_legend_facts import exclude_legends

    facts, legends = exclude_legends(facts, pages, pdf, digest, initial=True)
    facts = reconcile_initial_facts(facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[1:]:
        from .historical_independent_level_fields import reconcile_initial_facts as reconcile_levels
        facts = reconcile_levels(facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[2:]:
        from .historical_comparison_scope_revision import reconcile_comparison_scope
        from .printed_pulp_quotes import reconcile as reconcile_ranges

        facts = reconcile_ranges(facts, pages, pdf, digest, products)
        facts = reconcile_comparison_scope(facts, pages, pdf, digest)
    if version in STRUCTURE_VERSIONS[3:]:
        from .historical_calendar_scalar_revision import reconcile_calendar_scalars

        facts = reconcile_calendar_scalars(facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[4:]:
        from . import observation_window_fields
        from .historical_native_fact_revision import reconcile
        facts = reconcile(observation_window_fields, facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[5:]:
        from . import coarse_fact_date
        from .historical_native_fact_revision import reconcile
        facts = reconcile(coarse_fact_date, facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[6:]:
        from . import printed_percent_return
        facts = reconcile(printed_percent_return, facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[7:]:
        from . import quoted_futures_return
        facts = reconcile(quoted_futures_return, facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[8:]:
        from .paired_comparison_columns import reconcile as reconcile_panels
        facts = reconcile_panels(facts, pages, pdf, digest)
    if version in STRUCTURE_VERSIONS[9:]:
        facts = reconcile_panels(facts, pages, pdf, digest, sign_only=True)
    if version in STRUCTURE_VERSIONS[10:]:
        from . import printed_operating_rate_level, scanned_futures_return

        facts = reconcile(printed_operating_rate_level, facts, pages, pdf, digest, products)
        facts = reconcile(scanned_futures_return, facts, pages, pdf, digest, products,
                          prepared_ref=scanned_return_prepared_ref)
    if version in STRUCTURE_VERSIONS[STRUCTURE_VERSIONS.index(STRUCTURE_V12):]:
        from . import named_period_flow

        facts = reconcile(named_period_flow, facts, pages, pdf, digest, products)
    if version in STRUCTURE_VERSIONS[STRUCTURE_VERSIONS.index(STRUCTURE_V13):]:
        from . import printed_futures_observation_window

        facts = reconcile(printed_futures_observation_window, facts, pages, pdf, digest, products, fresh=True)
    if version in (STRUCTURE_V14, STRUCTURE_V15, STRUCTURE_V16, STRUCTURE_V17, *OPTION_REFERENCE_VERSIONS):
        from . import weekly_inventory_list

        facts = reconcile(weekly_inventory_list, facts, pages, pdf, digest, products, fresh=True)
    if version in (STRUCTURE_V15, STRUCTURE_V16, STRUCTURE_V17, *OPTION_REFERENCE_VERSIONS):
        from . import printed_quantity_percentage

        facts = reconcile(printed_quantity_percentage, facts, pages, pdf, digest, products)
    if version in (STRUCTURE_V16, STRUCTURE_V17, *OPTION_REFERENCE_VERSIONS):
        from . import printed_contract_open_interest

        facts = reconcile(printed_contract_open_interest, facts, pages, pdf, digest, products, fresh=True)
        facts = printed_contract_open_interest.hold_unsigned_changes(facts, pages, pdf, digest)
    if version in (STRUCTURE_V17, *OPTION_REFERENCE_VERSIONS):
        from .printed_price_change_panel import reconcile as reconcile_price_panel

        facts = reconcile_price_panel(facts, pages, pdf, digest, visual_tasks)
    if version in OPTION_REFERENCE_VERSIONS:
        from . import option_volatility_state

        facts = reconcile(option_volatility_state, facts, pages, pdf, digest, products,
                          prepared_ref=option_reference_prepared_ref, fresh=True)
        if version in (STRUCTURE_V19, STRUCTURE_V20, STRUCTURE_V21, STRUCTURE_V22, STRUCTURE_V23, STRUCTURE_V24, STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
            from . import named_option_volatility_state

            facts = reconcile(named_option_volatility_state, facts, pages, pdf, digest, products,
                              prepared_ref=option_reference_prepared_ref, fresh=True)
            facts = named_option_volatility_state.hold_unproved(facts)
        facts = option_volatility_state.hold_unproved(facts)
    if version in (STRUCTURE_V20, STRUCTURE_V21, STRUCTURE_V22, STRUCTURE_V23, STRUCTURE_V24, STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import regional_inventory_delta

        facts = reconcile(regional_inventory_delta, facts, pages, pdf, digest, products)
    if version in ALUMINUM_SERIES_STRUCTURE_VERSIONS:
        from .aluminum_inventory_series_scope import reconcile_normalization

        facts = reconcile_normalization(facts, pages, pdf, digest)
    if version in (STRUCTURE_V22, STRUCTURE_V23, STRUCTURE_V24, STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_warning_ratio

        facts = reconcile(printed_warning_ratio, facts, pages, pdf, digest, products)
    if version in (STRUCTURE_V23, STRUCTURE_V24, STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_previous_session_lots

        facts = reconcile(printed_previous_session_lots, facts, pages, pdf, digest, products,
                          prepared_ref=option_reference_prepared_ref, fresh=True)
    if version in (STRUCTURE_V24, STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_previous_session_lot_levels

        facts = reconcile(printed_previous_session_lot_levels, facts, pages, pdf, digest, products,
                          prepared_ref=option_reference_prepared_ref, fresh=True)
    if version in (STRUCTURE_V25, STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_previous_session_prices

        facts = reconcile(printed_previous_session_prices, facts, pages, pdf, digest, products,
                          prepared_ref=option_reference_prepared_ref, fresh=True)
    if version in (STRUCTURE_V26, STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_previous_session_price_glyph

        facts = reconcile(printed_previous_session_price_glyph, facts, pages, pdf, digest, products,
                          prepared_ref=option_reference_prepared_ref, fresh=True)
    if version in (STRUCTURE_V27, STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import section_session_return

        facts = reconcile(section_session_return, facts, pages, pdf, digest, products)
    if version in (STRUCTURE_V28, STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_flat_comparison_level

        facts = reconcile(printed_flat_comparison_level, facts, pages, pdf, digest, products)
    if version in (STRUCTURE_V29, STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import section_symbol_return

        facts = reconcile(section_symbol_return, facts, pages, pdf, digest, products)
    if version in (STRUCTURE_V30, STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_regional_profit_level

        facts = reconcile(printed_regional_profit_level, facts, pages, pdf, digest, products)
    if version in (STRUCTURE_V31, STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_receipt_total_level

        facts = reconcile(printed_receipt_total_level, facts, pages, pdf, digest, products)
    if version in (STRUCTURE_V32, STRUCTURE_V33):
        from . import printed_dated_close_comparison

        facts = printed_dated_close_comparison.reconcile_initial(
            facts, pages, pdf, digest, products, prepared_ref=dated_close_prepared_ref,
        )
    if version == STRUCTURE_V33:
        from . import printed_comparison_close_review

        facts = printed_comparison_close_review.reconcile_initial(facts, pages, pdf, digest, products)
    return facts, legends
