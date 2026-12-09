"""Reject invisible PDF evidence and keep possible visible replacements pending."""

import pymupdf

from .chapter_divider_visibility import _cover_context
from .divider_risk_exclusions import ARTWORK, HEADINGS, prove_source_binding
from .hidden_divider_quote_scope import DividerQuoteScope
from .luna_digest_v2_router import normalize_binding_text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK
from .price_read_protection import UNPROVEN

VERSION = "divider-source-scope-v1"
SHORT_CONTEXT_VERSION = "divider-short-quote-context-v1"
REBIND_DIAGNOSTIC = "occluded_quote_visible_alternative_needs_rebind"
REBIND_REASON = "occluded_quote_alternative_scope_pending"
_CANDIDATE_KINDS = {"native_block", "native_adjacent_blocks", "native_multi_blocks", "table_row"}


def candidate(row):
    return (len(normalize_binding_text(row.get("quote", ""))) >= 12
            and (row.get("evidence") or {}).get("source_kind") in _CANDIDATE_KINDS
            and REBIND_DIAGNOSTIC not in (row.get("diagnostics") or ()))


def contextual_short_candidate(row):
    evidence = row.get("evidence") or {}
    quote = normalize_binding_text(row.get("quote", ""))
    context = normalize_binding_text(evidence.get("matched_text", ""))
    return (6 <= len(quote) < 12 and len(context) >= max(16, len(quote) + 4)
            and context.count(quote) == 1
            and evidence.get("source_kind") in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
            and REBIND_DIAGNOSTIC not in (row.get("diagnostics") or ()))


def evaluate(row, routed, original, quote_scope, page_cache):
    if not candidate(row):
        return None
    proof = prove_source_binding(row, routed, original, page_cache)
    if not proof:
        return None
    coverage = quote_scope.locate(row["quote"])
    if not coverage or row["page_number"] not in coverage["hidden_native_matches"]:
        return None
    return {**proof, "rule_version": VERSION, "reason": "quote_source_hidden_by_chapter_divider",
            "quote_scope": coverage}


def evaluate_short_context(row, routed, original, quote_scope, page_cache):
    if not contextual_short_candidate(row):
        return None
    binding = prove_source_binding(row, routed, original, page_cache)
    if not binding:
        return None
    quote = quote_scope.locate(row["quote"], minimum_length=6)
    context = quote_scope.locate(binding["evidence"]["matched_text"])
    if not quote or not context or row["page_number"] not in (
        set(quote["hidden_native_matches"]) & set(context["hidden_native_matches"])
    ):
        return None
    coverage = {**quote, "alternate_matches": [
        *quote["alternate_matches"], *context["alternate_matches"],
    ]}
    return {**binding, "rule_version": SHORT_CONTEXT_VERSION, "reason": "short_quote_context_hidden_by_chapter_divider",
            "quote_scope": coverage, "bound_context_scope": context}


def pending(row, proof):
    """The alternative may change the speaker, qualification or claim scope."""
    diagnostics = list(dict.fromkeys([REBIND_DIAGNOSTIC, UNPROVEN, *(row.get("diagnostics") or ())]))
    return {**row, "review_status": "needs_code_repair", "review_reason": REBIND_REASON, "diagnostics": diagnostics,
            "code_repairs": [*(row.get("code_repairs") or ()), {
                "rule_version": proof.get("rule_version", VERSION), "code": REBIND_DIAGNOSTIC, "source_proof": proof,
                "original_review_status": row["review_status"], "original_review_reason": row.get("review_reason"),
                "original_diagnostics": list(row.get("diagnostics") or ()),
            }]}


def reconcile(rows, pages, pdf, digest, active, *, alternate_pages=None, with_short_context=False):
    selected = [row for row in rows if row["page_number"] in active and row["page_number"] in pages
                and (candidate(row) or (with_short_context and contextual_short_candidate(row)))]
    if not selected:
        return rows, []
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Chapter divider source differs from the original report")
    changed, removed, page_cache = {}, {}, {}
    with PYMUPDF_LOCK, pymupdf.open(path) as original:
        numbers = {row["page_number"] for row in selected}
        covered = {
            number: context for number in numbers if 1 <= number <= len(original)
            if (context := _cover_context(original[number - 1], ARTWORK, HEADINGS))
        }
        page_cache.update({("cover", number): context for number, context in covered.items()})
        hidden = [row for row in selected
                  if row["page_number"] in covered
                  and normalize_binding_text(row["quote"]) in covered[row["page_number"]][1]]
        if not hidden:
            return rows, []
        scope = DividerQuoteScope(original, active if alternate_pages is None else alternate_pages, pages, page_cache)
        for row in hidden:
            evaluate_candidate = evaluate if candidate(row) else evaluate_short_context
            if proof := evaluate_candidate(row, pages[row["page_number"]], original, scope, page_cache):
                if proof["quote_scope"]["alternate_matches"]:
                    changed[row["item_id"]] = pending(row, proof)
                else:
                    removed[row["item_id"]] = proof
    return [changed.get(row["item_id"], row) for row in rows if row["item_id"] not in removed], list(removed.values())
