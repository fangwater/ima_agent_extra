"""Price-evidence holds applied only to analytical reads, never stored claims."""

VERSION = "price-read-evidence-hold-v1"
QUEUE_KEY = f"@{VERSION}"

UNPROVEN = "non_price_topic_cannot_assert_price_direction"
PHYSICAL_ONLY = "non_price_direction_cleared_pending_semantic_review"
DISPUTED = {
    "price_implication_contradicts_price_direction",
    "negated_direction_contradicts_quote",
}

HOLD_DIAGNOSTICS = frozenset({UNPROVEN, PHYSICAL_ONLY, *DISPUTED})

def price_evidence_hold(row: dict) -> str | None:
    """Classify explicit source/field conflicts without inferring a market direction."""
    diagnostics = set(row.get("diagnostics") or ())
    if diagnostics & DISPUTED:
        return "disputed"
    if PHYSICAL_ONLY in diagnostics:
        return "no_price_evidence"
    if UNPROVEN in diagnostics:
        return "unproven"
    return None
