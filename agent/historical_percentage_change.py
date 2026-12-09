"""Source-local distinction between relative percentages and rate differences."""

from decimal import Decimal, InvalidOperation
import re
from unicodedata import normalize

from .fact_projection_policy import PERCENTAGE_CHANGE as VERSION

VERSION_KEY = "percentage_change_fact_version"
DIAGNOSTICS = {
    "rate_change_requires_percentage_points_or_bp",
    "relative_change_requires_percent_unit",
    "absolute_change_requires_level_unit",
}
_AMOUNT = r"(?:零售销售额?|工业增加值|固定资产投资|货物出口额|货物进口额|销售额|出口额|进口额|成交量|持仓量|出货量|库存量|产量|进口量|出口量|销售量|消费量|供应量|需求量|日耗量)"
_RATE = r"(?:收益率|利率|开工率|利用率|占比|出油率|利润率|制造业PMI|非制造业PMI|税率|负荷率|市占率|产销率|库存率)"
_MOVE = r"(?:增长|上涨|上升|增加|提升|提高|回升|走高|下降|下跌|降低|减少|下滑|回落|回降|跌|涨|收窄|扩大)"
_DOWN = {"下降", "下跌", "降低", "减少", "下滑", "回落", "回降", "跌", "收窄"}
_REF = r"(?:环比|同比|较上月|较上周|较前一周|较上年同期|较去年同期|较前值)"
_NUM = r"[+-]?\d+(?:\.\d+)?"
_POINTS = r"(?:个?百分点|个?基点|[bB][pP][sS]?)"
_RELATIVE = re.compile(rf"(?P<metric>{_AMOUNT})(?P<ref>{_REF})(?P<move>{_MOVE})(?:了)?(?P<n>{_NUM})%(?![\d.])")
_POINT_CHANGE = re.compile(rf"(?P<ref>{_REF})?(?P<move>{_MOVE})(?:了)?(?P<n>{_NUM})(?P<unit>{_POINTS})(?![A-Za-z\d.])")
_SENTENCE = re.compile(r"[。！？；\n]")
_MODAL = re.compile(r"预计|预期|预测|可能|或将|有望|接近|将|约|附近|超过|超出|逾|至少|不低于|以上|以下|分别|假如|如果|尚未|并未|并非|没有|未能|基数")
_MONTH = re.compile(r"(?:20\d{2}年)?(?:1[0-2]|[1-9])月份?")
_BASIS = {"同比": "yoy", "较上年同期": "yoy", "较去年同期": "yoy",
          "较上周": "wow", "较前一周": "wow", "较上月": "mom", "较前值": "explicit_reference"}
_ACCEPTED_STATUSES = {"needs_code_repair"}


def text(value):
    return re.sub(r"\s+", "", normalize("NFKC", value or "")).replace("−", "-")


def decimal(value):
    if value is None:
        return None
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        return None
    return result if result.is_finite() else None


def _quantity(raw, suffixes):
    raw = text(raw)
    for unit in sorted(suffixes, key=len, reverse=True):
        if raw.endswith(unit):
            raw = raw[:-len(unit)]
            break
    return decimal(raw)


def _signed(match):
    n = decimal(match["n"])
    if (match["move"] in _DOWN and match["n"].startswith("+") or
            match["move"] not in _DOWN and n < 0):
        return None
    return -abs(n) if match["move"] in _DOWN else n


def _reference(value, span, row):
    if value == "环比":
        period = text(row.get("period_text"))
        if re.search(r"较上月|较前月|月环比", span) or period and _MONTH.fullmatch(period) and period in span:
            return "mom", "环比"
        return "explicit_reference", "环比"
    return _BASIS.get(value, "unknown"), value


def _has_anchor(row, source, anchor):
    subject = text(row.get("subject"))
    return bool(subject and subject in source or anchor and anchor in text(row.get("statement"))
                and text(row.get("subject")).removesuffix("额") == anchor.removesuffix("额"))


