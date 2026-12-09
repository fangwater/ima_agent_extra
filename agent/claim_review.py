"""Replay narrow, source-bound changes before ordinary claim admission."""
from collections import Counter, defaultdict
from contextlib import ExitStack
from functools import cache
import json

from . import (
    comparison_claim_recovery, fact_claim_recovery, outlook_claim_cells, period_claim_recovery,
    qualitative_fact_recovery, quote_claim_recovery, spread_claim_recovery, table_comparison_claim, view_claim_recovery,
)
from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import REPORT_EDITION_VERSION, active_report_edition_pages, compact_text
from .page_field_evidence import CLAIM_REVIEW_VERSIONS, V3_VERSION as VERSION, V4_VERSION, V5_VERSION, V6_VERSION, V7_VERSION, V8_VERSION, V9_VERSION, V10_VERSION
from .paths import local_path, sha256

FIELDS = {
    key: tuple(page_extraction_schema()["properties"][key]["items"]["properties"])
    for key in ("facts", "views")
}
INTERVAL_DIAGNOSTICS = {"range_requires_bound_endpoints", "range_cannot_have_scalar_value"}


def _claim_key(row, kind):
    return json.dumps([row.get(k) for k in FIELDS[kind]], ensure_ascii=False)


def _review_item(row, kind, page, sha, options, source, pages, *, version=VERSION, cost_index=None):
    diagnostics = row["diagnostics"]
    raw = {field: row.get(field) for field in FIELDS[kind]}
    current = row
    steps = []

    def check(fields, reason, *, cell_evidence=None, interval=None, comparison_frequency=None):
        nonlocal current, raw
        if not set(fields) <= set(raw):
            raise ValueError("Repair proposed a non-extraction field")
        proposal = {**raw, **fields}
        checking_page = {**page, "extended_claim_version": version} if version != VERSION else page
        if interval is not None:
            checking_page = {**checking_page, "reviewed_interval": interval, "reviewed_interval_fields": proposal}
        if comparison_frequency:
            checking_page = {**checking_page, "reviewed_frequency": comparison_frequency, "reviewed_frequency_fields": proposal}
        if cell_evidence is not None:
            checking_page = {**checking_page, "reviewed_cell_fields": proposal, "reviewed_cell_kind": kind,
                             "reviewed_cell_evidence": cell_evidence}
        checked, = project_page_extraction({kind: [proposal]}, checking_page, sha, **options)[kind]
        delta = {key: value for key, value in fields.items() if value != raw[key]}
        step = {"rule": reason, "from": {key: raw[key] for key in delta}, "to": delta,
                "diagnostics": checked["diagnostics"]}
        steps.append(step)
        if any(checked.get(key) != proposal.get(key) for key in raw):
            step["blocked"] = "other_claim_fields_changed"
            return False
        if not (checked.get("evidence") or {}).get("bboxes"):
            step["blocked"] = "no_bound_coordinates"
            return False
        if cell_evidence is not None:
            if any(checked["evidence"].get(k) != v for k, v in cell_evidence.items()):
                step["blocked"] = "table_evidence_changed"
                return False
            step["original_binding"] = row.get("evidence")
        elif row.get("evidence") and proposal["quote"] == row["quote"]:
            if any(checked["evidence"].get(k) != row["evidence"].get(k)
                   for k in ("block_ids", "bboxes", "matched_text", "source_kind")):
                step["blocked"] = "binding_changed"
                return False
        current, raw = checked, proposal
        return True

    if version in {V6_VERSION, V7_VERSION, V8_VERSION, V9_VERSION, V10_VERSION}:
        arguments = (row, row.get("evidence"), page, pages)
        if version == V10_VERSION:
            from . import historical_explicit_narrative_frequency, historical_single_fundamental_view
            rule = historical_single_fundamental_view if kind == "views" else historical_explicit_narrative_frequency
            decision = rule.decision(*arguments)
        elif version == V9_VERSION:
            if kind == "views":
                from . import historical_paired_driver_sections, historical_risk_watch, research_list_exclusion

                decision = (research_list_exclusion.decision(*arguments)
                            or historical_risk_watch.decision(*arguments)
                            or historical_paired_driver_sections.decision(*arguments))
            else:
                decision = None
                if (diagnostics == ["quote_not_found_on_page"] and cost_index and row.get("metric") == "成本"
                        and "冷轧成本" in compact_text(row.get("subject") or "")):
                    index = cost_index()
                    if index is not None:
                        decision = index.decide(row, pages)
                        if decision:
                            page = pages[decision["page_number"]]
                elif ("comparison_frequency_not_explicit" in diagnostics
                      and (row.get("evidence") or {}).get("source_kind") == "table_row" and source() is not None):
                    from . import historical_layout_comparison

                    decision = historical_layout_comparison.decision(row, page, pages, source()[page["page_number"] - 1])
                    if decision:
                        page = decision.pop("validation_page")
        elif version == V8_VERSION:
            from . import historical_forward_price_view, historical_printed_comparison, historical_warrant_levels, period_rating_table

            if kind == "facts":
                decision = historical_printed_comparison.decision(*arguments)
                if (not decision and row.get("diagnostics") == ["quote_not_found_on_page"]
                        and "仓单" in (row.get("statement") or "")):
                    from .luna_digest_v2_router import bind_quote_to_page

                    binding = bind_quote_to_page(row["quote"], page)
                    if not binding:
                        receipt = quote_claim_recovery.recover_proof(row, page, kind)
                        if not receipt and source() is not None:
                            native = quote_claim_recovery.recover_native_page(row, page, kind, source()[page["page_number"]-1])
                            if native:
                                page, receipt = native
                        binding = receipt["evidence"] if receipt else None
                    decision = historical_warrant_levels.decision(row, binding, page, pages)
            else:
                decision = historical_forward_price_view.decision(*arguments)
                if not decision and period_rating_table.plausible(row) and source() is not None:
                    decision = period_rating_table.decision(*arguments, source()[page["page_number"]-1])
        elif version == V7_VERSION:
            from . import historical_option_comparison, historical_parenthetical_delta, historical_view_reconstruct

            decision = (historical_option_comparison.decision(*arguments) or historical_parenthetical_delta.decision(*arguments)
                        if kind == "facts" else historical_view_reconstruct.decision(*arguments))
        else:
            from . import historical_fact_fields, historical_non_price_clauses, historical_quote_fact_fields, historical_view_fields

            primary, secondary = ((historical_fact_fields, historical_quote_fact_fields) if kind == "facts"
                                  else (historical_view_fields, historical_non_price_clauses))
            decision = primary.decision(*arguments) or secondary.decision(*arguments)
        if not decision:
            return None, None, steps
        proof = decision.get("evidence") or {}
        if proof.get("page_number") != page["page_number"] or not proof.get("bboxes") or not proof.get("block_ids"):
            return None, None, [{"blocked": "field_evidence_not_located"}]
        trace = {k: v for k,v in decision.items() if k != "fields"}
        if decision.get("exclusion"):
            if kind != "views" or decision.get("fields"):
                raise ValueError("Conflicting semantic disposition")
            steps.append({"rule": decision["rule"], "source_proof": trace})
            entry = {"item": row, "reason": decision["exclusion"], "evidence": proof, "rule_version": version}
            if version == V9_VERSION:
                entry["proof"] = trace
            return None, entry, steps
        if not check(decision["fields"], decision["rule"], interval=decision.get("interval"),
                     comparison_frequency=decision.get("comparison_frequency")) or current["diagnostics"]:
            return None, None, steps
        if version in (V9_VERSION, V10_VERSION) and any(proof.get(key) != current["evidence"].get(key)
                                         for key in ("page_number", "source_kind", "block_ids", "bboxes", "matched_text")):
            steps[-1]["blocked"] = "source_rebinding_differs"
            return None, None, steps
        steps[-1]["source_proof"] = trace
        return _record_change(row, current, steps, version), None, steps

    if version == V5_VERSION:
        if kind != "facts" or not INTERVAL_DIAGNOSTICS.intersection(diagnostics):
            return None, None, steps
        from . import bound_interval_claim, section_technical_levels
        decision = (bound_interval_claim.decision(row, row.get("evidence"), page, pages)
                    or section_technical_levels.decision(row, row.get("evidence"), page, pages))
        if not decision:
            return None, None, steps
        section = decision["evidence"] if decision["rule"] == "dated_contract_technical_level" else None
        if not check(decision["fields"], decision["rule"], interval=decision.get("interval"), cell_evidence=section) or current["diagnostics"]:
            return None, None, steps
        steps[-1]["source_proof"] = {k: v for k, v in decision.items() if k != "fields"}
        return _record_change(row, current, steps, version), None, steps

    if version == V4_VERSION:
        from . import continued_claim_evidence, verbatim_fact_fields, verbatim_view_fields
        proof = None
        if "quote_not_found_on_page" in diagnostics:
            recovered = continued_claim_evidence.recover(row, kind, page, pages, source)
            if not recovered:
                return None, None, steps
            fields, proof = recovered
            rule = "source_quotation_and_claim"
        elif kind == "facts":
            decision = verbatim_fact_fields.decision(row, row.get("evidence"), page, pages)
            if not decision:
                return None, None, steps
            fields, rule = decision["fields"], decision["rule"]
        else:
            fields = verbatim_view_fields.recover(row, row.get("evidence"), page, pages)
            if not fields:
                return None, None, steps
            rule = "verbatim_outlook_fields"
        if not check(fields, rule, cell_evidence=proof) or current["diagnostics"]:
            return None, None, steps
        if kind == "facts" and "quote_not_found_on_page" not in diagnostics:
            steps[-1]["source_proof"] = {k: v for k, v in decision.items() if k != "fields"}
        return _record_change(row, current, steps, V4_VERSION), None, steps

    if "quote_not_found_on_page" in diagnostics:
        proof = quote_claim_recovery.recover_proof(raw, page, kind)
        rule = "verbatim_quote_recovery"
        if proof is None:
            quote = compact_text(raw["quote"] or "")
            body = compact_text("".join(b.get("text") or "" for b in page.get("blocks", [])))
            if len(quote) < 12 or quote[:5] not in body or quote[-5:] not in body:
                return None, None, steps
            doc = source()
            hit = quote_claim_recovery.recover_native_page(
                raw, page, kind, doc[page["page_number"] - 1]
            ) if doc is not None else None
            if hit is None:
                return None, None, steps
            page, proof = hit
            rule = "native_pdf_reading_order"
        if not check({"quote": proof["quote"]}, rule):
            return None, None, steps
    if (kind == "facts" and set(current["diagnostics"]) & {
            "comparison_frequency_not_explicit", "comparison_basis_text_not_in_bound_evidence"}
            and (current.get("evidence") or {}).get("source_kind") in {"ocr_adjacent_lines", "ocr_column_lines"}
            and any(line.get("text", "").strip() == "指标" for line in page.get("ocr", {}).get("lines", []))):
        doc = source()
        cell = table_comparison_claim.recover(
            current, current["evidence"], page, doc[page["page_number"] - 1]
        ) if doc is not None else None
        if cell and not check(cell[0], "dated_contract_comparison_table", cell_evidence=cell[1]):
            return None, None, steps
    if (kind == "views" and current["diagnostics"] == ["price_label_without_view_context"]
            and current.get("horizon_bucket") in {"short_term", "unspecified"}
            and outlook_claim_cells.is_candidate_page(page)):
        doc = source()
        cell = outlook_claim_cells.recover(current, page, doc[page["page_number"] - 1]) if doc is not None else None
        if cell and not check(cell[0], "source_product_outlook_cell", cell_evidence=cell[1]):
            return None, None, steps
    if current["diagnostics"]:
        if kind == "facts":
            arguments = (current, current.get("evidence"), page, current["diagnostics"])
            fields = period_claim_recovery.recover(*arguments)
            complete_proof = bool(fields)
            if not fields:
                comparison = comparison_claim_recovery.recover(*arguments)
                if comparison:
                    fields, expanded_quote = comparison
                    fields = {**fields, "quote": expanded_quote}
                    complete_proof = True
                else:
                    fields = fact_claim_recovery.recover(*arguments) or qualitative_fact_recovery.recover(*arguments)
            exclusion = None
        else:
            arguments = (current, current.get("evidence"), page, current["diagnostics"])
            fields, exclusion = view_claim_recovery.recover(*arguments)
            if not fields and not exclusion:
                fields = spread_claim_recovery.recovery(*arguments)
        if exclusion and not fields and (current.get("evidence") or {}).get("bboxes"):
            return None, {"item": row, "reason": exclusion, "evidence": current["evidence"],
                          "rule_version": VERSION}, steps
        caption = (kind == "views" and "footnote_not_analyst_view" in current["diagnostics"]
                   and view_claim_recovery.caption_claim_supported(current, current.get("evidence"), page))
        spread = (kind == "views" and "spread_leg_not_in_bound_evidence" in current["diagnostics"]
                  and spread_claim_recovery.supported_strategy(current, current.get("evidence"), page))
        if fields or caption or spread:
            if not check(fields, "bound_fact_fields" if kind == "facts" else "bound_view_fields"):
                return None, None, steps
            if kind == "facts" and not complete_proof and not fact_claim_recovery.supported_metadata(current, page, pages):
                steps.append({"blocked": "source_entity_date_or_attribution_unproved"})
                return None, None, steps
    if not steps or current["diagnostics"]:
        return None, None, steps
    if "quote_not_found_on_page" in diagnostics:
        from .quote_claim_semantics import supported
        if not supported(current, page, kind):
            steps.append({"blocked": "claim_not_proved_by_recovered_quote", "evidence": current["evidence"]})
            return None, None, steps
    return _record_change(row, current, steps, VERSION), None, steps


