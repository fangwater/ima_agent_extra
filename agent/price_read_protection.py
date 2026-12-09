"""Price-evidence holds applied only to analytical reads, never stored claims."""

VERSION = "price-read-evidence-hold-v2"
QUEUE_KEY = f"@{VERSION}"

UNPROVEN = "non_price_topic_cannot_assert_price_direction"
PHYSICAL_ONLY = "non_price_direction_cleared_pending_semantic_review"
PRODUCT_CONFLICT = "target_product_conflicts_with_bound_block"
PRODUCT_SENTIMENT_PENDING = "product_sentiment_list_semantic_review_pending"
OUTLOOK_ROW_PENDING = "outlook_rating_row_semantic_review_pending"
CAPTION_BODY_PENDING = "caption_body_semantic_review_pending"
QUALIFIED_PRICE_PENDING = "qualified_price_outlook_pending_review"
MARKET_SIDE_ATTRIBUTION = "market_side_attribution_pending_review"
MARKET_SIDE_PRICE_VERSION = "market-side-attribution-v1"
MARKET_SIDE_POLICY_KEY = "market_side_price_evidence_version"
DISPUTED = {
    "price_implication_contradicts_price_direction",
    "negated_direction_contradicts_quote",
}

LEGACY_HOLD_DIAGNOSTICS = frozenset({UNPROVEN, PHYSICAL_ONLY, PRODUCT_CONFLICT, *DISPUTED})
HOLD_DIAGNOSTICS = LEGACY_HOLD_DIAGNOSTICS | {
    MARKET_SIDE_ATTRIBUTION, PRODUCT_SENTIMENT_PENDING, OUTLOOK_ROW_PENDING, CAPTION_BODY_PENDING, QUALIFIED_PRICE_PENDING,
}


def market_side_price_hold(row: dict) -> bool:
    return (row.get("attribution_kind") == "cited_source"
            and MARKET_SIDE_ATTRIBUTION in (row.get("diagnostics") or ()))


def price_evidence_hold(row: dict) -> str | None:
    """Classify explicit source/field conflicts without inferring a market direction."""
    if (row.get("evidence") or {}).get("option_order"):
        return "single_option_order"
    diagnostics = set(row.get("diagnostics") or ())
    if diagnostics & DISPUTED or QUALIFIED_PRICE_PENDING in diagnostics:
        return "disputed"
    if market_side_price_hold(row):
        return "cited_market_side"
    if PHYSICAL_ONLY in diagnostics:
        return "no_price_evidence"
    if UNPROVEN in diagnostics:
        return "unproven"
    if PRODUCT_CONFLICT in diagnostics:
        return "unproven_product"
    if CAPTION_BODY_PENDING in diagnostics:
        return "caption_body_review_pending"
    if PRODUCT_SENTIMENT_PENDING in diagnostics and (
        row.get("review_status") != "verified" or diagnostics - {PRODUCT_SENTIMENT_PENDING}
    ):
        return "product_sentiment_review_pending"
    if OUTLOOK_ROW_PENDING in diagnostics and (
        row.get("review_status") != "verified" or diagnostics - {OUTLOOK_ROW_PENDING}
    ):
        return "outlook_rating_row_review_pending"
    return None