def diagnose(row):
    """Inspect archived quote semantics before spending any physical PDF reads."""
    if (row.get("review_status") not in _ACCEPTED_STATUSES or not set(row.get("diagnostics") or ()) & DIAGNOSTICS
            or row.get("kind") != "observed" or not row.get("raw_value_text") or decimal(row.get("value")) is None):
        return "outside_observed_scalar_scope", None
    quote = text(row.get("quote"))
    statement = text(row.get("statement"))
    if _MODAL.search(quote + statement):
        return "estimated_conditional_or_compound", None
    if "|" in quote:
        return "structured_quote_requires_physical_source", None
    value = decimal(row["value"])
    if row["measure_type"] in {"absolute_change", "rate_change"} and text(row["unit"]) == "%":
        matches = [match for match in _RELATIVE.finditer(quote)
                   if _signed(match) == value and _quantity(row["raw_value_text"], ["%"]) in {value, abs(value)}]
        if len(matches) != 1:
            return "no_unique_amount_relative_move", None
        match = matches[0]
        metric = match["metric"]
        stated = [m for m in _RELATIVE.finditer(statement) if _signed(m) == value
                  and m["metric"].removesuffix("额") == metric.removesuffix("额")
                  and m["ref"] == match["ref"]]
        ref, basis = _reference(match["ref"], quote, row)
        if len(stated) != 1:
            return "relative_statement_disagrees_or_omits_metric", None
        patch = {"measure_type": "relative_change", "unit": "%"}
        return "amount_relative_percentage", {
            "patch": patch, "carrier": match[0], "metric_carrier": metric,
            "printed_basis": basis, "proved_comparison_kind": ref,
            "owner_repeated_in_quote": _has_anchor(row, quote, metric),
            "statement_carrier": stated[0][0],
        }
    explicit = [match for match in _POINT_CHANGE.finditer(quote) if _signed(match) == value]
    if len(explicit) != 1:
        return "no_unique_explicit_point_move", None
    match = explicit[0]
    unit = "bp" if re.fullmatch(r"个?基点|bps?", match["unit"], re.I) else "百分点"
    suffixes = ["个百分点", "百分点", "个基点", "基点", "bp", "bps", "BP", "BPS"]
    if _quantity(row["raw_value_text"], suffixes) not in {value, abs(value)}:
        return "point_raw_value_disagrees", None
    native_rates = set(re.findall(_RATE, quote[:match.start()]))
    stated = [m for m in _POINT_CHANGE.finditer(statement) if _signed(m) == value
              and (bool(re.fullmatch(r"个?基点|bps?", m["unit"], re.I)) == (unit == "bp"))]
    if len(stated) != 1 or len(native_rates) != 1 or not native_rates <= set(re.findall(_RATE, statement)):
        return "explicit_points_without_a_single_matched_rate", None
    metric, = native_rates
    ref, basis = _reference(match["ref"], quote, row)
    patch = {"measure_type": "rate_change", "unit": unit}
    return "explicit_rate_point_difference", {
        "patch": patch, "carrier": match[0], "metric_carrier": metric,
        "printed_basis": basis, "proved_comparison_kind": ref,
        "owner_repeated_in_quote": _has_anchor(row, quote, metric),
        "statement_carrier": stated[0][0],
    }


def _structured(row):
    chunks = text(row["quote"]).split("|")
    if len(chunks) != 3:
        return None
    owner, label, literal = chunks
    if (not owner or owner != text(row.get("subject")) or label != text(row.get("metric"))
            or not re.fullmatch(_NUM + "%", literal) or text(row.get("unit")) != "%"):
        return None
    value = decimal(row.get("value"))
    if _quantity(row["raw_value_text"], ["%"]) != value or _quantity(literal, ["%"]) != value:
        return None
    return owner, label, literal


def _normalized_box(page, rect):
    width, height = page.rect.width, page.rect.height
    return [round(x / (height if i % 2 else width), 8) for i, x in enumerate(rect)]


def _inside(evidence, box):
    return any(outer[0] - .002 <= box[0] < box[2] <= outer[2] + .002
               and outer[1] - .002 <= box[1] < box[3] <= outer[3] + .002
               for outer in evidence.get("bboxes", ()) if len(outer) == 4)


