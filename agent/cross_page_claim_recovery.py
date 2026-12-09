"""Resolve a misplaced fact using a subject-qualified occurrence in its source PDF."""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
import re

import pymupdf

from .luna_digest_v2_contract import page_extraction_schema, project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK, _bbox

VERSION = "cross-page-claim-recovery-v1"

_FIELDS = tuple(page_extraction_schema()["properties"]["facts"]["items"]["properties"])
_TEXT_FIELDS = set(_FIELDS) - {"value", "asof"}
_END = re.compile(r"[。！？；;]")
_CODE = re.compile(r"(?<![A-Za-z])[A-Z]{1,4}\d{3,4}(?!\d)")
_METRIC_END = re.compile(r"(?:变动幅度|变化幅度|变化率|变化|变动|走势|收盘跌幅|涨跌幅|涨幅|跌幅)$")
_NEGATIVE = re.compile(r"下降|下跌|降低|减少|下滑|减至|跌幅|降幅|收跌|(?<!不)[跌降减]")
_POSITIVE = re.compile(r"上升|上涨|增加|涨幅|增幅|提高|收涨|(?<!不)[涨增升]")
_UNCERTAIN = re.compile(r"如果|若|一旦|并未|未能|并非|不是|原计划|或将")
_PERIOD = re.compile(r"(?:20\d{2}年)?\d{1,2}月(?:\d{1,2}日|底|末)?|(?<!环比)本周|上上周|上周|本月|上月|本季|上季")
_NUMBER = r"[+−-]?(?:\d{1,3}(?:[,，]\d{3})+|\d+)(?:\.\d+)?"


def _text(value):
    return normalize_binding_text(value or "").replace(r"\n", "").replace("％", "%")


def _decimal(value):
    try:
        decimal = Decimal(str(value).replace(",", "").replace("，", "").replace("−", "-"))
        return decimal if decimal.is_finite() else None
    except InvalidOperation:
        return None


@dataclass(frozen=True)
class NativePage:
    text: str
    glyphs: tuple
    boxes: tuple

    def quote(self, start, end):
        return "".join(self.glyphs[start:end])

    def coordinates(self, start, end):
        lines = {}
        for line, box in self.boxes[start:end]:
            if line not in lines:
                lines[line] = list(box)
            else:
                old = lines[line]
                lines[line] = [min(old[0], box[0]), min(old[1], box[1]), max(old[2], box[2]), max(old[3], box[3])]
        return list(lines.values())


@lru_cache(maxsize=2)
def _source(path, size, mtime, expected_sha):
    if sha256(path) != expected_sha:
        return None
    result = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as pdf:
        for page in pdf:
            glyphs, boxes, text = [], [], []
            line_number = 0
            for block in page.get_text("rawdict", flags=pymupdf.TEXTFLAGS_RAWDICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]:
                for line in block.get("lines", ()):
                    line_number += 1
                    for span in line["spans"]:
                        for char in span["chars"]:
                            normalized = _text(char["c"])
                            if len(normalized) != 1:
                                continue
                            text.append(normalized)
                            glyphs.append(char["c"])
                            boxes.append((line_number, _bbox(char["bbox"], page)))
            result[page.number + 1] = NativePage("".join(text), tuple(glyphs), tuple(boxes))
    return result


def _signature(row):
    return tuple(
        _text(row.get(field)) if field in _TEXT_FIELDS else (
            _decimal(row.get(field)) if field == "value" else row.get(field)
        )
        for field in _FIELDS
    )


def _anchors(row):
    subject = _text(row.get("subject"))
    metric = _METRIC_END.sub("", _text(row.get("metric")))
    statement = _text(row.get("statement"))
    codes = set(_CODE.findall(subject + " " + metric + " " + statement))
    if codes:
        return {code for code in codes if code in statement}
    prefix = re.split(r"环比|同比|上涨|下降|下跌|持平|由|较|为|约|截至", statement, maxsplit=1)[0]
    strip_period = r"^(?:(?:\d{1,2}月(?:底|份)?|本周|当日|上周|隔夜|当前|最新))+"
    prefix = re.sub(strip_period, "", prefix)
    metric = re.sub(strip_period, "", metric)
    # Prefer the complete named metric in prose. Bare commodity headings alone are
    # insufficient except inside an explicitly scoped source line.
    names = {value for value in (prefix, metric) if len(value) >= 4 and value in statement}
    if len(subject) >= 4 and subject in statement:
        names.add(subject)
    return names


