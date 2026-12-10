"""Project source-bound fundamental and price assertions without admitting them."""

from collections import Counter
from hashlib import sha256 as hash_bytes
import re

import pymupdf

from . import native_balance_claims, native_direction_claims, native_metric_claims, native_physical_forecasts, native_price_effect_claims
from .historical_view_fields import _text
from . import native_claim_bylines, native_section_price_effect
from .native_driver_eligibility import eligible_state
from .luna_digest_v2_contract import VIEW_GUARD_V10, _view_claim_key, page_extraction_schema, project_page_extraction
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines, watermarked_native_line_proof
from .luna_digest_v2_router import detect_page_products
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PHYSICAL_ONLY, PRODUCT_SENTIMENT_PENDING

VERSION = "native-driver-projection-v1"
REASON = "native_driver_claim_awaiting_independent_review"
REVIEW_VERSION = "independent-review-v10-native-driver-v1"
SOURCE_KEY = "native_driver_source"
NOTE = "请按完整原页复核具名品种、判断对象、条件和期限。区分基本面强弱、供需或库存的变动、对价格的影响以及作者直接给出的价格方向。"
_FIELDS = tuple(page_extraction_schema()["properties"]["views"]["items"]["required"])
_RULES = (native_balance_claims, native_direction_claims, native_metric_claims, native_physical_forecasts, native_price_effect_claims,
          native_section_price_effect)


def applicable(row, products):
    if not eligible_state(row):
        return []
    return [rule for rule in _RULES if (rule.surface(row) if rule is native_metric_claims
                                        else rule.surface(row, products))[1]]


def pending_diagnostic(row):
    has_price_claim = row["topic_slot"] == "price" or row["price_implication"] not in (None, "unknown")
    return PRODUCT_SENTIMENT_PENDING if has_price_claim else PHYSICAL_ONLY


def painted_binding(page, evidence, quote):
    whole = _text(evidence["matched_text"])
    literal = _text(quote)
    if not literal or whole.count(literal) != 1:
        return None
    lines = native_literal_lines(page, evidence, quote)
    if not lines:
        return None
    if all(native_line_visibility(page, lines)):
        return {"literal_lines": lines}
    watermark = watermarked_native_line_proof(page, lines)
    return {"literal_lines": lines, "watermark": watermark} if watermark else None


def proposal(row, page, physical, products, digest, *, active=None):
    rules = applicable(row, products)
    if len(rules) != 1:
        return "multiple_or_no_typed_readings", None
    rule, = rules
    byline = None
    if row.get("attribution_name"):
        byline = native_claim_bylines.prove(row, physical, active_pages=active)
        if not byline:
            return "specific_author_not_bound_to_original", None
    reason, proof = rule.analyze(row, page, physical, products)
    if not proof:
        return reason, None
    semantic = proof.get("semantics", {})
    priced = semantic.get("priced") or semantic.get("owner") or ""
    if re.search(r"美豆|马棕|伦(?:铜|铝|锌|铅|镍|锡)|LME|CBOT", priced, re.I):
        return "distinct_traded_market", None
    if row["target_product"] == "铸造铝合金" and priced and "铝合金" in priced and "铸造" not in priced:
        return "unspecified_alloy_grade", None
    if row["target_product"] == "原油" and priced == "油价":
        context = _text(page.get("text"))
        if "原油" not in context or set(detect_page_products({"text": context})) & {"豆油", "棕榈油", "菜油", "燃料油"}:
            return "ambiguous_oil_market", None
    if proof["admission"] is not False or proof["fields"].keys() - set(_FIELDS):
        raise ValueError("Native rule returned fields outside its extraction contract")
    raw = {**{k: row.get(k) for k in _FIELDS}, **proof["fields"]}
    if row["review_status"] == "ready_for_review" and all(
        raw.get(k) == row.get(k) for k in ("topic_slot","stance_type","direction","price_direction",
                                            "price_implication","metric_direction","price_level")
    ):
        return "existing_price_and_metric_fields_agree", None
    projected, = project_page_extraction({"views": [raw]}, page, digest, report_products=products,
                                         view_guard_version=VIEW_GUARD_V10, apply_evidence_repairs=False)["views"]
    if projected["diagnostics"] or projected["review_status"] != "ready_for_review":
        return "projection:" + ",".join(projected["diagnostics"]), None
    if any(projected.get(k) != v for k, v in raw.items()):
        return "projection_changed_other_extraction_fields", None
    bound = proof.get("source_evidence", row["evidence"])
    old = row["evidence"]
    contained = set(bound["block_ids"]) <= set(old["block_ids"])
    expanded = (proof.get("archived_evidence") == old and set(bound["block_ids"]) & set(old["block_ids"])
                and _text(row["quote"]).rstrip("。！？!?") in _text(raw["quote"]))
    if projected["evidence"] != bound or not (contained or expanded):
        return "projection_changed_native_binding", None
    lines = painted_binding(physical, bound, raw["quote"])
    if not lines:
        return "original_painted_quote_unproved", None
    candidate = {**row, **projected, "item_id": row["item_id"], "review_status": "review_required",
                 "review_reason": REASON, "diagnostics": [pending_diagnostic(raw)]}
    numbers = {row["page_number"], *((byline or {}).get("support_pages", ()))}
    images = {str(n): hash_bytes(_render(physical.parent[n-1])).hexdigest() for n in sorted(numbers)}
    source = {"version": VERSION, "pdf_sha256": digest, "page_number": row["page_number"], "rule": rule.VERSION,
              "page_images": images, "visible_lines": lines, "byline": byline, "decision": proof,
              "fields": {k: raw[k] for k in _FIELDS}, "evidence": bound, "admission": False}
    candidate["code_repairs"] = [*row.get("code_repairs", ()), {"rule_version": VERSION, "source": source,
                                 "previous_fields": {k: row.get(k) for k in proof["fields"]},
                                 "original_diagnostics": row["diagnostics"]}]
    return "source_bound", candidate


