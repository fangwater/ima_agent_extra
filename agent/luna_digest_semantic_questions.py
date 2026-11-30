"""Deterministic triggers for bounded semantic review; never factual verdicts."""

VERSION = "luna-digest-semantic-questions-v1"


def questions(candidate):
    result = []
    for claim in candidate.get("claims", []):
        if claim.get("valuation") not in (None, "unknown") and not claim.get("valuation_benchmark"):
            result.append({"claim_id": claim["id"], "field": "valuation",
                "value": claim["valuation"], "code": "valuation_basis_unstated",
                "question": "Does the original evidence support a relative valuation judgment, or only a price level/direction/support statement? An unstated benchmark is a review trigger, not proof the judgment is wrong.",
                "evidence_ids": list(claim.get("field_evidence", {}).get("valuation", [])),
                "semantic_status": "pending", "automatic_rewrite": False})
    return result
