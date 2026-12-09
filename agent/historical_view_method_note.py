"""Proof for non-market methodology notes misextracted as viewpoints."""

import re

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_caption_body_views import _clipped_lines
from .historical_view_fields import _proof, _text
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "historical-view-method-note-v1"
PROJECTION_VERSION = "revision-projection-v1-view-method-note"
_EXCLUSION_REASON = "exclude_methodology_note_from_analyst_views"
_GENERIC_SUBJECTS = {"", "其他品种", "其余品种", "各品种", "部分品种", "其他商品", "其余商品", "趋势判断", "走势判断"}
DIAGNOSTIC = "footnote_not_analyst_view"
_HEADING = re.compile(r"(?:注|附注|备注|表注|图注|说明)[:：]")
_NUMBER = re.compile(r"(?P<number>[1-9])[.．、]")
_METHOD = re.compile(
    r"(?:各品种的)?(?:趋势判断观点|走势判断|趋势判断|评级判断)"
    r"(?:主要)?(?:基于|依据|根据)(?:各品种|各商品|各合约)的(?:基本面|技术面)(?:等因素)?[。.]?"
)
_REFERRAL = re.compile(
    r"详情请(?:查阅|查看)(?:下文|正文)(?:或(?:扫描|扫)二维码查看"
    r"[\u3400-\u9fff]{2,32}(?:有限公司|研究院)公众号"
    r"(?:[\u3400-\u9fff]{2,8}[、，,]){0,3}[\u3400-\u9fff]{2,8}栏目)?[。.]?"
)
_META_STATEMENT = re.compile(
    r"(?:其余|其他|部分)?(?:品种|商品|合约)(?:的)?(?:方向|方向分类|趋势判断)"
    r"无法根据(?:页面|原页|原文)(?:文本|文字)?(?:准确)?(?:对应|判定|确认|分类|对应分类)[。.]?"
)
_UNSUPPORTED = ("contract", "condition_text", "horizon_text", "horizon_start", "horizon_end",
                "entry_zone", "stop_loss", "target_zone", "short_leg", "long_leg")


def _role(text):
    return bool(_METHOD.fullmatch(text) or _REFERRAL.fullmatch(text))


def _contents(text):
    heading = _HEADING.match(text)
    if not heading:
        return None
    body = text[heading.end():]
    numbers = list(_NUMBER.finditer(body))
    if not numbers:
        return [body] if _METHOD.fullmatch(body) else None
    if numbers[0].start() != 0 or [int(n["number"]) for n in numbers] != list(range(1, len(numbers) + 1)):
        return None
    lines = [body[n.end():numbers[index + 1].start() if index + 1 < len(numbers) else len(body)]
             for index, n in enumerate(numbers)]
    return lines if all(_role(line) for line in lines) and _METHOD.fullmatch(lines[0]) else None


def _metadata(row):
    if (
        row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [DIAGNOSTIC]
        or _text(row.get("subject")) not in _GENERIC_SUBJECTS
        or any(row.get(key) not in {None, "unknown"} for key in (
            "direction", "metric_direction", "price_direction", "price_implication", "price_level",
        )) or any(row.get(key) for key in _UNSUPPORTED)
        or row.get("strategy_action") not in {None, "none"}
        or row.get("horizon_bucket") not in {None, "unspecified"}
    ):
        return "market_fields_or_original_state_present", None
    quote, statement = _text(row.get("quote")), _text(row.get("statement"))
    methods = _contents(quote)
    if not methods or not (_META_STATEMENT.fullmatch(statement) or statement == quote
                          or _METHOD.fullmatch(statement) and statement.rstrip("。") == methods[0].rstrip("。")):
        return "both_texts_not_pure_method_metadata", None
    if any(not _text(tag) or _text(tag) not in quote for tag in row.get("driver_tags") or ()):
        return "stored_driver_tags_not_metadata", None
    return "both_texts_are_method_metadata", (quote, methods)


def analyze(row, page, physical):
    status, text = _metadata(row)
    if not text:
        return status, None
    if row.get("page_number") != page.get("page_number"):
        return "original_native_region_unproved", None
    quote, methods = text
    archived = row.get("evidence") or {}
    if archived.get("source_kind") != "native_block" or len(archived.get("block_ids", ())) != 1:
        return "original_native_region_unproved", None
    evidence = _proof(row, page, archived)
    if not evidence or evidence["source_kind"] != "native_block" or evidence["matched_text"] != archived.get("matched_text"):
        return "original_native_region_unproved", None
    block = next((b for b in page.get("blocks", ()) if b["id"] == evidence["block_ids"][0]), None)
    if not block:
        return "original_native_region_unproved", None
    physical_lines = _clipped_lines(physical, block)
    scope = _text(evidence["matched_text"])
    region = _contents(scope)
    if (
        not physical_lines or not region or region[:len(methods)] != methods
        or not scope.startswith(quote) or _text(physical.get_text()).count(quote) != 1
    ):
        return "physical_native_scope_contains_other_claims", None
    return "source_method_metadata_only", {
        "item": row, "reason": _EXCLUSION_REASON,
        "rule_version": VERSION, "evidence": evidence, "physical_lines": physical_lines,
        "metadata_items": region,
    }


