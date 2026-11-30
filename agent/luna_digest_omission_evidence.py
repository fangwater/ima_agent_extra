"""Zero-call, proof-carrying repair for omission response evidence references."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import re
import unicodedata

from .report_digest import _native_mention_proof
from .storage import digest_file, project_path

VERSION = "luna-digest-omission-evidence-v2.1"


def _sha(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _tasks(value):
    if isinstance(value, dict):
        value = value.get("tasks")
    if not isinstance(value, list):
        raise ValueError("tasks must be an array or worklist object")
    rows = [x for x in value if isinstance(x, dict) and x.get("status") == "pending_semantics"]
    if not rows or any(not isinstance(x.get("omission_id"), str) for x in rows):
        raise ValueError("Pending omission task context is required")
    return rows


def _context_lines(task):
    out = set(task.get("quotes", []))
    for item in task.get("quote_matches", []):
        out.add(item.get("quote", ""))
        for match in item.get("matches", []):
            out.update(line.get("text", "") for line in match.get("native_source_lines", []))
    out.update(item.get("quote", "") for item in task.get("bound_evidence", []) if isinstance(item, dict))
    return {x for x in out if isinstance(x, str) and x.strip()}


def _mentions_refs(value):
    found = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key == "evidence_ids" and isinstance(child, list):
                found.update(x for x in child if isinstance(x, str))
            else:
                found.update(_mentions_refs(child))
    elif isinstance(value, list):
        for child in value:
            found.update(_mentions_refs(child))
    return found


def _compact(text):
    return "".join(unicodedata.normalize("NFKC", c) for c in text if not c.isspace())


def _space_compact(text):
    return "".join(c for c in text if not c.isspace())


def _occurrences(text, quote):
    source, target = _space_compact(text), _space_compact(quote)
    if not target: return 0
    count, start = 0, 0
    while True:
        at = source.find(target, start)
        if at < 0: return count
        count += 1
        start = at + 1


def _exact_task_evidence(quote, page, owner_tasks, evidence, page_text):
    matches = {}
    for task in owner_tasks:
        for item in task.get("bound_evidence", []):
            if not isinstance(item, dict) or item.get("id") not in evidence: continue
            old = evidence[item["id"]]
            if old.get("page_number") != page or old.get("quote") != item.get("quote"):
                raise ValueError("Task bound evidence differs from candidate evidence")
            if _space_compact(quote) != _space_compact(old.get("quote", "")): continue
            if _space_compact(old["quote"]) not in _space_compact(page_text):
                raise ValueError("Existing task evidence quote is absent from source page")
            matches[old["id"]] = old
    return matches


def _materialize_declared_basis(response, rows, digest, original_hash):
    """Copy a proved day/week metric literal to its matching explicit basis field."""
    mentions = {m["key"]:m for m in response["mentions"] if isinstance(m, dict) and isinstance(m.get("key"), str)}
    evidence = {e["key"]:e for e in response["evidence"]}
    decision_tasks = {}
    for d in response["decisions"]:
        for key in d.get("claim_keys", []): decision_tasks[key] = d["omission_id"]
    copies = []
    kind_to_label = {"dod":"日变化", "wow":"周变化"}
    for claim in response["claims"]:
        fields = claim.get("fields", [])
        values = {f.get("name"):f for f in fields if isinstance(f, dict)}
        kind = values.get("comparison_kind")
        metric_ids = claim.get("metric_mention_ids", [])
        metrics = [mentions.get(mid) for mid in metric_ids]
        matching = [m for m in metrics if m and m.get("literal") in {"日变化", "周变化"}]
        basis = values.get("comparison_basis_text")
        if not matching:
            if kind and kind.get("value") in kind_to_label:
                raise ValueError("Declared comparison kind lacks exactly one matching day/week metric mention")
            continue
        if not kind or kind.get("value") not in kind_to_label:
            raise ValueError("Explicit day/week metric lacks a declared dod/wow comparison kind")
        expected = kind_to_label[kind["value"]]
        task = next((t for t in rows if t.get("omission_id") == decision_tasks.get(claim.get("key"))), None)
        if len(metric_ids) != 1 or len(matching) != 1 or matching[0]["literal"] != expected:
            raise ValueError("Declared comparison kind lacks exactly one matching day/week metric mention")
        if basis:
            if basis.get("value") != expected:
                raise ValueError("Existing comparison basis does not match its declared metric/kind")
            continue
        metric = matching[0]
        if expected not in claim.get("statement", ""):
            raise ValueError("Claim statement does not contain its declared day/week metric literal")
        proof_rows = {p.get("name"):p for p in claim.get("field_proofs", []) if isinstance(p, dict)}
        kind_proof = kind
        metric_proof = proof_rows.get("metric_mention_ids")
        if not task or not kind_proof or not metric_proof:
            raise ValueError("Declared day/week basis lacks comparison and metric field proofs")
        kind_refs, metric_refs = kind_proof.get("evidence_ids", []), metric_proof.get("evidence_ids", [])
        metric_rows = [evidence.get(x) for x in metric_refs]
        kind_rows = [evidence.get(x) for x in kind_refs]
        context = _context_lines(task)
        in_original_context = lambda e: bool(e and expected in e.get("quote", "") and
                                             any(_space_compact(e["quote"]) == _space_compact(line) for line in context))
        metric_evidence_rows = [evidence.get(x) for x in metric.get("evidence_ids", [])]
        if (not metric_refs or not kind_refs or not any(in_original_context(e) for e in metric_rows) or
                not any(in_original_context(e) for e in kind_rows) or
                not any(in_original_context(e) for e in metric_evidence_rows)):
            raise ValueError("Day/week metric and comparison proofs do not bind the same source label")
        refs = sorted(set(kind_refs) & set(metric_refs) & set(metric.get("evidence_ids", [])))
        if not refs:
            raise ValueError("Day/week basis has no shared original evidence proof")
        fields.append({"name":"comparison_basis_text", "value":expected, "evidence_ids":refs})
        copies.append({"claim_key":claim["key"], "omission_id":decision_tasks[claim["key"]],
                       "field":"comparison_basis_text", "value":expected,
                       "source_field":"metric_mention.literal", "metric_mention_key":metric["key"],
                       "comparison_kind":kind["value"], "evidence_keys":refs,
                       "source_pdf_sha256":digest, "original_response_sha256":original_hash})
    return copies


def _reject_dropped_sign(quote, page_text):
    """Do not let a numeric substring silently drop an immediately preceding sign."""
    target, source = _compact(quote), _compact(page_text)
    signs = {"+", "-", "−", "﹣"}
    start = 0
    while True:
        at = source.find(target, start)
        if at < 0:
            return
        if at and source[at - 1] in signs and target and target[0].isdigit():
            raise ValueError("Evidence quote drops a source numeric sign")
        start = at + 1


def bind_evidence(candidate, document, tasks, response):
    """Bind unsupported joined quote rows back to original task evidence.

    Only evidence references change. Decisions, claim keys, and all semantic
    fields remain untouched. The returned binding records preserve the raw
    row and exact PDF-native character proof for an audit trail.
    """
    if not isinstance(candidate, dict) or not isinstance(document, dict) or not isinstance(response, dict):
        raise ValueError("candidate, document, and response must be objects")
    if set(response) != {"decisions", "evidence", "mentions", "claims"}:
        raise ValueError("response must contain exactly decisions/evidence/mentions/claims")
    rows = _tasks(tasks)
    if not isinstance(response["evidence"], list):
        raise ValueError("response evidence must be an array")
    digest = document.get("sha256")
    path = project_path(document.get("pdf_path"))
    if (not isinstance(digest, str) or digest_file(path) != digest or
            candidate.get("pdf_sha256") != digest):
        raise ValueError("Source PDF hash differs from document identity")
    evidence = {item["id"]: item for item in candidate.get("evidence", [])
                if isinstance(item, dict) and isinstance(item.get("id"), str)}
    by_omission = {task["omission_id"]: task for task in rows}
    decisions = response["decisions"]
    if not isinstance(decisions, list):
        raise ValueError("response decisions must be an array")
    claim_tasks = {}
    for decision in decisions:
        if not isinstance(decision, dict) or decision.get("omission_id") not in by_omission:
            raise ValueError("Response decision is outside supplied tasks")
        for key in decision.get("claim_keys", []):
            claim_tasks.setdefault(key, set()).add(decision["omission_id"])
    claims = response["claims"]
    mentions = response["mentions"]
    if not isinstance(claims, list) or not isinstance(mentions, list):
        raise ValueError("response claims/mentions must be arrays")
    refs_by_key = {}
    for claim in claims:
        if not isinstance(claim, dict) or not isinstance(claim.get("key"), str):
            raise ValueError("Malformed response claim")
        keys = claim_tasks.get(claim["key"], set())
        for ref in _mentions_refs(claim):
            refs_by_key.setdefault(ref, set()).update(keys)
    for mention in mentions:
        if not isinstance(mention, dict):
            raise ValueError("Malformed response mention")
        ref_tasks = set()
        for claim in claims:
            mids = set(claim.get("subject_mention_ids", []) + claim.get("metric_mention_ids", []) +
                       claim.get("attribution_mention_ids", []))
            if mention.get("key") in mids:
                ref_tasks.update(claim_tasks.get(claim.get("key"), set()))
        for ref in _mentions_refs(mention):
            refs_by_key.setdefault(ref, set()).update(ref_tasks)

    with __import__("pymupdf").open(path) as pdf:
        page_text = {index + 1: page.get_text("text", sort=True) for index, page in enumerate(pdf)}
    original_hash = _sha(response)
    adapted = deepcopy(response)
    control_copies = _materialize_declared_basis(adapted, rows, digest, original_hash)
    remove_keys = set()
    replacements = {}
    bindings = []
    seen_keys = set()
    for row in response["evidence"]:
        if not isinstance(row, dict) or set(row) != {"key", "page_number", "quote"}:
            raise ValueError("Malformed response evidence row")
        key, page, quote = row["key"], row["page_number"], row["quote"]
        if not isinstance(key, str) or key in seen_keys or not isinstance(page, int) or isinstance(page, bool) or not isinstance(quote, str):
            raise ValueError("Invalid/duplicate response evidence key, page, or quote")
        seen_keys.add(key)
        owners = refs_by_key.get(key, set())
        if not owners:
            raise ValueError("Cannot bind unused response evidence row")
        owner_tasks = [by_omission[oid] for oid in sorted(owners)]
        if any(task.get("page_number") != page for task in owner_tasks):
            raise ValueError("Evidence page is outside its referenced omission task")
        exact_matches = _exact_task_evidence(quote, page, owner_tasks, evidence, page_text.get(page, ""))
        if exact_matches:
            targets = sorted(exact_matches)
            replacements[key] = targets
            remove_keys.add(key)
            bindings.append({"proof_id": hashlib.sha256((VERSION + "\0" + digest + "\0" + key + "\0" + quote).encode()).hexdigest(),
                             "version": VERSION, "method":"existing_task_evidence_reuse",
                             "task_ids": sorted(task["task_id"] for task in owner_tasks if isinstance(task.get("task_id"), str)),
                             "omission_ids": sorted(owners), "source_pdf_sha256": digest,
                             "original_response_sha256": original_hash,
                             "original_evidence_row": deepcopy(row),
                             "mapped_original_evidence_ids": targets,
                             "source_occurrence_count_without_whitespace": _occurrences(page_text[page], quote),
                             "unique_occurrence_claimed": False})
            continue
        if quote in page_text.get(page, "") and any(quote in _context_lines(task) for task in owner_tasks):
            continue
        bound = {}
        for task in owner_tasks:
            for item in task.get("bound_evidence", []):
                if not isinstance(item, dict) or item.get("id") not in evidence:
                    continue
                old = evidence[item["id"]]
                if old.get("page_number") != page or old.get("quote") != item.get("quote"):
                    raise ValueError("Task bound evidence differs from candidate evidence")
                bound[item["id"]] = old
        _need_bound = list(bound.values())
        if not _need_bound:
            raise ValueError("No original task-bound evidence can support response quote")
        try:
            proof = _native_mention_proof(path, quote, _need_bound)
        except Exception as exc:
            raise ValueError("Response quote lacks strict native proof: " + str(exc)) from None
        if (proof.get("page_number") != page or proof.get("pdf_sha256") != digest or
                not set(proof.get("evidence_ids", [])) <= set(bound)):
            raise ValueError("Native proof escaped selected page/task evidence scope")
        _reject_dropped_sign(quote, page_text[page])
        targets = proof["evidence_ids"]
        if not targets:
            raise ValueError("Native proof returned no original evidence references")
        replacements[key] = targets
        remove_keys.add(key)
        bindings.append({"proof_id": hashlib.sha256((VERSION + "\0" + digest + "\0" + key + "\0" + quote).encode()).hexdigest(),
                         "version": VERSION, "task_ids": sorted(task["task_id"] for task in owner_tasks if isinstance(task.get("task_id"), str)),
                         "omission_ids": sorted(owners), "source_pdf_sha256": digest,
                         "original_response_sha256": original_hash, "original_evidence_row": deepcopy(row),
                         "mapped_original_evidence_ids": targets, "native_proof": proof})

    def rewrite(value):
        if isinstance(value, dict):
            for key, child in list(value.items()):
                if key == "evidence_ids" and isinstance(child, list):
                    refs = []
                    for ref in child:
                        refs.extend(replacements.get(ref, [ref]))
                    value[key] = list(dict.fromkeys(refs))
                else:
                    rewrite(child)
        elif isinstance(value, list):
            for child in value:
                rewrite(child)

    rewrite(adapted)
    adapted["evidence"] = [row for row in adapted["evidence"] if row["key"] not in remove_keys]
    after_hash = _sha(adapted)
    if digest_file(path) != digest:
        raise ValueError("Source PDF changed while binding omission evidence")
    for binding in bindings:
        binding["adapted_response_sha256"] = after_hash
    for proof in control_copies:
        proof["adapted_response_sha256"] = after_hash
    return {"response": adapted, "bindings": bindings,
            "control_field_copies": control_copies,
            "original_response_sha256": original_hash, "adapted_response_sha256": after_hash,
            "source_pdf_sha256": digest, "model_calls": 0}