def no_collisions(rows, edits):
    keys = Counter(_view_claim_key(edits.get(row["item_id"], row)) for row in rows)
    return {iid: row for iid, row in edits.items() if keys[_view_claim_key(row)] == 1}


def reconcile(rows, pages, pdf, digest, products):
    selected = [row for row in rows if row["page_number"] in pages and applicable(row, products)]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Native driver original PDF checksum differs")
    edits = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in selected:
            n = row["page_number"]
            if 1 <= n <= len(doc):
                _, candidate = proposal(row, pages[n], doc[n-1], products, digest, active=pages.keys())
                if candidate:
                    edits[row["item_id"]] = candidate
    edits = no_collisions(rows, edits)
    return [edits.get(row["item_id"], row) for row in rows]


def _render(page):
    return page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def has_receipt(row):
    return any(step.get("rule_version") == VERSION for step in row.get("code_repairs") or ())


def support_pages(row):
    source = row["code_repairs"][-1]["source"]
    return {row["page_number"], *(source.get("byline") or {}).get("support_pages", ())}


def review_source(row, pages, digest):
    page = pages.get(row["page_number"], {})
    repairs = row.get("code_repairs") or ()
    source = repairs[-1].get("source") if repairs and repairs[-1].get("rule_version") == VERSION else None
    if (not source or source["pdf_sha256"] != digest or source["version"] != VERSION or source["admission"] is not False
            or source["page_number"] != row["page_number"] or source["page_images"] != {str(n): pages.get(n, {}).get("image_sha256") for n in support_pages(row)}
            or source["fields"] != {k: row.get(k) for k in _FIELDS} or source["evidence"] != row["evidence"]
            or source["decision"]["admission"] is not False or source["decision"]["rule_version"] != source["rule"]
            or row.get("diagnostics") != [pending_diagnostic(row)]
            or _text(row["quote"]) not in _text(page.get("text"))):
        raise ValueError("Native driver review requires its pinned fields, original bound quote and page image")
    if row.get("attribution_name"):
        byline = source.get("byline")
        if (not byline or byline.get("name") != row["attribution_name"] or not byline.get("lines")
                or any(_text(line["text"]) not in _text(pages.get(line["page_number"], {}).get("text"))
                       for line in byline["lines"])):
            raise ValueError("Native driver review lacks its specific writer's original signature")
    return source


def review_dependencies(rows):
    versions = {row["code_repairs"][-1]["source"]["rule"] for row in rows}
    names = {"native_driver_projection", "native_driver_eligibility", "historical_native_driver_claims",
             "native_line_visibility", "native_watermarked_text", "native_claim_bylines", "report_byline"}
    names.update(("historical_view_fields", "historical_driver_fields", "historical_single_fundamental_view",
                  "historical_explicit_price_conclusions", "physical_observation_scope", "historical_price_field_correction",
                  "luna_digest_v2_contract", "luna_digest_v2_router", "luna_digest_v2_labels",
                  "printed_outlook_logic", "numbered_risk_product_scope", "historical_quote_claim_identity",
                  "historical_named_supply_price_support"))
    names.update(rule.__name__.split(".")[-1] for rule in _RULES if rule.VERSION in versions)
    if versions & {native_price_effect_claims.VERSION, native_section_price_effect.VERSION}:
        names.add("native_direction_claims")
    if native_section_price_effect.VERSION in versions:
        names.add("native_price_effect_claims")
    return sorted(names)


def ordinary_review_inputs(rows, pdf, digest, folder):
    from .paths import write_bytes_atomic

    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Native driver independent review PDF differs")
    contexts, images, sources = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        for row in rows:
            for n in sorted(support_pages(row) - contexts.keys()):
                page = doc[n-1]
                image = _render(page)
                checksum = hash_bytes(image).hexdigest()
                dest = folder / f"{n}-{checksum}.png"
                if not dest.exists():
                    write_bytes_atomic(dest, image)
                if sha256(dest) != checksum:
                    raise ValueError("Native driver original page image differs")
                images[n] = str(dest)
                contexts[n] = {"page_number": n, "text": page.get_text(), "image_sha256": checksum}
            sources[row["item_id"]] = review_source(row, contexts, digest)
    return sources, contexts, images