def _special_heading(row, prefix):
    """A numbered, first metric clause within an explicit subject heading."""
    subject = _text(row.get("subject"))
    if len(subject) < 2:
        return None
    return re.search(
        re.escape(subject) + r"(?:[：:]?)(?:1[、.]|一、)(?:现货价格|期货价格|库存|仓单)[^。！？；;]{0,50}$",
        prefix,
    )


def _occurrences(row, pages, native):
    quote = _text(row.get("quote")).rstrip("。！？")
    anchors = _anchors(row)
    if len(quote) < 4 or not anchors:
        return [], []
    basis = _text(row.get("comparison_basis_text"))
    source_name = _text(row.get("source_name"))
    found, origins = [], []
    for number, source in native.items():
        for match in re.finditer(re.escape(quote), source.text):
            short_hit = {"page_number": number, "native_bboxes": source.coordinates(match.start(), match.end()),
                         "qualifies": False}
            origins.append(short_hit)
            if number == row["page_number"] or number not in pages:
                continue
            preceding = source.text[max(0, match.start() - 165):match.start()]
            prefix = _END.split(preceding)[-1]
            start = match.start() - len(prefix)
            right = re.split(r"[。！？；;]", source.text[match.end():match.end() + 120])[0]
            whole = prefix + quote + right
            short_hit["context"] = source.quote(start, match.end() + len(right))
            eligible = [name for name in anchors if name in prefix + quote]
            heading = _special_heading(row, prefix)
            positions = [whole.find(name) for name in eligible]
            if heading:
                positions.append(heading.start())
            if not positions:
                continue
            first = min(positions)
            head = whole[:first]
            relevant = [head.rfind(token) for token in (source_name, _text(row.get("period_text"))) if token and token in head]
            first = min([first, *relevant])
            # Retain the right-hand clause for detecting reversals and copied context.
            context = whole[first:]
            if (basis and basis not in context) or (source_name and source_name not in context):
                continue
            if _UNCERTAIN.search(prefix + quote):
                continue
            period = _text(row.get("period_text"))
            if period and period not in context and _PERIOD.search(head):
                continue
            end = match.end()
            short = source.quote(start + first, end)
            evidence = bind_quote_to_page(short, pages[number])
            if not evidence or not evidence.get("bboxes") or not evidence.get("source_kind", "").startswith("native_"):
                continue
            short_hit["qualifies"] = True
            found.append({
                "page_number": number, "quote": short, "evidence": evidence, "context": context,
                "native_bboxes": source.coordinates(start + first, end),
            })
    return found, origins


def _same_repeated_passage(row, matches):
    if len(matches) < 2 or not row.get("source_name") or not row.get("period_text"):
        return False
    contexts = {_text(occurrence["context"]) for occurrence in matches}
    source = _text(row["source_name"])
    period = _text(row["period_text"])
    return len(contexts) == 1 and source in next(iter(contexts)) and period in next(iter(contexts))


def _value_supported(row, occurrence):
    quote = _text(occurrence["quote"])
    statement = _text(row.get("statement"))
    basis = _text(row.get("comparison_basis_text"))
    period = _text(row.get("period_text"))
    if basis and basis not in quote or period and period not in quote:
        return False
    if row.get("asof"):
        iso = re.fullmatch(r"(20\d{2})-(\d{2})-(\d{2})", str(row["asof"]))
        if not iso:
            return False
        year, month, day = map(int, iso.groups())
        full_date = rf"{year}(?:年0?{month}月0?{day}日|[-./]0?{month}[-./]0?{day}(?!\d))"
        if not re.search(full_date, quote):
            return False
    if _UNCERTAIN.search(quote) or row.get("kind") not in {"observed", "estimate"}:
        return False
    value = _decimal(row.get("value"))
    raw = _text(row.get("raw_value_text"))
    unit = _text(row.get("unit"))
    if value is None or not raw or not unit:
        return False
    number = raw.removesuffix(unit)
    if not re.fullmatch(_NUMBER, number) or _decimal(number).copy_abs() != value.copy_abs():
        return False
    needle = re.escape(number)
    measure = row.get("measure_type")
    if unit == "%":
        needle += "%"
    else:
        exact_unit = re.escape(unit)
        shared_unit = rf"{_NUMBER}{exact_unit}[，,](?:下跌|上涨|增加|减少){needle}(?![\d.])"
        if not re.search(needle + exact_unit, quote) and not re.search(shared_unit, quote):
            # Daily OHLC prose explicitly gives the common unit alongside the opening price.
            if not (measure == "level" and re.search(
                rf"当日开盘{_NUMBER}{exact_unit}[，,](?:最高|最低){needle}(?![\d.])", quote
            )):
                return False
    occurrences = list(re.finditer(rf"(?<![\d.]){needle}(?![\d.])", quote))
    if len(occurrences) != 1:
        return False
    cue = quote[:occurrences[0].start()]
    if measure in {"absolute_change", "relative_change"}:
        direction = _NEGATIVE if value < 0 else _POSITIVE
        if not direction.search(cue[-10:]) or not direction.search(statement):
            return False
    elif measure != "level":
        return False
    # A comparison phrase following an observed level must not be copied as its unit or value.
    if bool(re.search(r"预计|预期", cue[-4:])) != bool(re.search(r"预计|预期", statement[-24:])):
        return False
    return True


