"""Strict mechanical repairs for the initial-page Luna wire.

This adapter is deliberately narrower than semantic repair: it preserves the
original response and only repairs uniquely evidenced whitespace or duplicate
wire rows, and closes missing mention proof with existing same-page evidence.
"""
from copy import deepcopy
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

PROJECT_ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra").resolve()
VERSION = "luna-digest-wire-mechanical-repair-v2"
ORIGINAL_TEXT_FIELDS = {"statement", "literal", "unit", "raw_value_text", "period_text",
                        "asof", "horizon", "condition", "scope_text", "grade_text",
                        "method_text", "comparison_basis_text", "valuation_benchmark"}


def _sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _compact(value):
    return re.sub(r"\s+", "", value)


def _native_page_lines(path, page_number):
    import pymupdf
    with pymupdf.open(path) as pdf:
        if page_number < 1 or page_number > len(pdf):
            raise ValueError("task page_number is outside source PDF")
        page = pdf.load_page(page_number - 1)
        # Use the same canonical native stream as packets and validate_digest.
        # A different dict/layout ordering can falsely reject real source lines.
        lines = [line.strip() for line in page.get_text("text", sort=True).splitlines() if line.strip()]
        return len(pdf), lines


def _span(line, literal):
    """Return the unique [start,end) exact occurrence of literal in line."""
    found, start = [], 0
    while True:
        start = line.find(literal, start)
        if start < 0:
            break
        found.append((start, start + len(literal)))
        start += 1
    return found[0] if len(found) == 1 else None