def _record_change(row, current, steps, version):
    trace = {"code": "source_checked_claim_recovery", "rule_version": version, "steps": steps}
    repairs = [*(row.get("code_repairs") or []), trace]
    result = {**current, "item_id": row["item_id"], "code_repairs": repairs,
              "evidence": {**current["evidence"], "code_repairs": repairs}}
    return result


def review_document(facts, views, route, sha, options, *, pdf=None, admitted=False, audit=False,
                    cross=False, version=VERSION, locate_missing=True, preserve_canonical=False):
    if version not in CLAIM_REVIEW_VERSIONS:
        raise ValueError("Unrecognized pending claim rule")
    if route.get("pdf_sha256") != sha or route.get("report_edition_version") != REPORT_EDITION_VERSION:
        raise ValueError("Pending review requires the archived edition and source PDF")
    sources = build_pages_from_route(route)[0]
    pages = active_report_edition_pages(sources, route, REPORT_EDITION_VERSION)
    for page in pages.values():
        page.update(page_field_version=VERSION, pending_claim_review=VERSION)
    result = {"facts": [], "views": [], "exclusions": [], "audit": []}
    with ExitStack() as stack:
        doc = None
        def source():
            nonlocal doc
            if doc is None and pdf is not None:
                import pymupdf
                from .prepare import PYMUPDF_LOCK
                path = local_path(pdf)
                if sha256(path) != sha:
                    raise ValueError("Claim review PDF differs from its route")
                stack.enter_context(PYMUPDF_LOCK)
                doc = stack.enter_context(pymupdf.open(path))
            return doc

        @cache
        def cost_index():
            from .historical_stainless_cost_levels import OriginalCostIndex
            doc = source()
            return OriginalCostIndex(doc) if doc is not None else None

        texts = None
        for kind, items in (("facts", facts), ("views", views)):
            def observed_value(i):
                value_field = "raw_value_text" if version == V5_VERSION and i.get("value") is None else "value"
                return tuple(compact_text(str(i.get(k) or "")) for k in ("subject", "quote", value_field, "unit"))

            represented = {observed_value(i) for i in items if kind == "facts" and not i.get("diagnostics")}
            occupied = Counter(_claim_key(i, kind) for i in items if not i.get("diagnostics"))
            for item in items:
                if item["review_status"] != "needs_code_repair" or not item.get("diagnostics"):
                    result[kind].append(item)
                    continue
                page = pages.get(item["page_number"])
                change, exclusion, steps = (
                    _review_item(item, kind, page, sha, options, source, pages, version=version, cost_index=cost_index) if page else (None, None, [])
                )
                same_value = (version != VERSION and change and kind == "facts"
                              and (change.get("value") is not None or version == V5_VERSION and change.get("measure_type") == "range")
                              and observed_value(change) in represented)
                if change and (occupied[_claim_key(change, kind)] or same_value):
                    steps = [*steps, {"blocked": "already_represented_claim"}]
                    change = None
                if change:
                    if kind == "facts":
                        represented.add(observed_value(change))
                    occupied[_claim_key(change, kind)] += 1
                    if admitted:
                        change.update(review_status="code_validated", review_reason=version)
                    result[kind].append(change)
                elif exclusion:
                    result["exclusions"].append(exclusion)
                else:
                    result[kind].append(item)
                if audit:
                    note = {
                        "item_id": item["item_id"], "kind": kind, "page": item["page_number"],
                        "outcome": "repaired" if change else "excluded" if exclusion else "unresolved",
                        "diagnostics": item["diagnostics"], "steps": steps,
                        "original_fields": {k: item.get(k) for k in FIELDS[kind]},
                        "original_evidence": item.get("evidence"),
                        "new_evidence": change.get("evidence") if change else None,
                        "exclusion": exclusion["reason"] if exclusion else None,
                    }
                    if locate_missing and "quote_not_found_on_page" in item["diagnostics"] and source() is not None:
                        if texts is None:
                            texts = [compact_text(p.get_text()) for p in doc]
                        quote = compact_text(item["quote"] or "")
                        from .triage_page_quotes import near_ocr_lines
                        lines = ((page or {}).get("ocr") or {}).get("lines", [])
                        note["declared_page_ocr"] = {
                            "line_count": len(lines),
                            "exact": [line for line in lines if quote and quote in compact_text(line.get("text") or "")],
                            "single_glyph_candidates": near_ocr_lines(item["quote"] or "", lines),
                        }
                        if version in {V4_VERSION, V5_VERSION, V6_VERSION, V7_VERSION, V8_VERSION, V9_VERSION, V10_VERSION} and not change:
                            from .continued_claim_evidence import locate
                            continuation = locate(item, kind, page, pages, source)
                            if continuation:
                                note["cross_page_location"] = continuation
                                note["steps"] = [*steps, {"blocked": "continued_quote_claim_fields_unproved"}]
                        note["physical_pdf_exact_hits"] = [
                            {"page": n, "count": t.count(quote), "active": n in pages}
                            for n, t in enumerate(texts, 1) if quote and quote in t
                        ]
                    if change is None and exclusion is None and not note["steps"]:
                        if page is None:
                            blocker = "page_outside_current_edition"
                        elif "quote_not_found_on_page" in item["diagnostics"]:
                            blocker = "no_unique_equivalent_source_span"
                        else:
                            blocker = "no_supported_field_patch"
                        note["steps"] = [{"blocked": blocker, "diagnostics": item["diagnostics"]}]
                    result["audit"].append(note)
    if admitted and version == V9_VERSION:
        merge_view_copies(result, pages)
    if cross:
        from .cross_page_claim_recovery import apply_review
        apply_review(result, pages, sha, options, pdf, admitted=admitted, preserve_canonical=preserve_canonical)
    if admitted and version == V5_VERSION:
        merge_interval_summaries(result, {r["item_id"]: r for r in facts if r.get("diagnostics")})
    return result


