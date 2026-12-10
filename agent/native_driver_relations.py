"""Apply additional source-bound readings after the frozen native coverage policies."""

from hashlib import sha256 as hash_bytes
import re

import pymupdf

from . import native_driver_projection as original, native_driver_coverage as previous
from . import native_driver_families as families, native_cited_families_v3
from . import (
    native_metric_relations_v4,
    native_price_relations_v4,
    native_original_context_v4,
    native_terminal_outlooks_v4,
)
from .historical_view_fields import _text
from .luna_digest_v2_contract import VIEW_GUARD_V10, project_page_extraction
from .native_driver_coverage_review import scope_lines
from .native_driver_eligibility import eligible_state
from . import native_author_layouts_v4, native_product_digest_rows_v4, native_physical_price_channels_v4
from .native_original_context_v4 import prove_byline
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "native-driver-relations-v4"
RULES = (
    native_price_relations_v4,
    native_physical_price_channels_v4,
    native_terminal_outlooks_v4,
    native_metric_relations_v4,
    native_original_context_v4,
    native_product_digest_rows_v4,
)


def screen_rules(row, products):
    if not eligible_state(row) or original.has_receipt(row):
        return [], {"eligibility": "outside_unresolved_driver_scope"}
    rules, misses = [], {}
    for rule in RULES:
        reason, matched = rule.surface(row, products)
        if matched:
            rules.append(rule)
        else:
            misses[rule.VERSION] = reason
    # Unresolved named writers can acquire new original-page evidence while
    # retaining a previously supported semantic reading.
    if row.get("attribution_name"):
        prior, _ = families.screen_rules(row, products)
        rules.extend(prior)
    return rules, misses


def applicable(row, products):
    return screen_rules(row, products)[0]


def _resolved_metric_objects(proven, row):
    """A named metric refines a product-only reading of the identical printed row."""
    detailed = next((p for rule, p in proven if rule is native_metric_relations_v4), None)
    if not detailed or detailed["fields"]["metric_direction"] == "unknown":
        return proven
    fields = detailed["fields"]
    semantics = detailed["semantics"]
    if (
        fields["subject"] != semantics["object"]
        or fields["subject"] not in _text(fields["quote"])
        or detailed["layout"].get("kind") != native_product_digest_rows_v4.KIND
    ):
        return proven
    kept = []
    for rule, proof in proven:
        if rule is native_product_digest_rows_v4:
            other = proof["fields"]
            if (
                proof["source_evidence"] == detailed["source_evidence"]
                and other["subject"] == row["target_product"]
                and other["metric_direction"] == "unknown"
                and fields
                == {**other, "subject": fields["subject"], "metric_direction": fields["metric_direction"]}
            ):
                continue
        kept.append((rule, proof))
    return kept


