"""Source-check one independent-review condition deletion without admitting it."""

import re

import pymupdf

from .historical_independent_review_audit import _receipt, compare_request
from .history_claim_projection import _fingerprint
from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text

VERSION = "historical-condition-text-revision-v1"
_FIELDS = tuple(page_extraction_schema()["properties"]["views"]["items"]["properties"])
_EVIDENCE = ("page_number", "source_kind", "block_ids", "bboxes", "matched_text")
_MONITOR = re.compile(
    r"(?:(?:但|同时|另|后续|仍|并|重点|持续|继续|需|应|可|主要|密切){0,4})"
    r"(?:关注|跟踪|观察|监测|注意|警惕|留意|谨防).+"
)
_RISK_HEADER = re.compile(r"风险(?:提示|因素|点)[:：](?P<body>.+)")
_CLEAR_REASON = re.compile(
    r"清(?:空|除)|置空|不构成.{0,22}(?:前提|条件)|"
    r"(?:并非|不是).{0,26}(?:前提|条件)|不应.{0,22}(?:条件|前提)"
)
_WATCH_REASON = re.compile(r"风险(?:提示|点|跟踪)|监测|观察|跟踪|关注|提醒")
_REPLACE_REASON = re.compile(r"应(?:改|写|补|保留)|改为|补充|需保留|应填|应写明|应修复")
_TRIGGER = re.compile(r"如果|假如|若|一旦|只有|仅当|除非|否则|而后|取决于|前提是|才(?:可|能|会|有|将)|(?:逢|待).{0,10}(?:再|后)")
_BOUNDARY = re.compile(r"[。！？；;!?]")
_CLAUSE = re.compile(r"[。！？；;!?，,]")


def _text(value):
    return normalize_binding_text(value or "")


def _literal(value):
    return _text(value).rstrip("。！？；;!?")


def _review_scope(stage_path, row, expected_request_sha256, expected_receipt_file_sha256):
    metadata, requests, decisions = _receipt(stage_path)
    if (metadata.get("stage_status") != "returned" or metadata.get("simulated") is not False
            or metadata.get("request_sha256") != expected_request_sha256
            or metadata.get("receipt_file_sha256") != expected_receipt_file_sha256):
        return None
    iid = row["item_id"]
    selected = [r for r in requests if r.get("item_id") == iid and r.get("item_type") == "view"]
    results = decisions.get(iid, [])
    if len(selected) != 1 or len(results) != 1:
        return None
    verdict = results[0]
    reason = verdict.get("reason") or ""
    if (verdict.get("decision") != "needs_revision" or verdict.get("revision_fields") != ["condition_text"]
            or row.get("review_status") != "needs_revision" or row.get("review_reason") != reason
            or not _WATCH_REASON.search(reason) or not _CLEAR_REASON.search(reason) or _REPLACE_REASON.search(reason)):
        return None
    compared = compare_request("views", row, selected[0])
    if (not {"item_id", "page_number", "condition_text", "target_product", "quote", "statement"} <= selected[0].keys()
            or compared["different_fields"] or not compared["matched_text_equal"]):
        return None
    return {"stage": metadata, "verdict": verdict, "request_item_sha256": _fingerprint(selected[0]),
            "request_omits_fields": compared["missing_fields"]}


def _physical_clips(source_page, boxes):
    result = []
    rect = source_page.rect
    for box in boxes:
        if (len(box) != 4 or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)):
            return None
        region = pymupdf.Rect(rect.x0 + box[0] * rect.width, rect.y0 + box[1] * rect.height,
                              rect.x0 + box[2] * rect.width, rect.y0 + box[3] * rect.height)
        result.append({"bbox": box, "text": source_page.get_textbox(region * source_page.derotation_matrix)})
    return result


def _risk_scope(condition, quote, physical, statement):
    if not condition or not quote or physical.count(quote) != 1 or _TRIGGER.search(statement):
        return None
    qstart = physical.index(quote)
    qend = qstart + len(quote)
    prior = _BOUNDARY.split(physical[:qstart])[-1]
    if _TRIGGER.search(prior + quote):
        return None
    for sentence in _BOUNDARY.split(physical):
        risk = _RISK_HEADER.fullmatch(sentence)
        if risk and condition == risk["body"] and not _TRIGGER.search(condition):
            source = sentence
            mode = "labelled_risk_notice"
        else:
            matches = [clause for clause in _CLAUSE.split(sentence) if clause == condition and _MONITOR.fullmatch(clause)]
            if len(matches) != 1 or _TRIGGER.search(sentence):
                continue
            source = matches[0]
            mode = "standalone_monitoring_clause"
        if physical.count(source) != 1:
            continue
        start = physical.index(source)
        end = start + len(source)
        # A nearby independent risk clause is admissible to this rule only when
        # the entire quoted claim and the risk clause share one physical block.
        if qstart <= start and end <= qend:
            return {"kind": mode, "normalized_source_span": source}
        between = physical[qend:start] if start >= qend else physical[end:qstart] if end <= qstart else ""
        if start >= qend and between in {"", "。", "；", ";", "，", ","}:
            return {"kind": mode, "normalized_source_span": source}
    return None


def propose_condition_revision(
    row, page, active_pages, source_page, pdf_sha256, projection_options, *,
    stage_path, expected_request_sha256, expected_receipt_file_sha256,
):
    """Return a bounded proposal; caller pins report, receipt ancestry and actual PDF."""
    if (not row.get("condition_text") or row.get("diagnostics") or not source_page
            or row.get("page_number") != page["page_number"] or source_page.number + 1 != page["page_number"]
            or active_pages.get(page["page_number"]) != page):
        return None
    review = _review_scope(stage_path, row, expected_request_sha256, expected_receipt_file_sha256)
    if not review:
        return None
    evidence = bind_quote_to_page(row["quote"], page)
    archived = row.get("evidence") or {}
    if (not evidence or evidence.get("source_kind") != "native_block" or len(evidence.get("bboxes", ())) != 1
            or any(archived.get(k) != evidence.get(k) for k in _EVIDENCE)):
        return None
    clips = _physical_clips(source_page, evidence["bboxes"])
    if not clips or _text(clips[0]["text"]) != _text(evidence["matched_text"]):
        return None
    quote, condition = _literal(row["quote"]), _literal(row["condition_text"])
    physical = _text(clips[0]["text"])
    if _text(source_page.get_text()).count(quote) != 1:
        return None
    scope = _risk_scope(condition, quote, physical, _literal(row["statement"]))
    if not scope:
        return None
    fields = {k: row.get(k) for k in _FIELDS}
    fields["condition_text"] = None
    checked, = project_page_extraction({"views":[fields]}, page, pdf_sha256, **projection_options)["views"]
    if (checked.get("diagnostics") or any(checked.get(k) != v for k,v in fields.items())
            or any((checked.get("evidence") or {}).get(k) != evidence.get(k) for k in _EVIDENCE)):
        return None
    candidate = {**checked, "item_id": row["item_id"], "review_status": "review_required",
                 "review_reason": "corrected_condition_requires_independent_review"}
    return {"rule":VERSION, "item_id":row["item_id"], "pdf_sha256":pdf_sha256,
            "original_fields_sha256":_fingerprint({k:row.get(k) for k in _FIELDS}), "review":review,
            "source_scope":scope, "source_clips":clips, "original_evidence":evidence,
            "changed_fields":{"condition_text":{"before":row["condition_text"],"after":None}},
            "candidate":candidate, "candidate_sha256":_fingerprint(candidate), "admission":False}