def percentage_tables(page):
    """Read table rows directly from the PDF vector grid and retain cell coordinates."""
    return [
        [(cells, geometry.cells) for cells, geometry in zip(table.extract(), table.rows)]
        for table in page.find_tables().tables
    ]


def _rate_matches(current, prior, printed):
    from decimal import ROUND_HALF_UP

    current, prior, expected = decimal(current), decimal(prior), _quantity(printed, ["%"])
    if current is None or prior is None or not prior or expected is None:
        return False
    precision = Decimal(1).scaleb(expected.as_tuple().exponent)
    return ((current - prior) / prior * 100).quantize(precision, rounding=ROUND_HALF_UP) == expected


def prove_grid_percentage(row, page, tables):
    """Bind the printed return, instrument and both identified comparison values."""
    parts = _structured(row)
    if not parts:
        return None
    owner, label, literal = parts
    if label not in {"涨跌", "本期涨跌", "上期涨跌"}:
        return None
    original = row.get("evidence") or {}
    candidates = []
    for table_index, rows in enumerate(tables):
        header = None
        for index, (raw, rects) in enumerate(rows):
            cells = [text(cell) for cell in raw]
            if "合约" in cells or "指标" in cells or "月差" in cells:
                header = cells, rows[index], index
                continue
            if not header or cells.count(owner) != 1 or cells.count(literal) != 1:
                continue
            names, (heading_raw, heading_rects), header_index = header
            owner_col, number_col = cells.index(owner), cells.index(literal)
            if (names.count(label) != 1 or names[number_col] != label
                    or names[owner_col] not in {"合约", "指标"}):
                continue
            period_columns = {
                "涨跌": ("前一日收盘价", "前两日收盘价"),
                "本期涨跌": ("本期", "前一期"),
                "上期涨跌": ("前一期", "前两期"),
            }[label]
            if not all(names.count(period) == 1 for period in period_columns):
                continue
            newer_col, older_col = (names.index(period) for period in period_columns)
            if not _rate_matches(cells[newer_col], cells[older_col], literal):
                continue
            required = [
                ("owner", index, owner_col, raw[owner_col], rects[owner_col]),
                ("return", index, number_col, raw[number_col], rects[number_col]),
                ("return_header", header_index, number_col, heading_raw[number_col], heading_rects[number_col]),
            ]
            for name, column in zip(("newer", "older"), (newer_col, older_col)):
                required.extend([
                    (name, index, column, raw[column], rects[column]),
                    (name + "_header", header_index, column, heading_raw[column], heading_rects[column]),
                ])
            if label != "涨跌" and names.count("更新频率") == 1:
                col = names.index("更新频率")
                required.append(("publication_frequency", index, col, raw[col], rects[col]))
            if any(rect is None for _, _, _, _, rect in required):
                continue
            observed = [
                {"role": role, "row": line, "column": column, "text": printed, "bbox": _normalized_box(page, rect)}
                for role, line, column, printed, rect in required
            ]
            if not all(_inside(original, cell["bbox"]) for cell in observed):
                continue
            candidates.append({
                "pdf_table_index": table_index, "physical_page": row["page_number"],
                "table_cells": observed, "comparison_carrier": list(period_columns),
                "patch": {"measure_type": "relative_change", "unit": "%"},
                "evidence": {
                    "source_kind": "physical_pdf_table_cells", "page_number": row["page_number"],
                    "block_ids": [f"p{row['page_number']}-pdf-grid{table_index}-r{cell['row']}-c{cell['column']}"
                                  for cell in observed],
                    "bboxes": [cell["bbox"] for cell in observed],
                    "matched_text": " | ".join(cell["text"] for cell in observed),
                },
            })
    return candidates[0] if len(candidates) == 1 else None


def _native_blocks(page):
    return [
        {"text": "\n".join("".join(span["text"] for span in line["spans"]) for line in block["lines"]),
         "bbox": _normalized_box(page, block["bbox"]), "id": f"p{page.number + 1}-pdf-block{i}"}
        for i, block in enumerate(page.get_text("dict", flags=1 | 2 | 32)["blocks"]) if block.get("lines")
    ]


