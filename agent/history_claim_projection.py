"""Project historical pending claims without rewriting extraction provenance."""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from . import page_field_evidence
from .luna_digest_v2_contract import (
    NON_PRICE_DIRECTION_REPAIR_V2,
    NON_PRICE_DIRECTION_REPAIR_VERSION,
    VIEW_GUARD_V10,
    VIEW_GUARD_VERSIONS,
    page_extraction_schema,
)
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import (
    REPORT_EDITION_VERSION,
    _DAILY_MASTHEAD_CUE,
    _detect_historical_daily_rolloff,
    _extract_header_date_and_masthead,
    active_report_edition_pages,
)
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, relative, sha256

VERSION = "history-claim-projection-v1"
REVIEW_VERSION = page_field_evidence.V10_VERSION
_REVIEW_VERSIONS = (page_field_evidence.V6_VERSION, page_field_evidence.V7_VERSION, page_field_evidence.V8_VERSION, page_field_evidence.V9_VERSION, page_field_evidence.V10_VERSION)
EDITION_ADAPTER = "historical-archived-edition-v1"
CONTINUOUS_EDITION_ADAPTER = "historical-archived-edition-v2"
KINDS = ("facts", "views")
_META_KEYS = (
    "revision_projection", "history_claim_projection", "page_field_projection", "view_recovery_projection",
    "non_price_projection", "report_edition_projection",
)
_ROUTE_VERSIONS = {f"luna-digest-v2-router-v{n}" for n in (3, 4, 5, 6)}
_MODES = {
    "partial_item_level", "partial_item_level_text_only", "partial_item_level_text_views_only",
    "partial_item_level_tiered_long",
}
_FIELDS = {
    kind: tuple(page_extraction_schema()["properties"][kind]["items"]["properties"]) for kind in KINDS
}
_HISTORICAL_TAIL = "historical_daily_compilation_tail"
_UNPROVED_EDITION = "historical_edition_unproved"