def review_historical_document(facts, views, route, sha, options, *, pdf, audit, version, admitted=True):
    """Replay each source-bound claim pass on the archived rows and retain the per-item dispositions."""
    if version not in (V6_VERSION, V7_VERSION, V8_VERSION, V9_VERSION, V10_VERSION):
        raise ValueError("Unsupported historical claim policy")
    notes = {}
    duplicates, exclusions = [], []
    for rule in CLAIM_REVIEW_VERSIONS[:CLAIM_REVIEW_VERSIONS.index(version)+1]:
        reviewed = review_document(
            facts, views, route, sha, options, pdf=pdf, admitted=admitted, audit=audit,
            cross=rule == VERSION, version=rule, locate_missing=rule == version, preserve_canonical=True,
        )
        facts, views = reviewed["facts"], reviewed["views"]
        duplicates.extend(reviewed.get("duplicates", []))
        exclusions.extend(reviewed["exclusions"])
        if audit:
            for note in reviewed["audit"]:
                iid = note["item_id"]
                previous = notes.get(iid)
                if previous:
                    prior_steps = [step for step in previous["steps"] if step.get("blocked") not in
                                   {"no_supported_field_patch", "no_unique_equivalent_source_span", "page_outside_current_edition"}]
                    note["steps"] = prior_steps + note["steps"]
                notes[iid] = note
    return {"facts": facts, "views": views, "exclusions": exclusions, "duplicates": duplicates, "audit": list(notes.values())}


