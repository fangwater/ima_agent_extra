"""Rebind a clipped futures return to its dated close and explicitly printed basis."""

from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256 as hash_bytes
import re

import pymupdf

from .aluminum_inventory_series_scope import ocr_quote_proof
from .bound_interval_claim import _literal_span, _window
from .claim_review import FIELDS
from .historical_independent_level_fields import _normalized_span
from .historical_percentage_change import decimal, text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref

VERSION = "printed-dated-close-comparison-v1"
DIAGNOSTIC = "comparison_basis_text_not_in_bound_evidence"
PROOF_KEY = "printed_dated_close_comparison_proof"
REVIEW_REASON = "printed_dated_close_comparison_awaiting_independent_review"
REFERENCE_KEY = "printed_dated_close_comparison_prepared_ref"

_NUMBER = r"(?:0|[1-9]\d*)(?:\.\d+)?"
_DATE = r"(?P<month>0?[1-9]|1[0-2])月(?P<day>0?[1-9]|[12]\d|3[01])日"
_PRIOR = r"(?:较|比)(?:上一|前一)交易日"
_LEAD = r"(?P<owner>[\u4e00-\u9fff]{2,10}?)(?:期货)?主力合约"
_UP_DOWN = {"上涨": 1, "下跌": -1}
_PERCENT = {1: "涨幅", -1: "跌幅"}
_FULL_SOURCE = re.compile(
    rf"(?P<clause>{_LEAD}(?P<observed>{_DATE})收盘(?P<close>{_NUMBER})元,"
    rf"收盘价(?P<prior>{_PRIOR})(?P<verb>上涨|下跌)(?P<delta>{_NUMBER})元"
    rf"\((?P<direction>涨幅|跌幅)(?P<percent>{_NUMBER})%\))"
)
_STATEMENT = re.compile(
    rf"(?:(?P<observed>{_DATE}))?{_LEAD}收盘价(?P<prior>{_PRIOR})(?P<direction>上涨|下跌|涨幅|跌幅)(?:为)?"
    rf"(?P<percent>{_NUMBER})%"
)
_STATEMENT_SHORT = re.compile(rf"(?P<observed>{_DATE})收盘价(?P<prior>{_PRIOR})(?P<direction>上涨|下跌)(?P<percent>{_NUMBER})%")
_SHORT_QUOTE = re.compile(rf"\(?(?P<direction>涨幅|跌幅)(?P<percent>{_NUMBER})%\)?")
_METRIC = re.compile(r"收盘(?:价)?(?:涨跌幅|涨幅|跌幅)")
_SCOPE_BREAK = re.compile(r"[。!?;]")


def pin(prepared, path):
    """Pin the source archive only for reports that print this exact dated sentence."""
    if any(_FULL_SOURCE.search(text(line["text"])) for page in prepared.get("pages", ())
           for line in (page.get("ocr") or {}).get("lines", ())):
        return archive_scanned_basis_prepared(prepared, path)
    return None


def plausible(row):
    pending = row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
    ready = row.get("review_status") == "ready_for_review" and not row.get("diagnostics")
    return (
        (pending or ready)
        and row.get("kind") == "observed" and row.get("metric_category") == "price"
        and row.get("measure_type") == "relative_change" and row.get("unit") == "%"
        and row.get("comparison_basis_text") is not None and re.fullmatch(_PRIOR, text(row["comparison_basis_text"]))
        and row.get("comparison_kind") == "dod"
        and row.get("asof") is None and row.get("source_role") in (None, "unknown") and not row.get("source_name")
        and not row.get("region") and re.fullmatch(_DATE, text(row.get("period_text")))
        and _METRIC.fullmatch(text(row.get("metric"))) and _SHORT_QUOTE.fullmatch(text(row.get("quote")))
    )


