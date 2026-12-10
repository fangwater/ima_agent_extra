"""Select unresolved native driver fields before ordinary or historical review."""

from .price_read_protection import PHYSICAL_ONLY, UNPROVEN


def eligible_state(row):
    diagnostics = row.get("diagnostics")
    status = row.get("review_status")
    if status == "needs_code_repair":
        return diagnostics in ([UNPROVEN], [PHYSICAL_ONLY])
    return (status == "ready_for_review" and diagnostics == []
            and row.get("topic_slot") != "price" and row.get("price_direction") in (None, "unknown"))