def repair(response, document, task):
    """Return a repaired copy, change proofs, and aggregated unresolved issues.

    ``response`` is the extraction payload (the value in response.json's
    ``response`` member), not its transport wrapper.
    """
    original = deepcopy(response)
    result = deepcopy(response)
    changes, diagnostics = [], []
    page = task.get("page_number") if isinstance(task, dict) else None
    pdf_path = Path(document.get("pdf_path", "")) if isinstance(document, dict) else Path("")
    try:
        pdf_path = pdf_path.resolve(strict=True)
        if not pdf_path.is_relative_to(PROJECT_ROOT) or not pdf_path.is_file():
            raise ValueError("source PDF must be inside project root")
        digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
        if digest != document.get("sha256"):
            raise ValueError("document PDF SHA-256 mismatch")
        page_count, native_lines = _native_page_lines(pdf_path, page)
        if page_count != document.get("page_count"):
            raise ValueError("document page_count mismatch")
        native_set = set(native_lines)
    except Exception as exc:
        return {"response": result, "changes": [], "diagnostics": [{"code": "document_binding_invalid",
                "message": str(exc)}], "original_response_sha256": _sha(original), "changed": False,
                "model_calls": 0, "database_writes": 0}

    evidence_rows = [e for e in result.get("evidence", []) if isinstance(e, dict)]
    mention_rows = [m for m in result.get("mentions", []) if isinstance(m, dict)]
    duplicate_evidence = {k for k, n in Counter(e.get("key") for e in evidence_rows).items() if n > 1}
    duplicate_mentions = {k for k, n in Counter(m.get("key") for m in mention_rows).items() if n > 1}
    for key in sorted(duplicate_evidence):
        diagnostics.append({"code": "duplicate_evidence_key", "key": key})
    for key in sorted(duplicate_mentions):
        diagnostics.append({"code": "duplicate_mention_key", "key": key})
    evmap = {e.get("key"): e for e in evidence_rows if e.get("key") not in duplicate_evidence}
    mentions = {m.get("key"): m for m in mention_rows if m.get("key") not in duplicate_mentions}
    # Evidence quote itself must be a verbatim native line of this physical page.
    for ev in evidence_rows:
        if ev.get("key") not in duplicate_evidence and (ev.get("page_number") != page or ev.get("quote") not in native_set):
            diagnostics.append({"code": "evidence_quote_not_native_page_text", "evidence_key": ev.get("key")})
            evmap.pop(ev.get("key"), None)
    # task quotes are context only; source eligibility is independently grounded in PDF text.
    allowed_quotes = native_lines

    def restore(container, key, value, scope, where):
        if not isinstance(value, str) or key not in ORIGINAL_TEXT_FIELDS:
            return value
        candidates = []
        for eid in scope:
            ev = evmap.get(eid)
            if ev and isinstance(ev.get("quote"), str):
                q = ev["quote"]
                if q not in allowed_quotes:
                    continue
                # Search contiguous source substrings, retaining their precise whitespace.
                normalized = _compact(value)
                if normalized:
                    pattern = r"\s*".join(re.escape(char) for char in normalized)
                    for match in re.finditer(pattern, q):
                        candidates.append((eid, match.group(0), match.start(), match.end()))
        # Existing exact support is already valid; do not report it as ambiguous.
        if any(evmap.get(eid, {}).get("quote", "").find(value) >= 0 for eid in scope if isinstance(value, str)):
            return value
        exact = set(candidates)
        if len(exact) == 1 and next(iter(exact))[1] != value:
            eid, after, start, end = next(iter(exact))
            source_quote = evmap[eid]["quote"]
            changes.append({"location": where, "before": value, "after": after,
                            "proof": {"evidence_id": eid, "quote": source_quote, "pdf_sha256": digest,
                                      "page_number": page, "span": [start, end],
                                      "basis": "unique exact native-page substring; whitespace-only difference"}})
            return after
        # Scalar text may have several identical occurrences in one already
        # bound quote. The canonical string is still unique; retain ALL spans
        # and do not assert a unique location or choose an entity occurrence.
        canonical = {(eid, after) for eid, after, start, end in exact}
        if key not in {"statement", "literal"} and len(exact) > 1 and len(canonical) == 1:
            eid, after = next(iter(canonical))
            if after != value:
                changes.append({"location": where, "before": value, "after": after,
                    "proof": {"evidence_id": eid, "quote": evmap[eid]["quote"], "pdf_sha256": digest,
                        "page_number": page, "span": None,
                        "spans": sorted([start, end] for _, _, start, end in exact),
                        "unique_text": True, "unique_occurrence": False,
                        "basis": "one canonical scalar string at repeated positions in the same bound native quote; whitespace-only"}})
                return after
        # If normalized match exists more than once, keep the original and report ambiguity.
        if exact:
            diagnostics.append({"location": where, "code": "whitespace_source_ambiguous",
                                "candidate_count": len(exact)})
        return value

    for mention in result.get("mentions", []):
        if not isinstance(mention, dict):
            continue
        mention["literal"] = restore(mention, "literal", mention.get("literal"),
                                     mention.get("evidence_ids", []), "mention:" + str(mention.get("key")))

    for claim in result.get("claims", []):
        if not isinstance(claim, dict):
            continue
        cid = claim.get("key")
        scope = claim.get("evidence_ids", [])
        claim["statement"] = restore(claim, "statement", claim.get("statement"), scope,
                                     "claim:" + str(cid) + ":statement")
        fields = claim.get("fields", [])
        # Exact duplicate field rows are redundant. Conflicting values are kept.
        seen, deduped = set(), []
        for row in fields:
            if not isinstance(row, dict):
                deduped.append(row)
                continue
            row["value"] = restore(row, row.get("name"), row.get("value"), row.get("evidence_ids", []),
                                    "claim:" + str(cid) + ":field:" + str(row.get("name")))
            fingerprint = _sha(row)
            if fingerprint in seen:
                changes.append({"location": "claim:" + str(cid) + ":fields", "before": deepcopy(row),
                                "after": None, "proof": {"basis": "exact duplicate field row"}})
                continue
            seen.add(fingerprint)
            deduped.append(row)
        claim["fields"] = deduped
        by_name = {}
        for row in deduped:
            if isinstance(row, dict):
                by_name.setdefault(row.get("name"), set()).add(_sha(row.get("value")))
        for name, values in by_name.items():
            if len(values) > 1:
                diagnostics.append({"claim_key": cid, "code": "conflicting_duplicate_field", "field": name})

        # Close the claim's evidence scope over only evidence the wire already
        # assigned to a field or field proof. Never broaden to all page lines.
        selected_evidence = {}
        for proof in claim.get("field_proofs", []):
            if isinstance(proof, dict) and isinstance(proof.get("evidence_ids"), list):
                for eid in proof["evidence_ids"]:
                    selected_evidence.setdefault(eid, set()).add("field_proof:" + str(proof.get("name")))
        for row in deduped:
            if isinstance(row, dict) and isinstance(row.get("evidence_ids"), list):
                for eid in row["evidence_ids"]:
                    selected_evidence.setdefault(eid, set()).add("field:" + str(row.get("name")))
        if isinstance(scope, list):
            for eid, selected_from in sorted(selected_evidence.items()):
                ev = evmap.get(eid)
                if (eid in scope or not ev or ev.get("page_number") != page
                        or ev.get("quote") not in native_set):
                    continue
                scope.append(eid)
                changes.append({"location": "claim:" + str(cid) + ":evidence_ids",
                                "before": None, "after": eid,
                                "proof": {"selected_from": sorted(selected_from),
                                          "quote": ev["quote"], "pdf_sha256": digest,
                                          "page_number": page,
                                          "span": [0, len(ev["quote"])],
                                          "basis": "explicitly selected field evidence is valid native text on this claim page"}})

        proofs = {p.get("name"): p for p in claim.get("field_proofs", []) if isinstance(p, dict)}
        for field_name in ("subject_mention_ids", "metric_mention_ids", "attribution_mention_ids"):
            ids = claim.get(field_name, [])
            if not isinstance(ids, list):
                continue
            p = proofs.get(field_name)
            if p is None:
                continue
            refs = p.setdefault("evidence_ids", [])
            for mid in ids:
                mention = mentions.get(mid)
                if not mention:
                    continue
                literal = mention.get("literal")
                if not isinstance(literal, str) or not literal:
                    continue
                if any((evmap.get(eid) or {}).get("quote", "").find(literal) >= 0 for eid in refs):
                    continue
                # Add only existing mention evidence that is also in this claim's scope
                # and whose original quote contains the exact mention literal.
                supported = [eid for eid in mention.get("evidence_ids", [])
                             if eid in evmap and evmap[eid].get("page_number") == task.get("page_number")
                             and evmap[eid].get("quote") in allowed_quotes
                             and literal in evmap[eid].get("quote", "")
                             and _span(evmap[eid].get("quote", ""), literal) is not None]
                if not supported:
                    diagnostics.append({"claim_key": cid, "mention_key": mid,
                                        "code": "mention_literal_proof_unavailable",
                                        "field": field_name, "literal": literal})
                for eid in supported:
                    if eid not in scope:
                        scope.append(eid)
                        changes.append({"location": "claim:" + str(cid) + ":evidence_ids",
                                        "before": None, "after": eid,
                                        "proof": {"mention_key": mid, "literal": literal,
                                                  "quote": evmap[eid]["quote"],
                                                  "pdf_sha256": digest, "page_number": page,
                                                  "span": list(_span(evmap[eid]["quote"], literal) or []),
                                                  "basis": "existing same-page mention evidence containing exact literal"}})
                    if eid not in refs:
                        refs.append(eid)
                        changes.append({"location": "claim:" + str(cid) + ":field_proofs:" + field_name,
                                        "before": None, "after": eid,
                                        "proof": {"mention_key": mid, "literal": literal,
                                                  "quote": evmap[eid]["quote"],
                                                  "pdf_sha256": digest, "page_number": page,
                                                  "span": list(_span(evmap[eid]["quote"], literal) or []),
                                                  "basis": "existing same-page claim evidence contains exact mention literal"}})
    return {"version": VERSION, "response": result, "changes": changes, "diagnostics": diagnostics,
            "original_response_sha256": _sha(original), "changed": bool(changes),
            "model_calls": 0, "database_writes": 0}
