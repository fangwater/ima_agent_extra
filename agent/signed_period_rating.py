"""Read a signed multi-period outlook from the printed contract row of one issue."""

from datetime import date
from hashlib import sha256 as hash_bytes
import re

import pymupdf

from .historical_continuous_issue import _COMPILATION, _page_dates
from .historical_edition_identity_preflight import native_lines, title_strings
from .luna_digest_v2_contract import _resolve_single_symbol
from .luna_digest_v2_router import bind_quote_to_page, normalize_binding_text as text
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines
from .outlook_claim_cells import _same_columns, _same_row, _words
from .period_rating_table import _CONTRACT_MONTH, _HEADER, _HEADING, _LABEL, _PERIOD, _RATINGS, _unique
from .paths import local_path, sha256, write_bytes_atomic
from .prepare import PYMUPDF_LOCK, _bbox
from .price_read_protection import OUTLOOK_ROW_PENDING
from .product_outlook_grid import _whole_cell
from .report_byline import is_person_candidate, resolve_byline

VERSION = "signed-period-rating-v1"
CODE = "bound_signed_period_rating"
REASON = "signed_period_rating_awaiting_independent_review"
_ISSUE = re.compile(r"(?P<publisher>[\u4e00-\u9fff]{2,12}期货)[\u4e00-\u9fff]{2,12}早报[（(]"
                    r"(20\d{2})年(\d{1,2})月(\d{1,2})日[）)]")
_FOOT = re.compile(r"专业研究·创造价值([1-9]\d*)/([1-9]\d*)请务必阅读文末免责条款")
_AUTHORSHIP = re.compile(r"独立[、，,]客观地出具本报告[。．]本报告清晰准确地反映了本人的研究观点")
_DIRECTIONS = {**_RATINGS, "震荡偏强": ("up", "bullish"), "震荡偏弱": ("down", "bearish")}
_ALIASES = {"棕榈": "棕榈油", "螺纹": "螺纹钢"}


def printed_contract(row):
    raw = row.get("contract")
    if row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == ["invalid_contract_format"]:
        return raw if _LABEL.fullmatch(raw or "") else None
    if row.get("review_status") != "ready_for_review" or row.get("diagnostics"):
        return None
    for change in reversed(row.get("code_repairs") or ()):
        if change.get("rule_version") != "page-field-evidence-v8" or change.get("code") != "source_checked_claim_recovery":
            continue
        for step in change["steps"]:
            proof = step.get("source_proof") or {}
            binding = row.get("evidence") or {}
            if (proof.get("rule_version") == "period-rating-table-v1"
                    and proof.get("evidence") == {k: v for k, v in binding.items() if k != "code_repairs"}
                    and step["to"].get("contract") == raw):
                old = step["from"].get("contract")
                return old if _LABEL.fullmatch(old or "") else None
    return None


def candidate(row):
    period = row.get("horizon_text")
    return (row.get("page_number") == 1 and printed_contract(row) is not None and period in _PERIOD
            and row.get("horizon_bucket") == _PERIOD[period] and row.get("topic_slot") == "price"
            and row.get("attribution_kind") == "author" and row.get("stance_type") == "price_outlook"
            and row.get("assertion_role") == "forecast_or_view"
            and row.get("kind") in {"forecast", "viewpoint"} and row.get("strategy_action") == "none"
            and row.get("price_level") in {None, "unknown"}
            and not any(row.get(k) for k in ("driver_tags", "condition_text", "entry_zone", "target_zone",
                                            "stop_loss", "long_leg", "short_leg", "horizon_start", "horizon_end")))


def _marks(lines, predicate):
    return _unique(line for line in lines if predicate(line))


def _same_place(left, right):
    return max(abs(a-b) for a, b in zip(left["bbox"], right["bbox"], strict=True)) <= .012