def proposal(row, page, physical, products, digest, *, active):
    rules = applicable(row, products)
    if not rules:
        return "no_supported_source_reading", None
    reason = "no_bound_source_reading"
    proven = []
    for rule in rules:
        reason, decision = rule.analyze(row, page, physical, products)
        if decision:
            proven.append((rule, decision))
    if not proven:
        return reason, None
    proven = _resolved_metric_objects(proven, row)
    if len(proven) > 1:
        # Multiple implementations may prove the same interpretation. Never
        # choose between distinct outcomes by registry order or regex length.
        fields = [
            {key: decision["fields"].get(key, row.get(key)) for key in original._FIELDS}
            for _, decision in proven
        ]
        if any(candidate != fields[0] for candidate in fields[1:]):
            return "competing_source_interpretations", None
    rule, proof = proven[0]
    if (
        proof.get("admission") is not False
        or proof["rule_version"] != rule.VERSION
        or proof["fields"].keys() - set(original._FIELDS)
    ):
        raise ValueError("Unexpected native coverage decision")
    fields = {**{k: row.get(k) for k in original._FIELDS}, **proof["fields"]}
    axes = (
        "topic_slot",
        "stance_type",
        "price_direction",
        "price_implication",
        "price_level",
        "metric_direction",
        "direction",
    )
    if row.get("review_status") == "ready_for_review" and all(row.get(k) == fields[k] for k in axes):
        return "existing_price_and_metric_fields_agree", None
    # A foreign outright quote cannot stand in for the local commodity series.
    # A foreign supply premise with a separately named domestic outcome is valid.
    if fields["price_implication"] not in (None, "unknown") and re.match(
        r"国际(?:糖|棉|油|铜|铝|锌|锡|金|银|镍|铅)价|美盘|外盘|伦敦[金银铜铝锌镍]|(?:LME|CBOT|COMEX|ICE)期?",
        _text(fields["subject"]),
        re.I,
    ):
        return "explicit_distinct_foreign_price_market", None
    issue = previous.scope_issue(row, fields, proof)
    if issue:
        return issue, None
    if fields == {k: row.get(k) for k in original._FIELDS}:
        return "no_extraction_fields_changed", None
    (projected,) = project_page_extraction(
        {"views": [fields]},
        page,
        digest,
        report_products=products,
        view_guard_version=VIEW_GUARD_V10,
        apply_evidence_repairs=False,
    )["views"]
    if projected["diagnostics"] or projected["review_status"] != "ready_for_review":
        return "projection:" + ",".join(projected["diagnostics"]), None
    if any(projected.get(k) != value for k, value in fields.items()):
        return "reprojected_fields_differ", None
    bound = projected["evidence"]
    archived = row["evidence"]
    if bound != proof.get("source_evidence", archived):
        return "reprojected_evidence_differs", None
    if bound != archived and (
        proof.get("archived_evidence") != archived
        or not set(bound["block_ids"]).intersection(archived["block_ids"])
        or _text(row["quote"]).rstrip("。！？!?") not in _text(fields["quote"])
    ):
        return "unprovable_quote_extension", None
    lines = original.painted_binding(physical, bound, fields["quote"])
    if not lines:
        return "original_painted_quote_unproved", None
    byline = None
    if row.get("attribution_name"):
        if row.get("attribution_kind") == "cited_source":
            speaker = proof.get("speaker_proof") or {}
            if (
                rule != native_cited_families_v3
                or speaker.get("role") != "cited_source"
                or speaker.get("name") != row["attribution_name"]
                or speaker.get("support_pages") != [row["page_number"]]
                or not speaker.get("lines")
                or not speaker.get("reporting_verb")
                or _text(speaker["literal"]) not in _text(fields["quote"])
            ):
                return "external_speaker_not_bound_to_original", None
            # The independent-review source retains one attribution slot for
            # every named speaker. The role distinguishes citations from writers.
            byline = speaker
        else:
            byline = prove_byline(row, physical, active) or native_author_layouts_v4.prove(
                row, physical, active
            )
        if not byline:
            return "specific_author_not_bound_to_original", None
    numbers = sorted({row["page_number"], *((byline or {}).get("support_pages", ()))})
    # These fields are the original independent-review protocol. Pin the new
    # decision separately so prior requests and their hashes stay reproducible.
    source = {
        "version": original.VERSION,
        "projection_version": VERSION,
        "pdf_sha256": digest,
        "page_number": row["page_number"],
        "rule": rule.VERSION,
        "byline": byline,
        "page_images": {
            str(n): hash_bytes(original._render(physical.parent[n - 1])).hexdigest() for n in numbers
        },
        "visible_lines": lines,
        "decision": proof,
        "fields": fields,
        "evidence": bound,
        "admission": False,
    }
    scope_numbers = {line["page_number"] for line in scope_lines(proof)}
    if not scope_numbers <= set(active):
        return "product_scope_outside_active_edition", None
    source["scope_page_images"] = {
        str(n): source["page_images"].get(str(n))
        or hash_bytes(original._render(physical.parent[n - 1])).hexdigest()
        for n in sorted(scope_numbers)
    }
    step = {
        "rule_version": original.VERSION,
        "source": source,
        "original_diagnostics": row["diagnostics"],
        "previous_fields": {k: row.get(k) for k in proof["fields"]},
    }
    return "source_bound", {
        **row,
        **projected,
        "item_id": row["item_id"],
        "review_status": "review_required",
        "review_reason": original.REASON,
        "diagnostics": [original.pending_diagnostic(fields)],
        "code_repairs": [*row.get("code_repairs", ()), step],
    }


def reconcile(rows, pages, pdf, digest, products):
    selected = [row for row in rows if row["page_number"] in pages and applicable(row, products)]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Native coverage original PDF checksum differs")
    edits = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as document:
        for row in selected:
            page = row["page_number"]
            if 1 <= page <= len(document):
                _, result = proposal(
                    row, pages[page], document[page - 1], products, digest, active=pages.keys()
                )
                if result:
                    edits[row["item_id"]] = result
    unique = previous.unique_claims(rows, edits)
    return [unique.get(row["item_id"], row) for row in rows]


def review_dependencies(rows):
    rows = list(rows)
    names = set(families.review_dependencies(rows))
    current = [r for r in rows if r["code_repairs"][-1]["source"].get("projection_version") == VERSION]
    if current:
        # All earlier stages run before v4. Hash their actual implementations
        # even when a later rule is the one that finally establishes the reading.
        for rule in (*original._RULES, *previous.RULES, *families.RULES, *RULES):
            names.add(rule.__name__.split(".")[-1])
        names.update(
            (
                "historical_native_driver_coverage",
                "native_driver_coverage",
                "native_driver_coverage_review",
                "historical_native_driver_families",
                "native_driver_families",
                "native_coverage_byline",
                "native_family_paragraphs_v3",
                "native_paragraph_owner_v3",
                "native_source_byline_v3",
                "native_source_scope_v3",
                "native_scope_binding",
                "native_single_report_scope_v2",
                "native_inline_chapter_scope",
                "bound_interval_claim",
                "native_driver_relations",
                "historical_native_driver_relations",
                "native_author_layouts_v4",
            )
        )
    return sorted(names)