def preview(path, original_run, item_id, *, cached_source=None):
    path = local_path(path)
    parent = read_json(path)
    if compute_run_id(parent) != original_run:
        raise ValueError("View method note parent differs")
    rows = [row for row in parent["views"] if row["item_id"] == item_id]
    if len(rows) != 1:
        raise ValueError("View method note not uniquely present in parent")
    row, = rows
    digest = parent["pdf_sha256"]
    pdf = local_path(parent["pdf_path"])
    if sha256(pdf) != digest:
        raise ValueError("View method note PDF checksum differs")
    archive = _archived_route(path, parent)
    if not archive:
        raise ValueError("View method note original route unavailable")
    route, route_data, route_sha = archive
    number = row["page_number"]
    _, edition = adapt_route(route_data, pdf, parent)
    skipped = {page["page_number"] for page in (*route_data.get("skipped_pages", ()), *parent.get("skipped_pages", ()))}
    if number not in edition["active_pages"] or number in skipped:
        raise ValueError("View method note source page is excluded from edition")
    pages = load_cached_view_pages(route, digest, page_numbers={number}, pinned_sources=cached_source)
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if number not in pages or len(source) != parent["page_count"] or not 1 <= number <= len(source):
            raise ValueError("View method note source page unavailable")
        reason, proof = analyze(row, pages[number], source[number - 1])
    if not proof:
        raise ValueError(f"View method note cannot be excluded: {reason}")
    return {
        "version": VERSION, "parent_run": original_run, "parent_bundle": relative(path),
        "parent_sha256": sha256(path), "pdf_sha256": digest, "route_path": relative(route),
        "route_sha256": route_sha, "cached_sources": {str(number): pages[number]["cached_source"]},
        "item_id": item_id, "proof": proof, "status": "preflight_only",
    }


def replay(preflight):
    result = preview(preflight["parent_bundle"], preflight["parent_run"], preflight["item_id"],
                     cached_source=preflight["cached_sources"])
    if result != preflight:
        raise ValueError("View method note preview does not reproduce its pinned proof")
    return result


def exclude_initial_views(rows, pages, pdf, digest):
    """Exclude only newly projected, exactly bound source methodology notes."""
    candidates = [row for row in rows if row["page_number"] in pages and _metadata(row)[1]]
    if not candidates:
        return rows, []
    pdf = local_path(pdf)
    if sha256(pdf) != digest:
        raise ValueError("View method note source PDF checksum differs")
    exclusions = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        for row in candidates:
            number = row["page_number"]
            if not 1 <= number <= len(source):
                continue
            _, proof = analyze(row, pages[number], source[number - 1])
            if proof:
                exclusions[row["item_id"]] = proof
    return [row for row in rows if row["item_id"] not in exclusions], list(exclusions.values())


def project(path, original_run, products, item_id, *, cached_source=None):
    source = preview(path, original_run, item_id, cached_source=cached_source)
    parent = read_json(local_path(source["parent_bundle"]))
    proofs = [source["proof"]]
    rows = [row for row in parent["views"] if row["item_id"] != item_id]
    repairs = [row for row in parent.get("repair_needed", ()) if row["item_id"] != item_id]
    previous_projections = {"revision_projection", "history_claim_projection", "page_field_projection",
                            "report_edition_projection", "view_recovery_projection", "non_price_projection"}
    meta = {
        **{key: value for key, value in source.items() if key not in {"status", "version", "proof", "item_id"}},
        "rule_version": PROJECTION_VERSION, "view_method_note_version": VERSION,
        "excluded_ids": [item_id], "fact_ids": [], "item_ids": [],
        "products": sorted(set(products or ())), "proofs_sha256": _fingerprint(proofs),
    }
    return {
        **{key: value for key, value in parent.items() if key not in previous_projections},
        "version": f"{parent['version']}+{PROJECTION_VERSION}.{_fingerprint(meta)[:16]}",
        "revision_projection": meta, "views": rows, "repair_needed": repairs,
        "source_exclusions": [*parent.get("source_exclusions", ()), *proofs],
        "counts": {**parent["counts"], "views_total": len(rows), "repair_needed": len(repairs)},
        "usage": {**{key: 0 for key, value in parent.get("usage", {}).items() if type(value) is int},
                  "source_extraction_usage": parent.get("usage", {})},
    }


def replay_projection(bundle):
    meta = bundle["revision_projection"]
    item_id, = meta["excluded_ids"]
    result = project(meta["parent_bundle"], meta["parent_run"], meta["products"], item_id,
                     cached_source=meta["cached_sources"])
    if result != bundle:
        raise ValueError("View method note exclusion does not reproduce the pinned child")
    return result