def _source_role(row, source):
    role, name = row.get("source_role"), text(row.get("source_name"))
    if role == "unknown":
        return not name
    return role == "data_producer" and bool(name and name in source)


def _prose_owner(row, quote, context):
    owner = text(row.get("subject"))
    if not owner:
        return False
    if owner in quote or owner in _MONTH.sub("", quote):
        return True
    # A macro amount may carry an explicit month between the country and the
    # indicator. The country must be written in the same local paragraph.
    macro = re.fullmatch(r"(?P<country>美国|中国|英国|德国|日本|欧元区)(?P<metric>核心零售销售额?|零售销售额?)", owner)
    if not macro:
        return False
    country, metric = macro["country"], macro["metric"]
    prefix, _, _ = context.partition(quote)
    previous = _SENTENCE.split(prefix.rstrip("。！？；"))[-1][-160:]
    other_places = set(re.findall(r"美国|中国|英国|德国|日本|欧元区", previous + quote))
    return (metric in quote and other_places == {country}
            and not re.search(r"剔除|扣除|除去", quote) and ("核心" in quote) == metric.startswith("核心"))


def _native_evidence(row, physical, blocks, quote):
    from .historical_admitted_fact_geometry import _physical_native_search

    native = _physical_native_search({**row, "quote": quote}, {"page_number": row["page_number"]}, physical)
    if not native or not all(_inside(row["evidence"], box) for box in native["bboxes"]):
        return None
    # Use exactly one physical paragraph to keep attribution and period local.
    compact = text(quote)
    contexts = [block for block in blocks if text(block["text"]).count(compact) == 1]
    if len(contexts) != 1:
        return None
    return native, contexts[0]


def _normalized_source_span(source, match):
    """Translate a whitespace-insensitive match back to original PDF text."""
    positions = []
    for index, char in enumerate(source):
        positions.extend([index] * len(text(char)))
    return source[positions[match.start()]:positions[match.end() - 1] + 1]


def _visual_macro_quote(row, blocks):
    parts = _structured(row)
    if not parts:
        return None
    owner, label, literal = parts
    if not _prose_owner(row, owner, owner) or not re.fullmatch(r"(?:美国|中国|英国|德国|日本|欧元区)(?:核心)?零售销售额?", owner):
        return None
    hits = []
    for block in blocks:
        compact = text(block["text"])
        for match in re.finditer(rf"(?:20\d{{2}}年)?(?:1[0-2]|[1-9])月(?:核心)?零售销售额?"
                                 rf"{re.escape(label)}{re.escape(literal)}(?![\d.])", compact):
            hit = _normalized_source_span(block["text"], match)
            if _prose_owner(row, text(hit), compact):
                hits.append(hit)
    if len(hits) != 1:
        return None
    return hits[0]


