"""Reprove the lithium supply ceiling before an independent decision."""

from hashlib import sha256 as hash_bytes

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_view_fields import _text
from .paths import local_path, relative, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK
from .price_read_protection import PRODUCT_SENTIMENT_PENDING
from .printed_lithium_supply_ceiling import REASON, VERSION as SOURCE_VERSION, correct, prove

VERSION = "independent-review-v10-printed-lithium-supply-ceiling"
NOTE = ("核对中信期货研究在首页交易逻辑中的锂矿产能、碳酸锂供给和锂价上方限制，"
        "同时核对刊期、原文期限和同句需求限定。不要把锂价上方空间受限读成锂价下跌，"
        "也不要把邻句多晶硅走势或锂价短期复盘赋给长期供应判断。")


def requires(row):
    return row.get("review_status") == "review_required" and row.get("review_reason") == REASON


def original(row):
    repairs = row.get("code_repairs") or []
    if not requires(row) or not repairs or repairs[-1].get("rule_version") != SOURCE_VERSION:
        return None
    repair = repairs[-1]
    prior = {key: value for key, value in row.items() if key != "code_repairs"}
    if repairs[:-1]:
        prior["code_repairs"] = repairs[:-1]
    return {**prior, **repair["original_fields"], "review_status": repair["original_review_status"],
            "review_reason": repair["original_review_reason"], "diagnostics": repair["original_diagnostics"]}


def verify_original(row, document, routed, active, route_path, digest):
    old = original(row)
    if not old or row.get("diagnostics") != [PRODUCT_SENTIMENT_PENDING] or sha256(local_path(document.name)) != digest:
        raise ValueError("Lithium review requires the pinned original report")
    source = row["code_repairs"][-1]["source_proof"]
    if prove(old, routed, document, active, day=source["issue"]) != source or correct(old, source) != row:
        raise ValueError("Lithium supply ceiling or its original qualification differs")
    first = extraction_receipt(old, route_path, digest, source, active)
    if not first:
        raise ValueError("Lithium supply ceiling first extraction differs")
    raw = document[0].get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
    return {"rule_version": VERSION, "admission": False, "source_proof": source, "first_extraction": first,
            "pdf_sha256": digest, "route_path": relative(route_path), "route_sha256": sha256(route_path),
            "page_hashes": {"1": hash_bytes(raw).hexdigest()}}, raw


def check_scope(row, scope, contexts, digest):
    old = original(row)
    proof = scope.get("source_proof")
    first = scope.get("first_extraction")
    page = contexts.get(1, {})
    if (not old or not proof or not first or scope.get("rule_version") != VERSION
            or scope.get("admission") is not False or scope.get("pdf_sha256") != digest
            or row["code_repairs"][-1]["source_proof"] != proof or correct(old, proof) != row
            or first.get("first_response_page") != first.get("original_evidence_page") or first.get("first_response_page") != 1
            or scope.get("page_hashes") != {"1": page.get("image_sha256")} or not page.get("image_sha256")
            or sha256(local_path(scope["route_path"])) != scope.get("route_sha256")):
        raise ValueError("Lithium review lacks its pinned claim, first extraction or original page image")
    text = _text(page.get("text"))
    if any(_text(part) not in text for part in (proof["original_claim"], proof["masthead"]["text"], proof["issue"])):
        raise ValueError("Lithium review page omits the original relationship, institution or issue")
    return scope


def review_inputs(rows, routed, pdf, digest, route_path, active, folder):
    sources = {}
    with PYMUPDF_LOCK, pymupdf.open(local_path(pdf)) as document:
        for row in rows:
            scope, rendered = verify_original(row, document, routed[1], active, route_path, digest)
            sources[row["item_id"]] = scope
        checksum = scope["page_hashes"]["1"]
        path = folder / f"1-{checksum}.png"
        if not path.exists():
            write_bytes_atomic(path, rendered)
        if sha256(path) != checksum:
            raise ValueError("Lithium review page render changed")
        context = {1: {"page_number": 1, "text": document[0].get_text("text"), "image_sha256": checksum}}
    return sources, context, {1: str(path)}