def signed_issue(document, expected_day=None):
    """Bind the cover, product sections and personal declaration within the printed folio series."""
    if len(document) < 2:
        return None
    paper = [_paper_lines(page) for page in document]
    title = _marks(paper[0], lambda line: line["bbox"][1] < .22 and _ISSUE.fullmatch(line["text"]))
    if not title:
        return None
    match = _ISSUE.fullmatch(title["text"])
    try:
        day = date(*(int(match[g]) for g in (2, 3, 4))).isoformat()
    except ValueError:
        return None
    if (expected_day and day != str(expected_day)) or not native_line_visibility(document[0], [title])[0]:
        return None
    pages = []
    for index, (page, lines) in enumerate(zip(document, paper, strict=True)):
        if page.rotation or page.rect != document[0].rect:
            return None
        header = _marks(lines, lambda x: x["bbox"][1] < .08 and x["text"] == "策略参考")
        footer = _marks(lines, lambda x: x["bbox"][1] > .90 and _FOOT.fullmatch(x["text"]))
        if not header or not footer or not all(native_line_visibility(page, [header, footer])):
            return None
        folio = _FOOT.fullmatch(footer["text"])
        if (int(folio[1]), int(folio[2])) != (index + 1, len(document)):
            return None
        masthead = native_lines(page)
        dates = _page_dates(masthead)
        if dates is None or dates - {day} or any(_COMPILATION.search(x["text"]) for x in masthead):
            return None
        if index and (title_strings(masthead, .23) or not _same_place(pages[0]["header"], header)
                      or not _same_place(pages[0]["footer"], footer)
                      or any(_ISSUE.fullmatch(line["text"]) for line in lines)):
            return None
        pages.append({"page_number": index + 1, "header": header, "footer": footer})
    publisher = match["publisher"]
    signatures = []
    name, codes, team = resolve_byline([p.get_text() for p in document], [],
                                       lambda n: n if is_person_candidate(n) else None, evidence=signatures)
    if not name or team or not re.fullmatch(r"F[0-9]{6,9}/Z[0-9]{6,9}", codes or ""):
        return None
    if len(signatures) != 1 or signatures[0].get("source_index") != len(document)-1:
        return None
    f_code, z_code = codes.split("/")
    labels = ["姓名：" + name, publisher + "投资咨询部", "从业资格证号：" + f_code, "投资咨询证号：" + z_code]
    signature = [_marks(paper[-1], lambda x: x["text"] == s) for s in labels]
    declaration = _marks(paper[-1], lambda x: x["text"].startswith("作者声明：本人"))
    if not all(signature) or not declaration:
        return None
    declaration_lines = [line for line in paper[-1] if abs(line["bbox"][0] - declaration["bbox"][0]) <= .012
                         and declaration["bbox"][1] <= line["bbox"][1] < declaration["bbox"][1] + .15]
    if not _AUTHORSHIP.search("".join(line["text"] for line in declaration_lines)):
        return None
    if (any(abs(line["bbox"][0] - signature[0]["bbox"][0]) > .012 for line in signature)
            or any(not 0 < b["bbox"][1]-a["bbox"][3] < .05 for a, b in zip(signature, signature[1:]))
            or declaration["bbox"][0] <= max(line["bbox"][2] for line in signature)
            or not signature[0]["bbox"][1] < declaration["bbox"][1] < signature[-1]["bbox"][3]
            or not all(native_line_visibility(document[-1], [*signature, *declaration_lines]))):
        return None
    return {"issue": day, "title": title, "publisher": publisher, "pages": pages,
            "signer": {"page_number": len(document), "name": name, "qualification_codes": [f_code, z_code],
                       "signature": signature, "declaration": declaration_lines}}