def merge_view_copies(result, pages):
    """Keep the admitted original when another view provably refers to the very same passage."""
    from .historical_exact_claim_duplicates import decision

    by_page = defaultdict(list)
    for view in result["views"]:
        if view["review_status"] in {"verified", "code_validated"} and not view.get("diagnostics"):
            by_page[view["page_number"]].append(view)
    notes = {n["item_id"]: n for n in result.get("audit", ())}
    retained = []
    for item in result["views"]:
        candidates = by_page.get(item["page_number"])
        if candidates and "quote_not_found_on_page" in (item.get("diagnostics") or ()):
            # Filter on inexpensive fields before rebinding a PDF or OCR span.
            candidates = [v for v in candidates if item.get("statement") == v.get("statement")
                          and item.get("target_product") == v.get("target_product")]
            proof = decision(item, candidates, "views", pages) if candidates else None
            if proof:
                exclusion = {"item": item, "reason": "same_page_duplicate_view", "rule_version": V9_VERSION,
                             "canonical_item_id": proof["canonical_item_id"], "proof": proof,
                             "evidence": proof["pending_evidence"]}
                result["exclusions"].append(exclusion)
                if item["item_id"] in notes:
                    note = notes[item["item_id"]]
                    note.update(outcome="excluded", exclusion=exclusion["reason"], new_evidence=exclusion["evidence"])
                    note["steps"].append({"rule": proof["rule"], "source_proof": proof})
                continue
        retained.append(item)
    result["views"] = retained