def _valid_close(source, row):
    delta = decimal(source["delta"]) * _UP_DOWN[source["verb"]]
    percent = decimal(source["percent"]) * _UP_DOWN[source["verb"]]
    close = decimal(source["close"])
    if close <= 0 or close-delta <= 0 or not delta or not percent:
        return False
    precision = Decimal(1).scaleb(decimal(source["percent"]).as_tuple().exponent)
    checked = (100 * delta / (close-delta)).quantize(precision, rounding=ROUND_HALF_UP)
    return (checked == percent == decimal(row.get("value"))
            and source["direction"] == _PERCENT[_UP_DOWN[source["verb"]]]
            and decimal(text(row.get("raw_value_text")).removesuffix("%")) == abs(percent))


def _matches_source(row, source):
    owner = source["owner"]
    market = PRODUCT_SYNONYMS.get(owner, owner)
    subject = text(row.get("subject"))
    if market not in PRODUCT_CATALOG or subject not in {owner+"主力合约",owner+"期货主力合约"}:
        return False
    short = _SHORT_QUOTE.fullmatch(text(row["quote"]))
    period = text(row["period_text"])
    date_parts = re.fullmatch(_DATE, period)
    try:
        date(2000,int(date_parts["month"]),int(date_parts["day"]))
    except ValueError:
        return False
    if (period != source["observed"] or text(row["comparison_basis_text"]) != source["prior"]
            or short["direction"] != source["direction"] or short["percent"] != source["percent"]
            or text(row["metric"]) not in {"收盘价涨跌幅","收盘涨跌幅","收盘价"+source["direction"],"收盘"+source["direction"]}):
        return False
    stated=text(row.get("statement")).rstrip("。")
    summary=_STATEMENT.fullmatch(stated) or _STATEMENT_SHORT.fullmatch(stated)
    if (not summary or summary["observed"] not in (None,period) or summary["prior"]!=source["prior"]
            or summary["direction"] not in (source["direction"],source["verb"])
            or decimal(summary["percent"])!=decimal(source["percent"])):
        return False
    if "owner" in summary.groupdict():
        return summary["owner"]==owner
    return summary["observed"]==period


def proof(row, route_page, physical, prepared=()):
    if not plausible(row) or physical.rotation or row["page_number"] != physical.number+1:
        return None
    old = row["evidence"]
    raster = old.get("source_kind") == "ocr_line"
    if raster:
        if not ocr_quote_proof(row, physical, route_page, prepared):
            return None
    elif not _window(row, old, route_page):
        return None
    source_text=text(old.get("matched_text"))
    candidates=[]
    for hit in _FULL_SOURCE.finditer(source_text):
        lead=_SCOPE_BREAK.split(source_text[:hit.start()])[-1]
        trailing=source_text[hit.end():]
        if (lead or trailing and trailing[0] not in "。,;!?"
                or text(row["quote"]) not in hit["clause"] or not _matches_source(row,hit)
                or not _valid_close(hit,row)):
            continue
        candidates.append(hit)
    if len(candidates)!=1:
        return None
    source,=candidates
    if raster:
        literal = _normalized_span(old["matched_text"], source["clause"]) if source.start() == 0 else None
    else:
        literal = _literal_span(source["clause"], route_page)
    bound=bind_quote_to_page(literal,route_page,allow_elision=False) if literal else None
    if not bound or not bound.get("bboxes") or not set(old.get("block_ids",())) & set(bound.get("block_ids",())):
        return None
    native, masked, scanned = None, None, None
    if raster:
        scanned = ocr_quote_proof({**row, "quote": literal, "evidence": bound}, physical, route_page, prepared)
        if not scanned:
            return None
    else:
        native = native_literal_lines(physical, bound, literal)
        if not native:
            return None
        if not all(native_line_visibility(physical, native)):
            masked = watermarked_native_line_proof(physical, native)
            if not masked:
                return None
    return {
        "rule_version":VERSION, "basis":source["prior"],"original_quote":row["quote"],"original_evidence":old,
        "full_source":literal,"evidence":bound,"printed_owner":source["owner"],"printed_observation_date":source["observed"],
        "printed_close":source["close"]+"元", "printed_abs_change":source["verb"]+source["delta"]+"元",
        "printed_return":source["direction"]+source["percent"]+"%", "native_lines":native,
        "watermark_proof":masked,"scanned_proof":scanned,"admission":False,
    }


