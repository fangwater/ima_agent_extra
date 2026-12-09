"""Reconcile authored views with physical source boundaries."""

import pymupdf

from . import historical_caption_body_views as captions
from . import historical_conjoined_price_drivers as drivers
from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .view_projection_policy import LEGACY_VERSION as VERSION, VERSION_KEY


def eligible(row):
    return row.get("review_status") == "needs_code_repair" and row.get("diagnostics") in (
        [captions.DIAGNOSTIC], [drivers.DIAGNOSTIC],
    )


def project_candidate(row, page, pages, physical, digest, options):
    if row["diagnostics"] == [captions.DIAGNOSTIC]:
        _, proposal = captions.analyze(row, row["evidence"], page, pages, physical)
    else:
        _, proposal = drivers.analyze(row, row["evidence"], page, pages)
    if not proposal:
        return None
    projection_page = proposal.pop("proof_page", page)
    keys = page_extraction_schema()["properties"]["views"]["items"]["required"]
    raw = {**{key: row.get(key) for key in keys}, **proposal["fields"]}
    candidate, = project_page_extraction(
        {"views": [raw]}, projection_page, digest, apply_evidence_repairs=False, **options,
    )["views"]
    if (candidate["diagnostics"] or candidate["review_status"] != "ready_for_review"
            or candidate["evidence"] != proposal["evidence"]
            or any(candidate.get(key) != value for key, value in raw.items())):
        return None
    return {**row, **candidate, "item_id": row["item_id"]}, proposal


def _initial_candidate(row):
    if eligible(row):
        return row
    # Section-aware older guards can clear the diagnostic while retaining the
    # mixed chart-credit block. Refine its evidence only when the same physical
    # proof used for historical revisions succeeds.
    evidence = row.get("evidence") or {}
    if (row.get("review_status") == "ready_for_review" and not row.get("diagnostics")
            and evidence.get("source_kind") == "native_block"
            and captions._CREDIT.fullmatch(captions._text((evidence.get("matched_text") or "").split("\n", 1)[0]))
            and captions._semantics(row, captions._text(row["quote"]))):
        return {**row, "review_status": "needs_code_repair", "diagnostics": [captions.DIAGNOSTIC]}
    return None


def reconcile_initial_views(rows, pages, pdf, digest, options):
    candidates = {
        row["item_id"]: probe for row in rows
        if row["page_number"] in pages and (probe := _initial_candidate(row))
    }
    if not candidates:
        return rows
    pdf = local_path(pdf)
    if sha256(pdf) != digest:
        raise ValueError("Authored-view source PDF checksum differs")
    revised = []
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        for row in rows:
            number = row["page_number"]
            probe = candidates.get(row["item_id"])
            if probe and 1 <= number <= len(source):
                result = project_candidate(probe, pages[number], pages, source[number - 1], digest, options)
                if result:
                    candidate, proposal = result
                    candidate["code_repairs"] = [*row.get("code_repairs", ()), {
                        "rule": proposal["rule"], "rule_version": proposal["rule_version"],
                        "source_proof": proposal["source_proof"], "original_diagnostics": row["diagnostics"],
                    }]
                    revised.append(candidate)
                    continue
            revised.append(row)
    return revised
