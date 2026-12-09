"""Prove narrow continued claims with original native PDF text and coordinates."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
import re

from .luna_digest_v2_router import _bbox_union, _native_column_flows, _normalized_chain_map, bind_quote_to_page, normalize_binding_text

VERSION = "continued-claim-evidence-v1"
_NUMBER = r"\d{1,12}(?:\.\d{1,6})?"
_INVENTORY_ROW = re.compile(r"(?P<region>[\u3400-\u9fff]{2,8})(?P<stock>\d{1,9})吨[（(](?:(?P<direction>增|减)(?P<amount>\d{1,9})|(?P<flat>平))[）)]")
_INVENTORY_HEADER = re.compile(
    r"【短评-(?P<product>[\u3400-\u9fff]{2,8})】(?P<source>[A-Za-z]+)统计全国\d{1,4}家独立(?P=product)企业样本"
    r"：全国库存量(?P<stock>\d{1,9})吨，环比(?P<rate_direction>增|减)\d+(?:\.\d+)?%，"
    r"(?P<direction>增|减)(?P<amount>\d{1,9})吨。其中"
)
_IMPORT = re.compile(
    rf"(?P<period>(?P<first>1[0-2]|[1-9])[–-](?P<last>1[0-2]|[1-9])月)(?P<subject>我国铁矿砂及其精矿)"
    rf"累计进口(?P<level>{_NUMBER})亿吨[（(]同比\+(?P<increase>{_NUMBER})%[）)]"
)
_EXPORT = re.compile(
    rf"据USDA出口销售数据显示，\d{{1,2}}月\d{{1,2}}日至\d{{1,2}}月\d{{1,2}}日当周美国出口销售大豆{_NUMBER}万吨，"
    rf"当前年度累计出口销售大豆{_NUMBER}万吨，同比增加{_NUMBER}万吨；其中当周对中国出口销售大豆{_NUMBER}万吨，"
    rf"(?P<scope>当前年度对中国累计出口销售(?P<amount>{_NUMBER})万吨)"
)
_FOOTER = re.compile(r"^(?:(?:请务必|仅供|免责声明|免责条款)|\d+(?:/\d+)?$)")


def _text(value):
    return normalize_binding_text(value or "").translate(str.maketrans({"（": "(", "）": ")", "％": "%"}))


def _amount(row, raw, value):
    try:
        return _text(row.get("raw_value_text")) == raw and Decimal(str(row.get("value"))) == Decimal(value)
    except InvalidOperation:
        return False


def _span(page_number, blocks, matched_text, quote_fragment):
    return {
        "page_number": page_number,
        "matched_text": matched_text,
        "quote_fragment": quote_fragment,
        "block_ids": [block["id"] for block in blocks],
        "bboxes": [block["bbox"] for block in blocks],
    }


def _proof(page_number, spans, source_kind):
    main = next(span for span in spans if span["page_number"] == page_number)
    return {
        "source_kind": source_kind,
        "page_number": page_number,
        "block_ids": main["block_ids"],
        "bboxes": main["bboxes"],
        "bbox_union": _bbox_union(main["bboxes"]),
        "matched_text": "\n".join(span["matched_text"] for span in spans),
        "page_spans": spans,
        "rule_version": VERSION,
    }


def _native_original(doc_page, page):
    from .prepare import _bbox

    coordinates = {}
    for block in page.get("blocks", []):
        if block.get("id") and block.get("bbox") and block.get("text"):
            key = tuple(block["bbox"]), _text(block["text"])
            coordinates.setdefault(key, []).append(block)
    mapped = []
    for block in doc_page.get_text("blocks", sort=False):
        if len(block) < 7 or block[6] != 0:
            continue
        key = tuple(_bbox(block[:4], doc_page)), _text(block[4])
        candidates = coordinates.get(key, ())
        if len(candidates) == 1:
            mapped.append(candidates[0])
    return mapped


def _native_chains(page):
    blocks = [b for b in page.get("blocks", []) if b.get("text") and b.get("bbox")]
    chains = _native_column_flows(blocks)
    covered = {block["id"] for chain in chains for block in chain}
    return chains + [[block] for block in blocks if block["id"] not in covered]


def _raw_span(chain, mapping, raw, start, stop):
    ids = list(dict.fromkeys(i for i, _ in mapping[start:stop]))
    return [chain[i] for i in ids], raw[mapping[start][1]:mapping[stop - 1][1] + 1]


def _inventory(row, page, original):
    quote = _text(row.get("quote"))
    statement = _text(row.get("statement")).rstrip("。")
    if (
        row.get("metric_category") != "inventory"
        or row.get("measure_type") != "absolute_change"
        or row.get("unit") != "吨"
        or row.get("comparison_kind") != "unknown"
        or row.get("period_text") != "当前统计"
        or row.get("source_role") != "data_producer"
        or row.get("asof")
        or not re.fullmatch(r"[\u3400-\u9fff]{2,8}\d{1,9}\((?:增|减)\d{1,9}\)", quote)
    ):
        return None
    pinned = {block["id"] for block in original}
    matches = []
    for chain in _native_chains(page):
        text, mapping, raw = _normalized_chain_map(chain, "binding")
        normalized = _text(text)
        for header in _INVENTORY_HEADER.finditer(normalized):
            end = normalized.find("。", header.end())
            if end < 0 or end - header.end() > 240:
                continue
            if row.get("subject") != header["product"] or row.get("source_name") != header["source"]:
                continue
            cohort = normalized[header.end():end].split("，")
            entries = [_INVENTORY_ROW.fullmatch(piece) for piece in cohort]
            if not 3 <= len(entries) <= 15 or any(entry is None for entry in entries):
                continue
            if len({entry["region"] for entry in entries}) != len(entries):
                continue
            total = sum(int(entry["stock"]) for entry in entries)
            net = sum(int(entry["amount"] or 0) * (-1 if entry["direction"] == "减" else 1) for entry in entries)
            signed = int(header["amount"]) * (-1 if header["direction"] == "减" else 1)
            if total != int(header["stock"]) or net != signed or header["rate_direction"] != header["direction"]:
                continue
            offset = header.end()
            for part, entry in zip(cohort, entries):
                direction, number = entry["direction"], entry["amount"]
                if (
                    number and part.replace("吨(", "(") == quote
                    and row.get("metric") == entry["region"] + header["product"] + "库存变化"
                    and row.get("comparison_basis_text") == direction
                    and _amount(row, number, ("-" if direction == "减" else "") + number)
                    and statement == entry["region"] + header["product"] + "库存" + ("减少" if direction == "减" else "增加") + number + "吨"
                ):
                    body_blocks, body = _raw_span(chain, mapping, raw, header.start(), end + 1)
                    _, exact = _raw_span(chain, mapping, raw, offset, offset + len(part))
                    bound = bind_quote_to_page(exact, page)
                    if bound and set(block["id"] for block in body_blocks) <= pinned:
                        matches.append((exact, _span(page["page_number"], body_blocks, body, exact)))
                offset += len(part) + 1
    if len(matches) != 1:
        return None
    quote, span = matches[0]
    return {"quote": quote}, _proof(page["page_number"], [span], "native_reconciled_inventory_group")


def _lexical_join(quote, left, right):
    if left.endswith(("。", "！", "？")):
        return
    for cut in range(4, len(quote) - 3):
        if left.endswith(quote[:cut]) and right.startswith(quote[cut:]):
            yield cut


def _in_lane(block, target):
    box, other = block["bbox"], target["bbox"]
    return abs(box[0] - other[0]) <= .03 and box[2] - box[0] >= .22


def _same_column_ends(left, right, left_group, right_group):
    a, b = left["bbox"], right["bbox"]
    if not (.75 <= a[3] <= .94 and .033 <= b[1] <= .32 and abs(a[0] - b[0]) <= .025):
        return False
    h1, h2 = a[3] - a[1], b[3] - b[1]
    if min(h1, h2) <= 0 or min(a[2], b[2]) <= max(a[0], b[0]):
        return False
    if max(h1, h2) > min(h1, h2) * 1.5:
        return False
    if min(a[2], b[2]) - max(a[0], b[0]) < .75 * min(a[2] - a[0], b[2] - b[0]):
        return False
    later = [block for block in left_group if a[3] <= block["bbox"][1] < .95 and _in_lane(block, left)]
    earlier = [block for block in right_group if .033 < block["bbox"][1] and block["bbox"][3] <= b[1] and _in_lane(block, right)]
    return not any(len(_text(block["text"])) > 6 and not _FOOTER.match(_text(block["text"])) for block in later + earlier)


def _verified_fact(row, text, quote):
    measure = row.get("measure_type")
    statement = _text(row.get("statement")).rstrip("。")
    if (
        measure == "relative_change" and row.get("unit") == "%" and row.get("metric_category") == "supply"
        and row.get("comparison_kind") == "yoy" and row.get("comparison_basis_text") == "同比"
        and not row.get("source_name") and row.get("source_role") == "unknown"
    ):
        matches = [match for match in _IMPORT.finditer(text) if match[0].endswith(quote)]
        if len(matches) == 1:
            match = matches[0]
            change = match["increase"]
            if (
                int(match["first"]) < int(match["last"]) and _text(row.get("period_text")) == _text(match["period"])
                and row.get("subject") == match["subject"]
                and row.get("metric") == match["subject"] + "累计进口同比变化"
                and statement == _text(match["period"]) + match["subject"] + "累计进口同比增长" + change + "%"
                and _amount(row, change + "%", change)
            ):
                return {}
    if (
        measure == "level" and row.get("unit") == "万吨" and row.get("metric_category") == "demand"
        and row.get("comparison_kind") == "unknown" and not row.get("comparison_basis_text")
        and row.get("source_name") == "USDA" and row.get("source_role") == "data_producer"
        and row.get("subject") == "大豆" and row.get("period_text") == "当前年度"
        and row.get("metric") == "中国当前年度累计出口销售大豆"
    ):
        hits = [match for match in _EXPORT.finditer(text) if match["scope"] == quote]
        if len(hits) == 1:
            amount = hits[0]["amount"]
            if _amount(row, amount, amount) and statement == "美国当前年度对中国累计出口销售大豆" + amount + "万吨":
                return {"metric": "美国当前年度对中国累计出口销售大豆"}
    return None


def _page_seam(page, pages, doc, quote):
    n = page["page_number"]
    found = []
    for left_number in (n - 1, n):
        right_number = left_number + 1
        if left_number not in pages or right_number not in pages:
            continue
        left = _native_original(doc[left_number - 1], pages[left_number])
        right = _native_original(doc[right_number - 1], pages[right_number])
        for a in left:
            if a["bbox"][3] < .75:
                continue
            for b in right:
                if not _same_column_ends(a, b, left, right):
                    continue
                for split in _lexical_join(quote, _text(a["text"]), _text(b["text"])):
                    ai = left.index(a)
                    context = [block for block in left[max(0, ai - 2):ai] if _in_lane(block, a)] + [a]
                    left_context = "\n".join(block["text"].strip() for block in context)
                    right_context = b["text"].strip()
                    a_norm, a_map, a_raw = _normalized_chain_map([a], "binding")
                    b_norm, b_map, b_raw = _normalized_chain_map([b], "binding")
                    _, first = _raw_span([a], a_map, a_raw, len(a_norm) - split, len(a_norm))
                    _, second = _raw_span([b], b_map, b_raw, 0, len(quote) - split)
                    if _text(first + second) != quote:
                        continue
                    spans = [
                        _span(left_number, context, left_context, first),
                        _span(right_number, [b], right_context, second),
                    ]
                    found.append(_proof(n, spans, "native_continued_quote"))
    if len(found) != 1 or any(quote in _text(doc_page.get_text()) for doc_page in doc):
        return None
    return found[0]


def recover(row, kind, page, pages, source=None):
    """Prove a narrowly typed claim in the same active PDF, with its physical spans."""
    if kind != "facts" or row.get("kind") != "observed" or not page or source is None:
        return None
    n = page.get("page_number")
    if n not in pages or row.get("page_number", n) != n or row.get("asof"):
        return None
    if row.get("metric_category") not in {"inventory", "supply", "demand"}:
        return None
    quote = _text(row.get("quote"))
    if not quote or bind_quote_to_page(row.get("quote"), page):
        return None
    local = row.get("metric_category") == "inventory" and re.fullmatch(r"[\u3400-\u9fff]{2,8}\d{1,9}\((?:增|减)\d{1,9}\)", quote)
    seam = row.get("metric_category") in {"supply", "demand"} and 12 <= len(quote) <= 120
    if seam:
        seam = any(
            any(quote[:4] in _text(block.get("text")) for block in pages[left].get("blocks", ()))
            and any(quote[-4:] in _text(block.get("text")) for block in pages[left + 1].get("blocks", ()))
            for left in (n - 1, n) if left in pages and left + 1 in pages
        )
    if not local and not seam:
        return None
    doc = source()
    if doc is None or not 1 <= n <= len(doc):
        return None
    if local:
        return _inventory(row, page, _native_original(doc[n - 1], page))
    proof = _page_seam(page, pages, doc, quote)
    if proof is None:
        return None
    fields = _verified_fact(row, _text(proof["matched_text"]), quote)
    if fields is None:
        return None
    return fields, {**proof, "source_kind": "native_continued_fact"}


def locate(row, kind, page, pages, source):
    """Locate a unique verbatim seam for audit without authorizing its claim."""
    if kind not in {"facts", "views"} or not page or source is None:
        return None
    n = page.get("page_number")
    quote = _text(row.get("quote"))
    if n not in pages or row.get("page_number", n) != n or not 8 <= len(quote) <= 800:
        return None
    doc = source()
    return _page_seam(page, pages, doc, quote) if doc is not None and 1 <= n <= len(doc) else None