def merge_interval_summaries(result, original_pending):
    """Link a repeated report-summary range to the admitted calculation in the same PDF."""
    groups = defaultdict(lambda: defaultdict(list))
    for fact in result["facts"]:
        if fact["review_status"] not in {"code_validated", "verified"} or fact.get("diagnostics"):
            continue
        for trace in reversed(fact.get("code_repairs") or []):
            if trace.get("rule_version") != V5_VERSION:
                continue
            for step in trace.get("steps", []):
                proof = step.get("source_proof") or {}
                if proof.get("scope_key") and proof.get("scope_source") in {"summary", "formula"}:
                    key = json.dumps([proof["scope_key"], proof["interval"]], ensure_ascii=False, sort_keys=True)
                    groups[key][proof["scope_source"]].append((fact, proof))
            break
    notes = {note["item_id"]: note for note in result.get("audit", [])}
    merged = set()
    for group in groups.values():
        if len(group["summary"]) != 1 or len(group["formula"]) != 1:
            continue
        summary, source = group["summary"][0]
        canonical, formula = group["formula"][0]
        iid = summary["item_id"]
        if iid not in original_pending or summary["page_number"] == canonical["page_number"]:
            continue
        link = {"rule": "same_report_summary_and_formula", "canonical_item_id": canonical["item_id"],
                "canonical_page": canonical["page_number"], "scope_key": source["scope_key"],
                "interval": source["interval"], "summary_evidence": source["evidence"],
                "formula_evidence": formula["evidence"]}
        result.setdefault("duplicates", []).append({
            "item": original_pending[iid], "canonical_item_id": canonical["item_id"],
            "canonical_page": canonical["page_number"], "rule_version": V5_VERSION,
            "evidence": formula["evidence"], "proof": link,
        })
        if iid in notes:
            notes[iid].update(outcome="duplicate", new_evidence=formula["evidence"])
            notes[iid]["steps"].append(link)
        merged.add(iid)
    if merged:
        result["facts"] = [f for f in result["facts"] if f["item_id"] not in merged]