def _route_text(pages):
    return {number: _text("".join(block.get("text") or "" for block in page.get("blocks", ())))
            for number, page in pages.items()}


def _review(row, kind, pages, items, source_pdf, route_text):
    if (
        kind not in {"fact", "facts"}
        or not row.get("pdf_sha256")
        or row.get("diagnostics") != ["quote_not_found_on_page"]
        or row.get("evidence")
        or row.get("page_number") not in pages
        or not source_pdf
    ):
        return None
    origin = row["page_number"]
    needle = _text(row.get("quote")).rstrip("。！？")
    if not needle or needle in route_text[origin] or not any(
        needle in text for number, text in route_text.items() if number != origin
    ):
        return None
    path = local_path(Path(source_pdf))
    stat = path.stat()
    native = _source(path, stat.st_size, stat.st_mtime_ns, row["pdf_sha256"])
    if not native or not native.get(origin) or not native[origin].text or bind_quote_to_page(row["quote"], pages[origin]):
        return None
    matches, origins = _occurrences(row, pages, native)
    if not matches or any(hit["page_number"] == origin for hit in origins):
        return None

    same = [item for item in items if (
        item.get("item_id") != row.get("item_id")
        and item.get("pdf_sha256", row["pdf_sha256"]) == row["pdf_sha256"]
        and item.get("review_status") in {"verified", "code_validated"}
        and not item.get("diagnostics")
        and (item.get("evidence") or {}).get("bboxes")
        and _signature(item) == _signature(row)
    )]
    same_passage = len(matches) == 1 or _same_repeated_passage(row, matches)
    if same and same_passage:
        pairs = [(item, match) for item in same for match in matches if item["page_number"] == match["page_number"]]
        adjacent = [pair for pair in pairs if abs(pair[0]["page_number"] - origin) == 1]
        chosen = adjacent or pairs
        if len(chosen) == 1:
            target, occurrence = chosen[0]
            rebind = _text(occurrence["quote"]) not in _text(target["evidence"].get("matched_text"))
            if len(origins) == 1 and adjacent and not rebind and all(
                row.get(field) == target.get(field) for field in _FIELDS
            ):
                # The established v2 reconciler handles this exact unique adjacent copy.
                return None
            return {
                "outcome": "duplicate", "target_id": target["item_id"], "rule_version": VERSION,
                "target_needs_rebinding": rebind, "original_quote_occurrences": origins,
                "raw": {**{field: target.get(field) for field in _FIELDS}, "quote": occurrence["quote"]},
                **occurrence,
            }
        return None

    # A repeated short phrase is safe only when every other occurrence is independently ruled
    # out by the subject metric. Without an admitted copy, require uniqueness in the entire PDF.
    if len(matches) != 1 or len(origins) != 1 or abs(matches[0]["page_number"] - origin) != 1:
        return None
    occurrence = matches[0]
    if not _value_supported(row, occurrence):
        return None
    return {
        "outcome": "relocated", "rule_version": VERSION, "original_quote_occurrences": origins,
        "raw": {**{field: row.get(field) for field in _FIELDS}, "quote": occurrence["quote"]},
        **occurrence,
    }


def review(row, kind, pages, items, source_pdf):
    """Return a proven duplicate link or an expanded quote for independent re-projection."""
    return _review(row, kind, pages, items, source_pdf, _route_text(pages))


