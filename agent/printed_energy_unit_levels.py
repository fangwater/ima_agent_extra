"""Split a printed engineering unit from the level's scalar field."""

import re

from .bound_interval_claim import _window
from .fact_claim_recovery import _source_entity, _supported_date, _supported_source
from .historical_fact_fields import _number
from .historical_percentage_change import text
from .historical_native_fact_revision import native_source_crops
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .verbatim_fact_fields import _metadata_anchors

VERSION = "printed-energy-unit-levels-v1"
REVISION = "revision-projection-v1-printed-energy-unit-levels"
DIAGNOSTIC = "raw_value_text_ambiguous_number"
PROOF_KEY = "printed_energy_unit_level_proof"
REVIEW_REASON = "printed_energy_unit_level_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "printed_energy_unit_level_reprojection_differs"
UNPROVED = "printed_energy_unit_owner_or_exact_amount_unproved"
DERIVED_NULL_FIELDS = ()
REQUIRE_ORIGINAL_EXTRACTION = REQUIRE_DIAGNOSTIC_FREE = KEEP_ROW_PROOF = NEEDS_REPORT_PAGES = True

_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{1,6})?"
_METRICS = r"(?:累计)?装车量|(?:累计)?招标容量|产量|发电量"
_CLAUSE = re.compile(r"[。;!?•●▪➢]")
_BATTERY_SOURCE = "中国汽车动力电池产业创新联盟"
_BATTERY_EDITION = re.compile(rf"{_BATTERY_SOURCE}发布(?P<period>20\d{{2}}年\d{{1,2}}月)动力电池月度信息")
_MONTH_BEGIN = re.compile(r"^,装车量方面:(?P<month>\d{1,2}月),国内动力电池装车量")
_CUMULATIVE = re.compile(r"(?<![\d])\d{1,2}[-—至]\d{1,2}月|累计装车量")
_QUALIFIED = re.compile(r"预计|预测|预期|估计|假设|若|如果|或将|约|近|左右|上下|超过|不足|至少|"
                        r"以上|以下|并未|尚未|计划|拟|规划|高于|低于|分别|依次")


def _scalar(row):
    unit = text(row.get("unit"))
    if unit != "GWh":
        return None
    raw = text(row.get("raw_value_text"))
    hit = re.fullmatch(rf"(?P<amount>{_NUM}){unit}", raw)
    return hit["amount"] if hit and _number(hit["amount"]) == _number(row.get("value")) else None


def plausible(row):
    return bool(row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
                and row.get("kind") == "observed" and row.get("measure_type") == "level"
                and row.get("comparison_kind") in {None, "unknown"} and not row.get("comparison_basis_text")
                and _scalar(row) and re.search(_METRICS, text(row.get("metric")))
                and (row.get("evidence") or {}).get("source_kind") in {"native_block", "native_adjacent_blocks"})


def _qualify(row, quote, statement, prefix):
    unit = row["unit"]
    amount = _scalar(row)
    if not amount:
        return None
    token = re.escape(amount) + unit
    pattern = rf"(?P<label>{_METRICS})(?:水平|规模)?(?:为|达|共计|达到)?{token}(?=$|[,。;!?])"
    q = list(re.finditer(pattern, quote))
    s = list(re.finditer(pattern, statement))
    if len(q) != 1 or len(s) != 1 or q[0]["label"] != s[0]["label"]:
        return None
    if (q[0]["label"] not in text(row["metric"])
            or _QUALIFIED.search(prefix + quote[:q[0].end()])
            or _QUALIFIED.search(statement[:s[0].end()])):
        return None
    return q[0], amount


def _battery_scope(row, normalized, quote):
    if (row["unit"] != "GWh" or row.get("source_role") != "data_producer" or row.get("source_name") != _BATTERY_SOURCE
            or row.get("asof") or text(row.get("subject")) not in {
                "国内动力电池装车量", "三元电池装车量", "磷酸铁锂电池装车量",
            } or normalized.count(quote) != 1):
        return None
    previous = normalized[:normalized.index(quote) + len(quote)]
    headers = list(_BATTERY_EDITION.finditer(previous))
    if len(headers) != 1:
        return None
    header, = headers
    body = previous[header.end():]
    month = _MONTH_BEGIN.search(body)
    period = text(row.get("period_text"))
    if (not month or month["month"] != header["period"][5:] or period not in {header["period"], month["month"]}
            or _CUMULATIVE.search(body) or _QUALIFIED.search(body)):
        return None
    return header[0]


def _literal(matched, normalized, snippet):
    if not snippet or normalized.count(snippet) != 1:
        return None
    first = normalized.index(snippet)
    offsets = [i for i, char in enumerate(matched) for _ in text(char)]
    return matched[offsets[first]:offsets[first + len(snippet) - 1] + 1]


def proof(row, page, physical, digest, prepared_ref=None, *, pages=None):
    if not plausible(row) or prepared_ref is not None or physical.rotation or row["page_number"] != physical.number + 1:
        return None
    evidence = row["evidence"]
    if bind_quote_to_page(row["quote"], page, allow_elision=False) != evidence:
        return None
    matched = evidence["matched_text"]
    normalized = text(matched)
    found = _window(row, evidence, page)
    if not found:
        return None
    quote, before, _ = map(text, found)
    prefix = _CLAUSE.split(before)[-1]
    candidate = _qualify(row, quote, text(row.get("statement")).rstrip("。"), prefix)
    if not candidate:
        return None
    printed, amount = candidate
    scoped = prefix + quote[:printed.end()]
    source = prefix + quote[:printed.start()]
    battery = _battery_scope(row, normalized, quote)
    if (not _source_entity(row, evidence, scoped, scoped)
            or not _supported_date(row, page, pages, source, scoped)
            or not battery and not _supported_source(row, page, pages, source)):
        return None
    period = text(row.get("period_text"))
    if period and period not in scoped and not battery:
        return None
    literal = _literal(matched, normalized, scoped)
    if not literal:
        return None
    if bind_quote_to_page(literal, page, allow_elision=False) != evidence:
        return None
    anchors = _metadata_anchors(row, page, pages, source)
    if anchors is None or anchors and not native_source_crops(physical.parent, {
        "source_span": literal, "evidence": evidence, "metadata_anchors": anchors,
    }, pages):
        return None
    battery_proof = None
    if battery:
        source_header = _literal(matched, normalized, battery)
        source_evidence = bind_quote_to_page(source_header, page, allow_elision=False) if source_header else None
        source_lines = native_literal_lines(physical, source_evidence, source_header) if source_evidence == evidence else None
        if not source_lines or not all(native_line_visibility(physical, source_lines)):
            return None
        battery_proof = {"literal": source_header, "native_lines": source_lines}
    native = native_literal_lines(physical, evidence, literal)
    if not native:
        return None
    mask = None
    if not all(native_line_visibility(physical, native)):
        mask = watermarked_native_line_proof(physical, native)
        if not mask:
            return None
    return {"rule_version": VERSION, "pdf_sha256": digest, "fields": {"raw_value_text": amount},
            "printed_literal": literal, "printed_metric": printed["label"],
            "printed_unit": row["unit"], "old_raw_value_text": row["raw_value_text"],
            "evidence": evidence, "source_period_header": battery_proof, "native_lines": native, "watermark_proof": mask, "metadata_anchors": anchors}
