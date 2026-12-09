"""Verify a signed change calculated from two separately anchored printed inventory levels."""
from dataclasses import dataclass
from decimal import Decimal, localcontext
import re

from .luna_digest_v2_router import normalize_binding_text

_NUMBER = r"[0-9]+(?:\.[0-9]+)?"
_ENDPOINTS = re.compile(rf"由(?P<start>{_NUMBER})(?P<unit>万吨|吨)(?P<move>增加|减少|上升|下降|增|减|升|降)至"
                        rf"(?P<end>{_NUMBER})(?P=unit)")


@dataclass(frozen=True)
class VerifiedInventoryEndpoints:
    pdf_sha256: str
    page_number: int
    fields: dict
    source: dict


def supports_calculated_value(row, evidence, binding, digest, page_number):
    """Check the full decimal carrier after the host has proved its page, subject, and dates."""
    if (not isinstance(binding, VerifiedInventoryEndpoints) or binding.pdf_sha256 != digest
            or binding.page_number != page_number or binding.fields != row):
        return False
    source = binding.source
    if (not isinstance(source, dict) or not evidence or source.get("archived_evidence") != evidence
            or source.get("page_number") != evidence.get("page_number")
            or row.get("measure_type") != "absolute_change" or row.get("kind") != "derived"
            or row.get("raw_value_text") != source.get("raw_endpoint_text")):
        return False
    raw = normalize_binding_text(row.get("raw_value_text") or "")
    parsed = _ENDPOINTS.fullmatch(raw)
    if not parsed or parsed["unit"] != row.get("unit"):
        return False
    if any(normalize_binding_text(txt or "").count(raw) != 1 for txt in (row.get("quote"), evidence.get("matched_text"))):
        return False
    for field in ("start", "end"):
        cell = source.get(field)
        if (not isinstance(cell, dict) or cell.get("printed_amount") != parsed[field]
                or cell.get("value") != str(Decimal(parsed[field])) or cell.get("unit") != parsed["unit"]
                or not cell.get("anchor") or not cell.get("date")
                or normalize_binding_text(cell["anchor"].get("text") or "") != parsed[field] + parsed["unit"]):
            return False
    start, end = Decimal(parsed["start"]), Decimal(parsed["end"])
    with localcontext() as ctx:
        ctx.prec = len(parsed["start"]) + len(parsed["end"]) + 2
        delta = end - start
    value = str(row.get("value"))
    if (not re.fullmatch(r"-?" + _NUMBER, value) or delta == 0 or Decimal(value) != delta
            or (delta > 0) != (parsed["move"] in {"增加", "上升", "增", "升"})):
        return False
    calc = source.get("calculation")
    return (isinstance(calc, dict) and calc.get("operation") == "end_minus_start" and calc.get("printed") is False
            and calc.get("unit") == row["unit"] and re.fullmatch(r"-?" + _NUMBER, str(calc.get("value"))) is not None
            and Decimal(str(calc["value"])) == delta)
