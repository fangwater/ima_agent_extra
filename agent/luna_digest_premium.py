"""Evidence-bounded spot premium level/change guard. No models or DB writes.

Supports native ruled tables with two explicit dated columns and a printed
change column. Ambiguous sign, scope, dates and unproved layouts stay pending.
Outputs correction PROPOSALS, never semantic approval or independent sources.
"""
from copy import deepcopy
from datetime import date
from decimal import Decimal, InvalidOperation
import re

import pymupdf

from .storage import project_path, digest_file
from .luna_digest_source_contract import literal_proof, NUMBER

VERSION = "luna-digest-premium-guard-v1.2"
LABELS = {"现货升贴水", "升贴水", "现货升水", "升水", "现货贴水", "贴水"}
AMBIGUOUS = {"扩", "扩大", "收", "收窄"}
LEVEL = {"为", "报", "至", "收至", "扩大至", "扩至", "收窄至", "升至", "降至", "回落至"}
CHANGE = {"增加", "减少", "上涨", "下跌", "上升", "下降"}
QUALIFIED = re.compile(r"预计|预期|有望|可能|如果|假如|一旦|若(?!干)|(?<!合)约|附近|左右|超过|不足|以上|以下|上方|下方|至少|至多|[~～]")


def compact(value):
    return re.sub(r"\s+", "", value or "")


def decimal(value):
    if not isinstance(value, str) or not re.fullmatch(NUMBER, value):
        raise ValueError("Not a complete printed decimal")
    return Decimal(value.replace(",", "").replace("−", "-"))