def project_bound(row, route_page, physical, digest, products, prepared_ref=None):
    """Revalidate the complete source clause without changing any other authored field."""
    prepared = [load_scanned_basis_prepared_ref(prepared_ref)] if prepared_ref else []
    checked_source = proof(row, route_page, physical, prepared)
    if not checked_source:
        return None
    authored = {key: row.get(key) for key in FIELDS["facts"]}
    authored["quote"] = checked_source["full_source"]
    checked, = project_page_extraction({"facts": [authored]}, route_page, digest, report_products=products,
                                       apply_evidence_repairs=False)["facts"]
    if (checked["diagnostics"] or checked["evidence"] != checked_source["evidence"]
            or any(checked.get(key) != value for key, value in authored.items())):
        return None
    return {
        **row, "quote": authored["quote"], "evidence": checked["evidence"], "diagnostics": [],
        "review_status": "review_required", "review_reason": REVIEW_REASON,
        PROOF_KEY: {**checked_source, "pdf_sha256": digest, "prepared_ref": prepared_ref,
                    "original_diagnostics": row["diagnostics"], "original_review_reason": row.get("review_reason"),
                    **({"original_review_status": row["review_status"]} if row["review_status"] == "ready_for_review" else {})},
    }


def reconcile_initial(facts, pages, pdf, digest, products, *, prepared_ref=None):
    """Invoke the same physical-source proof after ordinary extraction."""
    rows = [row for row in facts if plausible(row) and row["page_number"] in pages]
    if not rows:
        return facts
    pdf = local_path(pdf)
    if sha256(pdf) != digest or (prepared_ref and prepared_ref["pdf_sha256"] != digest):
        raise ValueError("Dated close PDF or OCR snapshot checksum differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        for row in rows:
            number = row["page_number"]
            if 1 <= number <= len(source):
                revised = project_bound(row, pages[number], source[number - 1], digest, products, prepared_ref)
                if revised:
                    changes[row["item_id"]] = revised
    return [changes.get(row["item_id"], row) for row in facts]


def verify_review_source(row, page, physical, digest, products):
    receipt = row.get(PROOF_KEY)
    if not receipt or receipt["pdf_sha256"] != digest:
        return None
    before = {
        **row, "quote": receipt["original_quote"], "evidence": receipt["original_evidence"],
        "diagnostics": receipt["original_diagnostics"],
        "review_status": receipt.get("original_review_status", "needs_code_repair"),
        "review_reason": receipt["original_review_reason"],
    }
    return receipt if project_bound(before, page, physical, digest, products, receipt["prepared_ref"]) == row else None


def review_inputs(rows, pages, pdf, digest, products, directory):
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Dated close review source checksum differs")
    directory.mkdir(parents=True, exist_ok=True)
    sources, contexts, images, blockers = {}, {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for row in rows:
            item, number = row["item_id"], row["page_number"]
            if number not in pages or not 1 <= number <= len(source):
                blockers[item] = "Dated close review page is outside the eligible source"
                continue
            physical = source[number - 1]
            receipt = verify_review_source(row, pages[number], physical, digest, products)
            if not receipt:
                blockers[item] = "Dated close review evidence no longer reproduces"
                continue
            if number not in images:
                raw = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
                checksum = hash_bytes(raw).hexdigest()
                target = directory / f"{number}-{checksum}.png"
                if not target.exists():
                    write_bytes_atomic(target, raw, temp_dir=directory)
                if sha256(target) != checksum:
                    raise ValueError("Dated close review image checksum differs")
                contexts[number] = {"page_number": number, "text": physical.get_text("text") or receipt["full_source"],
                                    "image_sha256": checksum}
                images[number] = str(target)
            sources[item] = receipt
    return sources, contexts, images, blockers