def prove(row, page, document, issue):
    if not issue or not candidate(row):
        return None
    owner = issue["signer"]["name"]
    if row.get("attribution_name") not in {None, "", owner, issue["publisher"], issue["publisher"] + "投资咨询部"}:
        return None
    raw = bind_quote_to_page(row["quote"], page)
    if (not raw or raw.get("source_kind") != "native_block" or raw.get("page_number") != 1
            or text(raw["matched_text"]) != text(row["quote"]) or not raw.get("bboxes")
            or any(raw[k] != (row.get("evidence") or {}).get(k)
                   for k in ("page_number", "source_kind", "matched_text", "bboxes", "block_ids"))):
        return None
    cover = document[0]
    label = printed_contract(row)
    parsed = _LABEL.fullmatch(label)
    target = row["target_product"]
    if not _CONTRACT_MONTH.fullmatch(parsed["month"]) or _ALIASES.get(parsed["name"], parsed["name"]) != target:
        return None
    ticker = (_resolve_single_symbol(target) or "").upper()
    if not re.fullmatch("[A-Z]{1,3}", ticker) or row["contract"] not in {label, ticker + parsed["month"]}:
        return None
    headings = [(p.number + 1, line, m) for p in document for line in _paper_lines(p)
                if (m := _HEADING.fullmatch(line["text"])) and (m["name"] == target or m["symbol"].upper() == ticker)]
    if len(headings) != 1:
        return None
    n, heading, matched = headings[0]
    if matched["name"] != target or matched["symbol"].upper() != ticker or not native_line_visibility(document[n-1], [heading])[0]:
        return None
    tables = [(table, values) for table in cover.find_tables().tables if (values := table.extract())
              and tuple(text(s or "") for s in values[0][:5]) == _HEADER]
    if len(tables) != 1:
        return None
    table, values = tables[0]
    lines = _paper_lines(cover)
    heading_above = _marks(lines, lambda x: x["text"] == "品种观点参考")
    definition = _marks(lines, lambda x: x["text"].startswith("时间周期说明：短期为一周以内、中期为两周至一月"))
    top = table.bbox[1] / cover.rect.height
    if (not heading_above or not definition or not issue["title"]["bbox"][3] < heading_above["bbox"][1]
            or not heading_above["bbox"][3] < definition["bbox"][1] < definition["bbox"][3] < top
            or any(re.search("转引自|转载自|引自|受访者观点|第三方观点", line["text"])
                   for line in lines if issue["title"]["bbox"][3] <= line["bbox"][1] < top)
            or not all(native_line_visibility(cover, [heading_above, definition]))):
        return None
    indices = [i for i, cells in enumerate(values) if (r := _LABEL.fullmatch(text(cells[0] or "")))
               and _ALIASES.get(r["name"], r["name"]) == target]
    if len(indices) != 1:
        return None
    index, = indices
    period = row["horizon_text"]
    column = _HEADER.index(period)
    printed = [text(v or "") for v in values[index][:5]]
    rating = printed[column]
    if (printed[0] != label or "".join(printed) != text(row["quote"])
            or rating not in _DIRECTIONS or (row["price_direction"], row["price_implication"]) != _DIRECTIONS[rating]
            or row.get("subject") not in {parsed["name"], target, target + period + "价格"}
            or text(row["statement"]).rstrip("。") not in {name + period + rating for name in (parsed["name"], target)}):
        return None
    words = _words(cover)
    cells = {}
    for label, i, j in (("product_header", 0, 0), ("period", 0, column), ("contract", index, 0), ("rating", index, column)):
        rect = table.rows[i].cells[j]
        cell = _whole_cell(cover, words, rect, values[i][j], f"p1-period-r{i}c{j}")
        if not cell:
            return None
        printed_words = [{"text": w["text"], "bbox": _bbox(w["box"], cover)} for w in words if w["id"] in cell["word_ids"]]
        if not all(native_line_visibility(cover, printed_words)):
            return None
        cells[label] = cell
    if (not _same_row(table.rows[index].cells[0], table.rows[index].cells[column])
            or not _same_columns(table.rows[0].cells[column], table.rows[index].cells[column])):
        return None
    # The original block must physically contain the printed row, including both ends.
    if len(raw["bboxes"]) != 1:
        return None
    a, b, c, d = raw["bboxes"][0]
    if any(not (a-.001 <= x < z <= c+.001 and b-.001 <= y < w <= d+.001)
           for x, y, z, w in (cells["contract"]["bbox"], cells["rating"]["bbox"])):
        return None
    return {"rule_version": VERSION, "issue": issue, "target_product": target, "admission": False,
            "contract": ticker + parsed["month"], "product_heading": {"page_number": n, **heading},
            "period": period, "rating": rating, "cells": cells, "original_binding": row["evidence"]}