def _date(value):
    m = re.fullmatch(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", value or "")
    return date(*map(int, m.groups())) if m else None


def qualified_source(text, start, end):
    """Keep qualifiers in the source even if the model omitted them in prose."""
    prefix = re.split(r"[。；;！？!?]", text[:start])[-1]
    suffix = re.split(r"[。；;，,！？!?]", text[end:])[0]
    # Do not use a short character window: conditions and qualifications can
    # precede the price by an entire wrapped line. Conservative false positives
    # remain review questions; missing source words must not manufacture facts.
    return bool(QUALIFIED.search(prefix + text[start:end] + suffix) or
                re.match(r"(?:至|到|[-–—~～])" + NUMBER, suffix))


def _source_literal_proof(document, literal, evidence, original):
    """Prove the selected phrase AND its unit; inspect full source context.

    Search uses compact text only for location. Original evidence and geometry
    must independently prove the complete literal, so this is not fabricated
    concatenated source text. Surrounding qualifiers need not have been cited
    by the model to veto a mechanical correction.
    """
    source = compact(original)
    if source.count(literal) != 1:
        raise ValueError("Complete premium literal location is absent or ambiguous")
    start = source.index(literal)
    if qualified_source(source, start, start+len(literal)):
        raise ValueError("Original source context contains a qualifier, forecast or range")
    proof = literal_proof(document, literal, evidence)
    return {"literal_proof": proof, "context_basis": "complete original same-page native text",
            "compact_source_span": [start, start+len(literal)],
            "coordinate_system": "whitespace-removed native text offsets, not image pixels"}


def _cell(page, text, box, page_number, row, column):
    """One intact physical native line inside the detected ruled cell."""
    if not text or not box:
        raise ValueError("Missing native table cell")
    hits = []
    for block in page.get_text("dict", sort=True)["blocks"]:
        for line in block.get("lines", []):
            spans = [s for s in line["spans"] if s["text"].strip()]
            if spans and all(s["bbox"][0] >= box[0]-.1 and s["bbox"][1] >= box[1]-.1 and
                             s["bbox"][2] <= box[2]+.1 and s["bbox"][3] <= box[3]+.1 for s in spans):
                hits.append(("".join(s["text"] for s in spans), list(line["bbox"])))
    if len(hits) != 1 or compact(hits[0][0]) != compact(text):
        raise ValueError("Table extraction and unique intact native cell disagree")
    return {"text": hits[0][0], "page_number": page_number, "row": row, "column": column,
            "cell_bbox": list(box), "native_bbox": hits[0][1], "coordinates": "original PDF points"}


def table_rows(document, pages):
    """Extract only measured cell carriers; no inherited unit/statistical date."""
    path = project_path(document["pdf_path"])
    if digest_file(path) != document["sha256"]:
        raise ValueError("Source PDF hash changed")
    if not isinstance(pages, list) or not 1 <= len(pages) <= 3 or len(set(pages)) != len(pages):
        raise ValueError("Select one to three unique physical table pages")
    rows, pending = [], []
    with pymupdf.open(path) as pdf:
        if len(pdf) != document["page_count"] or any(type(n) is not int or not 1 <= n <= len(pdf) for n in pages):
            raise ValueError("Invalid physical page scope")
        for pn in pages:
            page = pdf[pn-1]
            # Gate the expensive ruled-table pass with actual native metric text.
            if not any(label in compact(page.get_text()) for label in LABELS):
                continue
            row_count, pending_count = len(rows), len(pending)
            try:
                detected = page.find_tables().tables
            except (ValueError, RuntimeError) as exc:
                pending.append({"page_number": pn, "code": "native_table_parse_failed", "reason": type(exc).__name__})
                continue
            for ti, table in enumerate(detected):
                try:
                    data = table.extract()
                except (ValueError, RuntimeError) as exc:
                    pending.append({"page_number": pn, "table_index": ti,
                                    "code": "native_table_extract_failed", "reason": type(exc).__name__})
                    continue
                headers, section = None, None
                for ri, cells in enumerate(data):
                    texts = [compact(t) for t in cells]
                    boxes = table.rows[ri].cells
                    dates = []
                    try:
                        dates = [(i, _date(t)) for i, t in enumerate(texts) if _date(t)]
                    except ValueError:
                        headers, section = None, None
                        continue
                    changes = [i for i, t in enumerate(texts) if t in {"涨跌", "变化", "变动"}]
                    if dates or changes:
                        headers, section = None, None
                        if len(dates) == 2 and len(changes) == 1 and dates[0][1] < dates[1][1]:
                            try:
                                cols = [dates[0][0], dates[1][0], changes[0]]
                                if not cols[0] < cols[1] < cols[2]:
                                    continue
                                proofs = [_cell(page, cells[c], boxes[c], pn, ri, c) for c in cols]
                                headers = {"columns": cols, "proofs": proofs,
                                           "dates": [d.isoformat() for _, d in dates]}
                            except ValueError:
                                pass
                        continue
                    if headers is None:
                        if any(t in LABELS for t in texts):
                            pending.append({"page_number": pn, "table_index": ti, "row": ri,
                                            "code": "dated_headers_missing", "reason": "Premium row lacks two proved date columns and printed change header"})
                        continue
                    a, b, delta = headers["columns"]
                    # A new merged heading spanning numeric columns is a hard
                    # section boundary, even when it names an unknown subject.
                    heading = [(i, t) for i, t in enumerate(texts) if t and boxes[i] and len(t) <= 32
                               and boxes[i][0] < headers["proofs"][0]["cell_bbox"][0]
                               and boxes[i][2] >= headers["proofs"][1]["cell_bbox"][2]]
                    if heading and not any(texts[c] for c in (a, b, delta)):
                        section = None
                        if len(heading) == 1:
                            i, text = heading[0]
                            try:
                                section = _cell(page, cells[i], boxes[i], pn, ri, i)
                            except ValueError:
                                pass
                        continue
                    metric_cols = [i for i, t in enumerate(texts) if t in LABELS and i < a]
                    if not metric_cols:
                        continue
                    try:
                        if len(metric_cols) != 1 or section is None:
                            raise ValueError("Unique explicit subject section/metric required")
                        mc = metric_cols[0]
                        if any(t for i, t in enumerate(texts[:a]) if i != mc):
                            raise ValueError("Extra row label/scope requires explicit mapping")
                        metric = _cell(page, cells[mc], boxes[mc], pn, ri, mc)
                        values = [_cell(page, cells[c], boxes[c], pn, ri, c) for c in (a, b, delta)]
                        nums = [decimal(compact(v["text"])) for v in values]
                        rows.append({"pdf_sha256": document["sha256"], "page_number": pn, "table_index": ti,
                            "row": ri, "subject": compact(section["text"]), "metric": texts[mc],
                            "prior": str(nums[0]), "current": str(nums[1]), "printed_change": str(nums[2]),
                            "arithmetic_consistent": nums[1]-nums[0] == nums[2],
                            "column_dates": headers["dates"], "statistical_asof": None,
                            "unit": None, "unit_status": "not_inherited_from_neighboring_rows",
                            "proofs": {"subject": section, "metric": metric, "headers": headers["proofs"],
                                       "values": values}, "semantic_review_required": True,
                            "independent_source_increment": 0})
                    except ValueError as exc:
                        pending.append({"page_number": pn, "table_index": ti, "row": ri, "reason": str(exc)})
            if len(rows) == row_count and len(pending) == pending_count:
                pending.append({"page_number": pn, "code": "no_supported_premium_row",
                                "reason": "Native premium wording exists but no row meets the ruled-table/date/subject contract"})
    if digest_file(path) != document["sha256"]:
        raise ValueError("Source PDF changed during table inspection")
    return {"version": VERSION, "rows": rows, "pending": pending, "model_calls": 0}


def assess(fields, row, phrase_kind):
    """Exact quantity comparisons; never replace a printed change by subtraction."""
    try:
        value = decimal(fields.get("value"))
        prior, current, change = (decimal(row[k]) for k in ("prior", "current", "printed_change"))
    except (ValueError, InvalidOperation):
        return {"status": "pending", "reason": "Missing/invalid decimal carrier"}
    if current-prior != change:
        return {"status": "pending", "reason": "Printed change differs from dated-column subtraction; retain source discrepancy"}
    if fields.get("direction") not in (None, "unknown", "up" if change > 0 else "down" if change < 0 else "flat"):
        return {"status": "pending", "reason": "Direction conflicts with printed change; no direction/sign rewrite"}
    measure = fields.get("measure_type")
    if current == change:
        return {"status": "pending", "reason": "Level equals change; numerical match cannot distinguish measure"}
    if value == current and measure == "absolute_change" and phrase_kind in {"level", "ambiguous"}:
        return {"status": "proposal", "field": "measure_type", "before": "absolute_change", "after": "level",
                "reason": "Selected number matches uniquely dated level, differs from explicitly printed change"}
    if value == current and measure == "level" and phrase_kind in {"level", "ambiguous", "unknown"}:
        return {"status": "consistent", "reason": "Declared level agrees with current column"}
    if value == change and measure == "absolute_change" and phrase_kind in {"change", "ambiguous", "unknown"}:
        return {"status": "consistent", "reason": "Declared change agrees with printed change column"}
    return {"status": "pending", "reason": "Narrative/measure/table conflict or scope cannot be resolved mechanically"}


def guard(wire, document, *, pages):
    """Return a new wire plus proof sidecar; unchanged claims remain identical."""
    result = deepcopy(wire)
    mentions = {m["key"]: m for m in wire["mentions"]}
    evidence = {e["key"]: {**e, "id": e["key"]} for e in wire["evidence"]}
    targets = [c for c in result["claims"] if any(compact(mentions.get(k, {}).get("literal")) in LABELS
               for k in c["metric_mention_ids"])]
    tables = table_rows(document, pages) if targets else {"version": VERSION, "rows": [], "pending": [], "model_calls": 0}
    proposals, checks = [], []
    for claim in targets:
        check = {"claim_key": claim["key"], "status": "pending"}
        try:
            names = [f["name"] for f in claim["fields"]]
            if len(names) != len(set(names)):
                raise ValueError("Duplicate scalar fields")
            fields = {f["name"]: f["value"] for f in claim["fields"]}
            if claim["kind"] != "observed" or fields.get("condition") or fields.get("horizon") or QUALIFIED.search(claim["statement"]):
                raise ValueError("Forecast, threshold, approximate or conditional claim needs semantic resolution")
            if fields.get("measure_type") not in {"level", "absolute_change"}:
                raise ValueError("Only exact level/absolute change eligible")
            subjects = [mentions[k] for k in claim["subject_mention_ids"]]
            metrics = [mentions[k] for k in claim["metric_mention_ids"]]
            if len(subjects) != 1 or len(metrics) != 1 or subjects[0]["entity_kind"] != "commodity":
                raise ValueError("One already-selected commodity and metric required")
            subject, metric = compact(subjects[0]["literal"]), compact(metrics[0]["literal"])
            for mention in subjects + metrics:
                literal_proof(document, mention["literal"], [evidence[k] for k in mention["evidence_ids"]])
            bound = [evidence[k] for k in claim["evidence_ids"]]
            if len({e["page_number"] for e in bound}) != 1:
                raise ValueError("Narrative scope must be one physical page")
            candidates = [r for r in tables["rows"] if r["subject"] == subject and
                          (r["metric"] == metric or metric in {"现货升水", "升水"} and r["metric"] in {"现货升贴水", "升贴水"})]
            if len(candidates) != 1:
                raise ValueError("Need exactly one same-subject premium row; no row chosen by matching a number alone")
            row = candidates[0]
            if "贴水" not in metric and any(decimal(row[k]) < 0 for k in ("prior", "current")):
                raise ValueError("Signed discount versus positive premium magnitude is unresolved")
            if any(fields.get(k) for k in ("scope_text", "grade_text", "method_text", "comparison_basis_text", "comparison_kind", "period_text",
                                          "statistical_period_start", "statistical_period_end")):
                raise ValueError("Additional scope/period/benchmark needs an explicit table mapping")
            if fields.get("asof") and fields["asof"] != row["column_dates"][1]:
                raise ValueError("Explicit claim date conflicts with current column date")
            if fields.get("value_relation") not in (None, "unknown", "exact"):
                raise ValueError("Non-point relation needs interpretation")
            unit = fields.get("unit")
            unit_row = next((f for f in claim["fields"] if f["name"] == "unit"), {})
            if not unit or not unit_row.get("evidence_ids"):
                raise ValueError("Existing narrative unit and proof required; no table unit inheritance")
            literal_proof(document, unit, [evidence[k] for k in unit_row["evidence_ids"]])
            # Search full source text, then require selected evidence to prove
            # the phrase plus unit. Never hide qualifiers by concatenating only
            # the subset of quotes that the model happened to cite.
            with pymupdf.open(project_path(document["pdf_path"])) as pdf:
                original = pdf[bound[0]["page_number"]-1].get_text("text", sort=True)
            if any(original.count(e["quote"]) != 1 for e in bound):
                raise ValueError("Narrative evidence location ambiguous")
            native = compact(original)
            verbs = sorted(AMBIGUOUS | LEVEL | CHANGE, key=len, reverse=True)
            pattern = re.compile(re.escape(metric) + "(?P<verb>" + "|".join(map(re.escape, verbs)) + ")(?P<number>" + NUMBER + ")")
            matches = []
            for match in pattern.finditer(native):
                if decimal(match["number"]) != decimal(fields.get("value")):
                    continue
                if match.end() < len(native) and native[match.end()] in "0123456789.,%％-–—~～":
                    continue
                try:
                    proof = _source_literal_proof(document, match.group()+compact(unit), bound, original)
                    matches.append((match, proof))
                except ValueError:
                    pass
            if len(matches) != 1:
                raise ValueError("Unique premium phrase plus declared unit not proved, or original source context is qualified")
            match, proof = matches[0]
            verb = match["verb"]
            kind = "level" if verb in LEVEL else "change" if verb in CHANGE else "ambiguous"
            decision = assess(fields, row, kind)
            check.update(decision, table_row=row, narrative_proof=proof, matched_literal=match.group())
            if decision["status"] == "proposal":
                before = deepcopy(claim)
                for f in claim["fields"]:
                    if f["name"] == "measure_type": f["value"] = "level"
                proposals.append({"claim_key": claim["key"], "before": before, "after": deepcopy(claim),
                    "edit": decision, "table_row": row, "narrative_proof": proof,
                    "semantic_review_required": True, "changed_fields": ["measure_type"],
                    "new_claims_created": 0, "independent_source_increment": 0})
        except (ValueError, KeyError, InvalidOperation) as exc:
            check["reason"] = str(exc)
        checks.append(check)
    return {"version": VERSION, "response": result, "proposals": proposals, "checks": checks,
            "tables": tables, "pending_claim_keys": [c["claim_key"] for c in checks if c["status"] == "pending"],
            "model_calls": 0, "database_writes": 0, "admission_allowed": False,
            "note": "Printed change is a separate table carrier, not an inferred new claim or automatically admitted factor"}