def _project(decision, pages, sha, options):
    raw = decision["raw"]
    checked, = project_page_extraction(
        {"facts": [raw]}, pages[decision["page_number"]], sha, **options,
    )["facts"]
    evidence = checked.get("evidence") or {}
    if (
        checked.get("diagnostics")
        or any(checked.get(field) != raw[field] for field in _FIELDS)
        or not evidence.get("bboxes")
        or any(evidence.get(field) != decision["evidence"].get(field) for field in ("page_number", "block_ids", "bboxes"))
    ):
        return None
    return checked


def _record_rebinding(row, checked, decision, *, admitted, canonical=False):
    trace = {
        "code": "cross_page_canonical_rebinding" if canonical else "cross_page_claim_relocated",
        "rule_version": VERSION,
        "from": {"page_number": row["page_number"], "quote": row["quote"], "evidence": row.get("evidence")},
        "to": {"page_number": checked["page_number"], "quote": checked["quote"],
               "native_bboxes": decision["native_bboxes"]},
    }
    repairs = [*(row.get("code_repairs") or []), trace]
    result = {
        **row, **checked, "item_id": row["item_id"], "code_repairs": repairs,
        "evidence": {**checked["evidence"], "code_repairs": repairs, "native_quote_bboxes": decision["native_bboxes"]},
    }
    if canonical:
        result.update(review_status=row["review_status"], review_reason=row.get("review_reason"))
    elif admitted:
        result.update(review_status="code_validated", review_reason=VERSION)
    return result, trace


def apply_review(result, pages, sha, options, pdf, *, admitted, preserve_canonical=False):
    """Apply cross-page decisions to the in-memory review, preserving original item IDs."""
    if not pdf:
        return result
    route_text = _route_text(pages)
    facts = {row["item_id"]: row for row in result["facts"]}
    audit = {record["item_id"]: record for record in result["audit"]}
    duplicates = result.setdefault("duplicates", [])
    for item_id, row in list(facts.items()):
        if row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != ["quote_not_found_on_page"]:
            continue
        candidate = {**row, "pdf_sha256": sha}
        decision = _review(candidate, "facts", pages, facts.values(), pdf, route_text)
        if not decision:
            continue
        same = decision["outcome"] == "duplicate"
        if same and not admitted:
            # Reviewable facts remain available to the regular admission workflow.
            continue
        checked = _project(decision, pages, sha, options)
        if not checked:
            continue
        if same:
            target = facts[decision["target_id"]]
            if decision["target_needs_rebinding"]:
                if preserve_canonical or target["review_status"] != "code_validated":
                    continue
                target, trace = _record_rebinding(target, checked, decision, admitted=admitted, canonical=True)
                facts[target["item_id"]] = target
                canonical_rebinding = {**trace, "canonical_item_id": target["item_id"],
                                       "new_evidence": target["evidence"]}
            else:
                canonical_rebinding = None
            proof = {**checked["evidence"], "native_quote_bboxes": decision["native_bboxes"]}
            trace = {"rule": VERSION, "canonical_item_id": target["item_id"],
                     "canonical_page": target["page_number"], "source_context": decision["context"],
                     "quote": checked["quote"], "evidence": proof,
                     "original_quote_occurrences": decision["original_quote_occurrences"]}
            if canonical_rebinding:
                trace["canonical_rebinding"] = canonical_rebinding
            duplicates.append({
                "item": row, "canonical_item_id": target["item_id"], "canonical_page": target["page_number"],
                "rule_version": VERSION, "evidence": proof, "proof": trace,
            })
            del facts[item_id]
            outcome = "duplicate"
        else:
            if any(
                other["page_number"] == checked["page_number"] and not other.get("diagnostics")
                and _signature({**other, "quote": checked["quote"]}) == _signature(checked)
                for other in facts.values()
            ):
                continue
            relocated, trace = _record_rebinding(row, checked, decision, admitted=admitted)
            facts[item_id] = relocated
            proof = relocated["evidence"]
            outcome = "repaired"
        record = audit.setdefault(item_id, {
            "item_id": item_id, "kind": "facts", "page": row["page_number"],
            "diagnostics": row["diagnostics"], "steps": [], "exclusion": None,
        })
        record["steps"].append(trace)
        record.update(outcome=outcome, new_evidence=proof)

    result["facts"] = list(facts.values())
    result["audit"] = list(audit.values())
    return result