def prove_percentage_change(row, physical, tables=None):
    """Return a field proof plus any remaining blockers after original-page checks."""
    reason, candidate = diagnose(row)
    if not candidate and reason != "structured_quote_requires_physical_source":
        return reason, None
    if physical.rotation or physical.number + 1 != row["page_number"] or not (row.get("evidence") or {}).get("bboxes"):
        return "physical_page_or_original_geometry_unproved", None
    if reason == "structured_quote_requires_physical_source":
        table = prove_grid_percentage(row, physical, tables if tables is not None else percentage_tables(physical))
        if table:
            return "printed_grid_relative_percentage_field_proved", {
                **table, "blockers": ["remaining_metric_and_comparison_fields_require_scoped_review"]
            }
    blocks = _native_blocks(physical)
    candidate_row = row
    visual = reason == "structured_quote_requires_physical_source"
    if visual:
        quote = _visual_macro_quote(row, blocks)
        if not quote:
            return "no_physical_grid_or_unambiguous_native_paragraph", None
        candidate_row = {**row, "quote": quote, "statement": f"{row['subject']} {quote}"}
        reason, candidate = diagnose(candidate_row)
        if not candidate:
            return reason, None
    native_result = _native_evidence(row, physical, blocks, candidate_row["quote"])
    if not native_result:
        return "quote_does_not_rebind_to_original_physical_paragraph", None
    found, paragraph = native_result
    compact, source = text(candidate_row["quote"]), text(paragraph["text"])
    result = {"rule_version": VERSION, **candidate, "evidence": found, "source_paragraph": paragraph,
              "original_quote": row["quote"], "proved_quote": candidate_row["quote"], "visual_quote_rebound": visual}
    blockers = []
    if not _prose_owner(row, compact, source):
        blockers.append("owner_unproved_in_physical_paragraph")
    if not _source_role(row, source):
        blockers.append("source_name_or_role_unproved")
    if row.get("asof") or row.get("period_text") and text(row["period_text"]) not in compact:
        blockers.append("structured_observation_date_or_period_unproved")
    if (row.get("comparison_basis_text") and text(row["comparison_basis_text"]) not in compact
            or row.get("comparison_kind") not in {candidate["proved_comparison_kind"], "unknown", "explicit_reference"}):
        blockers.append("existing_comparison_period_or_basis_unproved")
    if set(row["diagnostics"]) - DIAGNOSTICS:
        blockers.append("other_diagnostics_require_evidence")
    result["blockers"] = blockers
    return reason, result


def revised_fact(row, proof, products):
    """Keep a source-proved corrected fact pending independent semantic review."""
    from .luna_digest_v2_contract import _validate_decimal_binding, _validate_fact_measure
    from .luna_digest_v2_fact_norm import enrich_fact_normalization

    if not proof or proof["blockers"]:
        return None
    updated = {
        **row, **proof["patch"], "quote": proof["proved_quote"],
        "comparison_kind": proof["proved_comparison_kind"], "comparison_basis_text": proof["printed_basis"],
    }
    if proof["visual_quote_rebound"]:
        period = text(row.get("period_text"))
        carrier = proof["carrier"][len(proof["metric_carrier"]):]
        updated["statement"] = f"{row['subject']}{period}{carrier}。"
    bound = proof["evidence"]["matched_text"]
    if _validate_decimal_binding(
        updated["raw_value_text"], str(updated["value"]), bound,
        measure_type=updated["measure_type"], unit=updated["unit"],
    ) or _validate_fact_measure(updated, updated["quote"], sentence_proof=proof["source_paragraph"]["text"]):
        return None
    return {
        **updated, **enrich_fact_normalization(updated, products),
        "evidence": proof["evidence"], "review_status": "review_required",
        "review_reason": "source_proved_percentage_change_awaiting_independent_review", "diagnostics": [],
        "percentage_change_proof": {
            **proof, "original_evidence": row.get("evidence"), "original_diagnostics": row["diagnostics"],
            "original_fields": {key: row.get(key) for key in
                                (*proof["patch"], "quote", "statement", "comparison_kind", "comparison_basis_text",
                                 "review_status", "review_reason", "review_revision_fields")},
        },
    }


def reconcile_initial_facts(facts, pages, pdf, pdf_sha, products=None):
    """Use the same original-page proof on newly extracted pending facts."""
    import pymupdf

    from .paths import local_path, sha256
    from .prepare import PYMUPDF_LOCK

    targets = []
    for row in facts:
        reason, candidate = diagnose(row)
        if row["page_number"] not in pages:
            continue
        if candidate or reason == "structured_quote_requires_physical_source" and _structured(row):
            targets.append(row)
    if not targets:
        return facts
    path = local_path(pdf)
    if sha256(path) != pdf_sha:
        raise ValueError("Percentage-change initial PDF checksum differs")
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for row in targets:
            # Grid results are evidence only and cannot change an extraction.
            _, proof = prove_percentage_change(row, source[row["page_number"] - 1], tables=[])
            corrected = revised_fact(row, proof, products)
            if corrected:
                changes[row["item_id"]] = corrected
    return [changes.get(row["item_id"], row) for row in facts]