def correct(row, proof):
    fields = {"attribution_name": proof["issue"]["signer"]["name"], "contract": proof["contract"]}
    cells = proof["cells"]
    source = {"source_kind": "native_outlook_table", "page_number": 1, "table_cells": cells,
              "matched_text": "\n".join(cell["text"] for cell in cells.values()),
              "bboxes": [cell["bbox"] for cell in cells.values()], "block_ids": [cell["id"] for cell in cells.values()]}
    previous = {k: row.get(k) for k in (*fields, "review_status", "review_reason", "diagnostics")}
    receipt = {"rule_version": VERSION, "code": CODE, "previous": previous, "source_proof": proof}
    return {**row, **fields, "review_status": "review_required", "review_reason": REASON,
            "diagnostics": [OUTLOOK_ROW_PENDING], "evidence": source,
            "code_repairs": [*(row.get("code_repairs") or ()), receipt]}


def receipt(row):
    return _unique(change for change in row.get("code_repairs") or ()
                   if change.get("rule_version") == VERSION and change.get("code") == CODE)


def original(row, change):
    return {**row, **change["previous"], "evidence": change["source_proof"]["original_binding"],
            "code_repairs": [r for r in (row.get("code_repairs") or ()) if r is not change]}


def review_source(row):
    step = receipt(row)
    if not step or row.get("diagnostics") != [OUTLOOK_ROW_PENDING]:
        return None
    proof = step["source_proof"]
    if (proof.get("admission") is not False or proof.get("rule_version") != VERSION
            or proof["contract"] != row.get("contract") or proof["target_product"] != row.get("target_product")
            or proof["period"] != row.get("horizon_text") or proof["issue"]["signer"]["name"] != row.get("attribution_name")
            or correct(original(row, step), proof)["evidence"] != row.get("evidence")):
        return None
    return proof


def permitted_support(proof, skips):
    required = {1, proof["product_heading"]["page_number"], proof["issue"]["signer"]["page_number"]}
    return all(row["reason"] != "historical_daily_compilation_tail" and (
        row["page_number"] not in required or
        (row["page_number"] == proof["issue"]["signer"]["page_number"]
         and row["page_number"] not in {1, proof["product_heading"]["page_number"]}
         and row["reason"] == "disclaimer_or_legal_boilerplate")
    ) for row in skips)


def reconcile(rows, pages, pdf, digest, route):
    if 1 not in pages or not any(candidate(row) for row in rows):
        return rows
    path = local_path(pdf)
    if sha256(path) != digest or route.get("pdf_sha256") != digest:
        raise ValueError("Signed period rating source differs from the routed PDF")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        if len(doc) != route["page_count"]:
            raise ValueError("Signed period rating page count differs")
        issue = signed_issue(doc)
        if not issue:
            return rows
        revised = list(rows)
        for i, row in enumerate(rows):
            proof = prove(row, pages[1], doc, issue)
            if proof and permitted_support(proof, route.get("skipped_pages", ())):
                revised[i] = correct(row, proof)
    return revised


def review_inputs(rows, pages, pdf, digest, folder):
    """Reproduce signed cells and attach the actual issue pages to their review batch."""
    sources, contexts, images = {}, {}, {}
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Signed period rating review PDF differs")
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        issue = signed_issue(doc)
        for row in rows:
            recorded = review_source(row)
            if not recorded or prove(original(row, receipt(row)), pages[1], doc, issue) != recorded:
                raise ValueError("Signed period rating does not reproduce its original issue")
            sources[row["item_id"]] = recorded
        for page in doc:
            n = page.number + 1
            raw = page.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
            checksum = hash_bytes(raw).hexdigest()
            image = folder / f"{n}-{checksum}.png"
            if not image.exists():
                write_bytes_atomic(image, raw)
            if sha256(image) != checksum:
                raise ValueError("Signed period rating review page image differs")
            contexts[n] = {"page_number": n, "text": page.get_text(), "image_sha256": checksum}
            images[n] = str(image)
    return sources, contexts, images