def review_extraction_claims(facts, views, route, sha, options, *, pdf, version, cross=False):
    """Run the frozen passes in order for new extractions and receipt replay."""
    if version not in CLAIM_REVIEW_VERSIONS:
        raise ValueError("Unsupported extraction claim rule")
    exclusions = []
    original_pending = {}
    for rule in CLAIM_REVIEW_VERSIONS:
        if rule == V5_VERSION:
            original_pending = {fact["item_id"]: fact for fact in facts
                                if INTERVAL_DIAGNOSTICS.intersection(fact.get("diagnostics") or ())}
        before_views = views
        reviewed = review_document(facts, views, route, sha, options, pdf=pdf,
                                   version=rule, cross=cross and rule == VERSION)
        facts, views = reviewed["facts"], reviewed["views"]
        if rule == V9_VERSION and cross and reviewed["exclusions"]:
            # An independent-review run retains the pending originals.
            removed = {e["item"]["item_id"]: e["item"] for e in reviewed["exclusions"]}
            by_id = {v["item_id"]: v for v in views}
            views = [by_id.get(v["item_id"], removed.get(v["item_id"])) for v in before_views]
        else:
            exclusions.extend(reviewed["exclusions"])
        if rule == version:
            break
    return facts, views, exclusions, original_pending
