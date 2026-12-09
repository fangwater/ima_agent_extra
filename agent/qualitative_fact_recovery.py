"""Keep a verbatim observed market state without converting its wording into a quantity."""
import re

from .fact_claim_recovery import _bound_sentence, _text


def recover(row, evidence, page, diagnostics):
    quote, sentence = _bound_sentence(row, evidence, page)
    statement = _text(row.get("statement")).rstrip("。")
    subject = _text(row.get("subject"))
    period = _text(row.get("period_text"))
    if (not subject or quote != statement or not quote or row.get("kind") != "observed"
            or row.get("comparison_kind") not in {None, "unknown"} or row.get("comparison_basis_text")
            or (period and not quote.startswith(period))
            or not sentence.rstrip("。").endswith(quote)
            or re.search(r"若|预计|可能|未能|并未|没有|不再", sentence)):
        return {}
    body = quote.removeprefix(period)
    if not body.startswith(subject):
        return {}
    predicate = body[len(subject):]
    if (set(diagnostics) == {"range_requires_bound_endpoints"}
            and row.get("measure_type") == "range" and row.get("metric_category") == "price"
            and row.get("value") is None and not row.get("unit")
            and _text(row.get("raw_value_text")) == predicate
            and re.fullmatch(r"(?:窄幅|宽幅|小幅|区间)?震荡", predicate)):
        return {"measure_type": "qualitative_state"}
    if (set(diagnostics) <= {"duration_extremum_not_metric_level", "qualitative_state_cannot_have_scalar_value"}
            and row.get("measure_type") in {"level", "qualitative_state"}
            and _text(row.get("metric")) == subject):
        match = re.fullmatch(r"创(?:近)?(\d+)(个月|月|年|周|日)(?:以?来)?新[高低]", predicate)
        if (match and str(row.get("value")) == match[1] == _text(row.get("raw_value_text"))
                and row.get("unit") == match[2]):
            return {"measure_type": "qualitative_state", "value": None, "unit": None,
                    "raw_value_text": predicate}
    return {}
