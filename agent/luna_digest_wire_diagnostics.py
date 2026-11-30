"""Collect independent wire-contract problems without editing or guessing facts."""
from collections import Counter
from datetime import date
from decimal import Decimal, InvalidOperation

VERSION = "luna-digest-wire-diagnostics-v1"
DATES = {"asof", "statistical_period_start", "statistical_period_end", "horizon_start", "horizon_end"}


def diagnose(wire):
    """Return concrete field questions; these are not semantic support verdicts."""
    issues = []
    evidence = {x["key"]: x for x in wire["evidence"]}
    mentions = {x["key"]: x for x in wire["mentions"]}
    for c in wire["claims"]:
        def issue(field, code, current, question):
            issues.append({"claim_key": c["key"], "field": field, "code": code,
                           "current": current, "question": question, "automatic_rewrite": False})
        fields = c["fields"]
        counts = Counter(f["name"] for f in fields)
        values = {f["name"]: f["value"] for f in fields if counts[f["name"]] == 1}
        for name, count in counts.items():
            if count > 1:
                issue(name, "multiple_scalar_rows", [f["value"] for f in fields if f["name"] == name],
                      "Keep one value per field. If distinct observations are mixed, inspect atomicity and preserve all supported quantities through explicit lineage.")
        for f in fields:
            name, value = f["name"], f["value"]
            if name in DATES and value is not None:
                try:
                    date.fromisoformat(value)
                except (ValueError, TypeError):
                    issue(name, "invalid_iso_date", value,
                          "This field accepts only an explicitly evidenced complete ISO date. If year/date is absent, clear this field and preserve exact period_text; do not infer from filename.")
            if name == "value" and value is not None:
                try:
                    parsed = Decimal(value)
                    if not parsed.is_finite():
                        raise InvalidOperation()
                except (InvalidOperation, TypeError, ValueError):
                    issue(name, "not_single_finite_decimal", value,
                          "A numeric scalar needs one finite decimal. Preserve the separate measurements or an explicitly typed range; do not take a midpoint or discard a measurement.")
            if not set(f["evidence_ids"]) <= set(c["evidence_ids"]):
                issue(name, "scalar_evidence_not_in_claim", f["evidence_ids"], "Bind already selected valid evidence to this claim or leave unresolved.")
        if values.get("measure_type") in {"absolute_change", "relative_change", "rate_change"} and values.get("value") is not None:
            try:
                value = Decimal(values["value"])
                if value.is_finite() and ((value > 0 and values.get("direction") == "down") or
                                          (value < 0 and values.get("direction") == "up")):
                    issue("value/direction", "signed_change_conflict", {"value": values["value"], "direction": values["direction"]},
                          "Verify the explicit original increase/decrease; signed change and direction conflict. Preserve the original raw literal. Do not change the supported fact merely to satisfy validation.")
            except (InvalidOperation, TypeError, ValueError):
                pass
        for field in ("subject_mention_ids", "metric_mention_ids", "attribution_mention_ids"):
            for mid in c[field]:
                mention = mentions.get(mid)
                if not mention:
                    issue(field, "missing_mention", mid, "Reference an existing or newly evidenced exact literal, not an invented name.")
                elif not any(mention["literal"] in evidence.get(eid, {}).get("quote", "") for eid in mention["evidence_ids"]):
                    issue(field, "mention_literal_not_in_quote", {"mention_key": mid, "literal": mention["literal"]},
                          "The shared mention cannot be edited. Add a new exact source literal and update only selected claim refs/proofs, or mark pending; preserve does not resolve this proof failure.")
        if values.get("measure_type") == "range":
            issue("measure_type", "range_relation_not_in_patch_contract", "range",
                  "This patch wire cannot express the required range relation. Keep the raw range and pending status; a null scalar or qualitative rewrite is not a complete range extraction.")
    return {"version": VERSION, "issues": issues, "semantic_support": "not_assessed", "model_calls": 0}