def _read_archive(path):
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def _fingerprint(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _lineage_meta(bundle):
    return next((bundle[key] for key in _META_KEYS if bundle.get(key)), None)


def _archived_route(path, parent):
    """Find a route through checksum-verified projection ancestry."""
    pinned = set()
    visited = set()
    source_hash = parent["pdf_sha256"]
    while path not in visited:
        visited.add(path)
        meta = _lineage_meta(parent)
        if meta and meta.get("route_sha256"):
            pinned.add(meta["route_sha256"])
        sibling = path.with_name("route.json")
        if sibling.is_file():
            route, digest = _read_archive(local_path(sibling))
            if pinned - {digest}:
                raise ValueError("Historical route differs from pinned projection ancestry")
            return sibling, route, digest
        if not meta:
            return None
        path = local_path(meta["parent_bundle"], must_exist=False)
        if not path.is_file():
            return None
        parent, digest = _read_archive(path)
        if (digest != meta["parent_sha256"] or parent.get("pdf_sha256") != source_hash
                or compute_run_id(parent) != meta["parent_run"]):
            raise ValueError("Historical route ancestor differs from its immutable identity")
    raise ValueError("Historical route ancestry contains a cycle")


def _page_numbers(route, count):
    for key in ("page_tasks", "table_tasks", "skipped_pages"):
        numbers = [item["page_number"] for item in route.get(key, ())]
        if any(type(number) is not int or not 1 <= number <= count for number in numbers):
            raise ValueError("Historical route refers to a page outside the original PDF")
        if key == "page_tasks" and len(set(numbers)) != len(numbers):
            raise ValueError("Historical route repeats a page task")


def _archived_header(page):
    units = [b for b in page.get("blocks", ()) if b.get("bbox") and b["bbox"][1] <= .24]
    if not units:
        units = [line for line in page.get("ocr", {}).get("lines", ())
                 if line.get("bbox") and line["bbox"][1] <= .24 and not line.get("is_axis_tick")]
    units.sort(key=lambda unit: (round(unit["bbox"][1], 3), unit["bbox"][0]))
    text = "\n".join(unit.get("text", "") for unit in units)
    return {"page_number": page["page_number"], "text": text}


def _edition_probes(pages, raw_texts):
    archive = [_archived_header(pages.get(n, {"page_number": n})) for n in range(1, len(raw_texts) + 1)]
    native = [{"page_number": n, "text": raw} for n, raw in enumerate(raw_texts, 1)]
    for documents in (archive, native):
        for page in documents:
            issue, template = _extract_header_date_and_masthead(page)
            if not issue:
                continue
            if _DAILY_MASTHEAD_CUE.search(template):
                continue
            # A date by itself and a unique daily title in the same header
            # identify one masthead without taking a date out of the body.
            first = [line.strip() for line in page["text"].splitlines() if line.strip()][:6]
            titles = [line for line in first if _DAILY_MASTHEAD_CUE.search(line) and len(line) <= 64]
            if len(titles) == 1 and not _extract_header_date_and_masthead({"text": titles[0]})[0]:
                page["text"] = f"{issue:%Y-%m-%d} {titles[0]}\n{page['text']}"
    return archive, native


def adapt_route(route, pdf, parent):
    """Build the transient effective edition route and auditable page scope."""
    import pymupdf
    from .prepare import PYMUPDF_LOCK

    count = parent["page_count"]
    if type(count) is not int or count < 1 or route.get("page_count") != count or route.get("pdf_sha256") != parent["pdf_sha256"]:
        raise ValueError("Historical route differs from its PDF identity or page count")
    _page_numbers(route, count)
    route_edition = route.get("report_edition_version")
    parent_edition = parent.get("report_edition_version")
    if route_edition not in (None, REPORT_EDITION_VERSION) or parent_edition not in (None, REPORT_EDITION_VERSION):
        raise ValueError("Unrecognized archived report edition policy")
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != count:
            raise ValueError("Historical route page count differs from original PDF")
        raw_texts = [p.get_text("text") for p in source] if route_edition is None and count > 1 else []
    pages, _ = build_pages_from_route(route)
    archived_skips = [dict(skip) for skip in route.get("skipped_pages", ())]
    historical = [
        skip["page_number"] for skip in (*archived_skips, *parent.get("skipped_pages", []))
        if skip.get("reason") == _HISTORICAL_TAIL
    ]
    if any(type(n) is not int or not 2 <= n <= count for n in historical):
        raise ValueError("Historical edition exclusion is outside the PDF")
    blackout_start = None
    provenance = "archived_edition" if route_edition == REPORT_EDITION_VERSION else "historical_original_pdf"
    if raw_texts:
        archive, native = _edition_probes(pages, raw_texts)
        for probe in (archive, native):
            cutoff = _detect_historical_daily_rolloff(probe)
            if cutoff is not None:
                historical.append(cutoff)
        # The two layers may complement each other. Preserve the first
        # recognizable dated header on either representation of each page.
        combined = [
            archived if _extract_header_date_and_masthead(archived)[0] else original
            for archived, original in zip(archive, native)
        ]
        cutoff = _detect_historical_daily_rolloff(combined)
        if cutoff is not None:
            historical.append(cutoff)
        covers = (archive[0]["text"], native[0]["text"])
        daily_cue = any(_DAILY_MASTHEAD_CUE.search(" ".join(text.splitlines()[:6])) for text in covers)
        dated_daily = any(
            stamp and _DAILY_MASTHEAD_CUE.search(template)
            for probe in (archive, native) for stamp, template in [_extract_header_date_and_masthead(probe[0])]
        )
        if not any(text.strip() for text in covers) or (daily_cue and not dated_daily):
            blackout_start = 2
    cutoff = min(historical, default=None)
    reasons = {}
    if cutoff is not None:
        reasons.update({n: _HISTORICAL_TAIL for n in range(cutoff, count + 1)})
    if blackout_start is not None:
        for n in range(blackout_start, count + 1):
            reasons.setdefault(n, _UNPROVED_EDITION)
    skip_keys = {(skip["page_number"], skip.get("reason")) for skip in archived_skips}
    effective = {
        **route,
        "report_edition_version": REPORT_EDITION_VERSION,
        "page_tasks": [task for task in route.get("page_tasks", ()) if task["page_number"] not in reasons],
        "table_tasks": [task for task in route.get("table_tasks", ()) if task["page_number"] not in reasons],
        "skipped_pages": [*archived_skips, *[
            {"page_number": n, "reason": reason} for n, reason in sorted(reasons.items()) if (n, reason) not in skip_keys
        ]],
    }
    active = active_report_edition_pages(pages, effective, REPORT_EDITION_VERSION)
    return effective, {
        "adapter": EDITION_ADAPTER,
        "basis": provenance,
        "archived_edition": route_edition,
        "effective_edition": REPORT_EDITION_VERSION,
        "active_pages": sorted(set(active) - reasons.keys()),
        "blocked_pages": [[n, reason] for n, reason in sorted(reasons.items())],
        "effective_route_sha256": _fingerprint(effective),
    }


def _pending(parent):
    wanted = {}
    for kind in KINDS:
        for item in parent.get(kind, []):
            item_id = item["item_id"]
            if item_id in wanted:
                raise ValueError("Historical parent repeats a pending item ID")
            if item.get("review_status") == "needs_code_repair":
                wanted[item_id] = (kind, item)
    return wanted


def _note(kind, item, blocker=None):
    return {
        "item_id": item["item_id"], "kind": kind, "page": item["page_number"], "outcome": "unresolved",
        "diagnostics": item.get("diagnostics") or [],
        "steps": [{"blocked": blocker}] if blocker else [],
        "original_fields": {name: item.get(name) for name in _FIELDS[kind]},
        "original_evidence": item.get("evidence"),
        "new_evidence": None, "exclusion": None,
    }


def _absence(wanted, blocker, audit, meta):
    return None, [
        {**_note(kind, item, blocker), **meta} for kind, item in wanted.values()
    ] if audit else []


def _review_restored_pages(parent, route, digest, options, *, pdf, audit, review_version, admitted, restored):
    from .claim_review import review_historical_document

    scoped = {
        kind: [deepcopy(item) for item in parent[kind]
               if item.get("review_status") != "needs_code_repair" or item["page_number"] in restored]
        for kind in KINDS
    }
    result = review_historical_document(
        scoped["facts"], scoped["views"], route, digest, options,
        pdf=pdf, audit=audit, version=review_version, admitted=admitted,
    )
    accepted = set()
    for kind in KINDS:
        proposed = {item["item_id"]: item for item in result[kind]}
        if len(proposed) != len(result[kind]) or proposed.keys() - {item["item_id"] for item in parent[kind]}:
            raise ValueError("Continuing issue review changed the archived claim identities")
        retained = []
        for old in parent[kind]:
            item = proposed.get(old["item_id"])
            if (
                old.get("review_status") == "needs_code_repair"
                and old["page_number"] in restored and item is not None and item != old
                and item["page_number"] in restored and not item.get("diagnostics")
                and (item.get("evidence") or {}).get("bboxes")
            ):
                accepted.add(old["item_id"])
                retained.append(item)
            else:
                retained.append(old)
        result[kind] = retained
    for note in result["audit"]:
        if note["outcome"] != "unresolved" and note["item_id"] not in accepted:
            note.update(outcome="unresolved", new_evidence=None, exclusion=None)
            note["steps"].append({"blocked": "continuing_issue_requires_field_proof_on_restored_page"})
    result["exclusions"], result["duplicates"] = [], []
    return result


def project_parent(path, parent_run, products, *, audit=False, version=VERSION, review_version=REVIEW_VERSION,
                   edition_adapter=EDITION_ADAPTER):
    """Build at most one immutable successor and a complete pending-item audit."""
    if (version != VERSION or review_version not in _REVIEW_VERSIONS
            or edition_adapter not in (EDITION_ADAPTER, CONTINUOUS_EDITION_ADAPTER)):
        raise ValueError("Unsupported historical claim projection version")
    path = local_path(path)
    parent, parent_hash = _read_archive(path)
    if compute_run_id(parent) != parent_run:
        raise ValueError("Historical parent ID differs from archived bundle")
    wanted = _pending(parent)
    if not wanted:
        return None, []
    admission = parent.get("admission_mode")
    no_review = isinstance(admission, str) and admission.endswith("_no_review")
    mode = admission.removesuffix("_no_review") if isinstance(admission, str) else None
    provenance = {
        "parent_run": parent_run, "parent_bundle": relative(path), "parent_sha256": parent_hash,
        "pdf_sha256": parent["pdf_sha256"], "parent_admission_mode": admission,
        "parent_view_guard": parent.get("view_guard_version"), "parent_view_repair": parent.get("view_repair_version"),
        "parent_report_edition": parent.get("report_edition_version"), "parent_page_field": parent.get("page_field_version"),
        "review_version": review_version, "effective_view_guard": VIEW_GUARD_V10,
        "effective_view_repair": NON_PRICE_DIRECTION_REPAIR_V2,
    }
    if mode not in _MODES:
        return _absence(wanted, "unknown_historical_admission_mode", audit, provenance)
    if parent.get("view_guard_version") not in (None, *VIEW_GUARD_VERSIONS) or parent.get("view_repair_version") not in (
        None, NON_PRICE_DIRECTION_REPAIR_VERSION, NON_PRICE_DIRECTION_REPAIR_V2
    ):
        return _absence(wanted, "unknown_historical_guard_version", audit, provenance)
    if parent.get("page_field_version") not in (None, *page_field_evidence.VERSIONS):
        return _absence(wanted, "unknown_historical_field_version", audit, provenance)
    prior = parent.get("history_claim_projection")
    if prior and prior.get("review_version") not in _REVIEW_VERSIONS:
        raise ValueError("Unrecognized historical parent review rule")
    source = _archived_route(path, parent)
    if source is None:
        return _absence(wanted, "archived_route_missing", audit, provenance)
    route_path, route, route_hash = source
    provenance.update(route_path=relative(route_path), route_sha256=route_hash)
    if route.get("version") not in _ROUTE_VERSIONS:
        return _absence(wanted, "unsupported_historical_route_version", audit, provenance)
    pdf = local_path(parent["pdf_path"], must_exist=False)
    if not pdf.is_file():
        return _absence(wanted, "original_pdf_missing", audit, provenance)
    digest = parent["pdf_sha256"]
    if sha256(pdf) != digest:
        raise ValueError("Historical original PDF differs from its archived SHA-256")
    if prior and _REVIEW_VERSIONS.index(prior["review_version"]) >= _REVIEW_VERSIONS.index(review_version):
        prior_adapter = (prior.get("edition_scope") or {}).get("adapter", EDITION_ADAPTER)
        if not (
            review_version == prior["review_version"]
            and edition_adapter == CONTINUOUS_EDITION_ADAPTER and prior_adapter == EDITION_ADAPTER
        ):
            if route.get("pdf_sha256") != digest or route.get("page_count") != parent["page_count"]:
                raise ValueError("Historical source route identity differs from archived parent")
            return _absence(wanted, "historical_policy_already_replayed", audit, provenance)
    effective, edition = adapt_route(route, pdf, parent)
    if review_version in (page_field_evidence.V9_VERSION, page_field_evidence.V10_VERSION):
        from .historical_same_issue_pages import restore_same_issue_pages
        effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
    restored = set()
    if edition_adapter == CONTINUOUS_EDITION_ADAPTER:
        from .historical_continuous_issue import restore_continuous_issue

        effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
        restored = set(edition.get("continuous_issue_restoration", {}).get("restored_pages", ()))
        if not restored & {item["page_number"] for _, item in wanted.values()}:
            return _absence(wanted, "no_continuation_pages_with_pending_claims", audit,
                            {**provenance, "edition_scope": edition})
    provenance["edition_scope"] = edition
    blocked_pages = dict(edition["blocked_pages"])
    products = sorted(set(products or []))
    options = dict(report_products=products, view_guard_version=VIEW_GUARD_V10,
                   view_repair_version=NON_PRICE_DIRECTION_REPAIR_V2)
    from .claim_review import review_historical_document

    if edition_adapter == CONTINUOUS_EDITION_ADAPTER:
        result = _review_restored_pages(
            parent, effective, digest, options, pdf=pdf, audit=audit,
            review_version=review_version, admitted=no_review, restored=restored,
        )
    else:
        result = review_historical_document(
            deepcopy(parent.get("facts", [])), deepcopy(parent.get("views", [])), effective, digest, options,
            pdf=pdf, audit=audit, version=review_version, admitted=no_review,
        )
    current = {item["item_id"]: item for kind in KINDS for item in result[kind]}
    excluded = {item["item"]["item_id"] for item in result.get("exclusions", [])}
    duplicates = {item["item"]["item_id"] for item in result.get("duplicates", [])}
    removed = excluded | duplicates
    if excluded & duplicates or removed - wanted.keys() or removed & current.keys():
        raise ValueError("Historical reviewer emitted inconsistent claim exclusions")
    notes = {note["item_id"]: note for note in result.get("audit", [])}
    if len(notes) != len(result.get("audit", [])) or set(notes) - wanted.keys():
        raise ValueError("Historical reviewer emitted audits for non-pending items")
    awaiting_review = set()
    if not no_review and review_version in (page_field_evidence.V7_VERSION, page_field_evidence.V8_VERSION, page_field_evidence.V9_VERSION, page_field_evidence.V10_VERSION):
        # A corrected field can enter the existing independent-review queue. Only
        # the original admission policy can approve it or remove a proposed non-claim.
        for kind in KINDS:
            retained = []
            for old in parent[kind]:
                iid = old["item_id"]
                candidate = current.get(iid)
                if iid in wanted and candidate is not None and candidate != old:
                    if (candidate.get("review_status") != "ready_for_review" or candidate.get("diagnostics")
                            or not candidate.get("code_repairs") or not candidate.get("evidence", {}).get("block_ids")):
                        raise ValueError("Independent review candidate lacks a complete field correction")
                    candidate = {**candidate, "review_status": "review_required",
                                 "review_reason": "source_corrected_awaiting_independent_review"}
                    awaiting_review.add(iid)
                    retained.append(candidate)
                else:
                    retained.append(old)
            result[kind] = retained
        result["duplicates"], result["exclusions"] = [], []
    audits = []
    if audit:
        for item_id, (kind, item) in wanted.items():
            note = notes.get(item_id) or _note(kind, item, "historical_item_not_rechecked")
            if item["page_number"] in blocked_pages and note.get("outcome") == "unresolved":
                note = {**note, "steps": [*note["steps"], {"blocked": blocked_pages[item["page_number"]]}]}
            candidate = current.get(item_id)
            if not no_review and (
                (candidate is not None and candidate != item) or item_id in excluded | duplicates
            ):
                fields = {
                    name: candidate.get(name) for name in _FIELDS[kind] if candidate.get(name) != item.get(name)
                } if candidate is not None else {}
                proposed_evidence = candidate.get("evidence") if candidate is not None else note.get("new_evidence")
                note = {**note, "outcome": "unresolved", "proposed_fields": fields,
                        "proposed_evidence": proposed_evidence, "new_evidence": None, "exclusion": None,
                        "steps": [*note["steps"], {"blocked": "historical_independent_review_required"}]}
            if item_id in awaiting_review:
                note.update(outcome="review_required", new_evidence=candidate["evidence"])
            audits.append({**note, **provenance})
    if not no_review:
        if not awaiting_review:
            return None, audits
        excluded, duplicates = set(), set()

    changed = {}
    for kind in KINDS:
        old = {item["item_id"]: item for item in parent.get(kind, [])}
        new = {item["item_id"]: item for item in result[kind]}
        if len(old) != len(parent.get(kind, [])) or len(new) != len(result[kind]) or new.keys() - old.keys():
            raise ValueError("Historical review changed the archived item identities")
        modified = {item_id for item_id, item in new.items() if item != old[item_id]}
        removed = old.keys() - new.keys()
        if (modified | removed) - wanted.keys() or removed - (excluded | duplicates):
            raise ValueError("Historical review touched a previously decided or unaccounted claim")
        if any(new[item_id]["review_status"] != ("review_required" if item_id in awaiting_review else "code_validated")
               or new[item_id].get("diagnostics")
               or not new[item_id].get("evidence", {}).get("bboxes")
               or new[item_id].get("evidence", {}).get("page_number") != new[item_id]["page_number"]
               or new[item_id]["page_number"] not in edition["active_pages"]
               for item_id in modified):
            raise ValueError("Historical claim lacks required source-bound admission evidence")
        changed[kind] = sorted(modified)
    if not any(changed.values()) and not excluded and not duplicates:
        return None, audits

    meta = {**provenance, "rule_version": VERSION, "products": products, "fact_ids": changed["facts"],
            "item_ids": changed["views"], "excluded_ids": sorted(excluded), "duplicate_ids": sorted(duplicates)}
    if awaiting_review:
        meta["review_required_ids"] = sorted(awaiting_review)
    resolved = set(changed["facts"] + changed["views"]) | excluded | duplicates
    successor = {**parent, "history_claim_projection": meta,
                 "version": parent["version"] + "+" + VERSION + "." + _fingerprint(meta)[:16],
                 "counts": dict(parent["counts"]), "facts": result["facts"], "views": result["views"],
                 "repair_needed": [item for item in parent.get("repair_needed", []) if item["item_id"] not in resolved]}
    # The current transformation is historical; the full revision ancestry is
    # still reachable through the pinned parent bundle.
    successor.pop("revision_projection", None)
    if excluded:
        successor["source_exclusions"] = [*parent.get("source_exclusions", []), *result["exclusions"]]
    if duplicates:
        successor["duplicate_facts"] = [*parent.get("duplicate_facts", []), *result["duplicates"]]
    for kind in KINDS:
        successor["counts"][kind + "_total"] = len(result[kind])
        successor["counts"][kind + "_code_validated"] = sum(item["review_status"] == "code_validated" for item in result[kind])
    successor["counts"]["repair_needed"] = len(successor["repair_needed"])
    successor["usage"] = {name: 0 for name, value in parent.get("usage", {}).items() if type(value) is int}
    successor["usage"]["source_extraction_usage"] = parent.get("usage", {})
    return successor, audits


def replay_projection(bundle):
    """Repeat the recorded compatibility adapter and verify the whole archive."""
    meta = bundle["history_claim_projection"]
    restored, _ = project_parent(meta["parent_bundle"], meta["parent_run"], meta["products"],
                                 version=meta["rule_version"], review_version=meta["review_version"],
                                 edition_adapter=(meta.get("edition_scope") or {}).get("adapter", EDITION_ADAPTER))
    if restored != bundle:
        raise ValueError("Historical claim projection no longer reproduces the archive")
    return restored
