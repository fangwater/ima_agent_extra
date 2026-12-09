"""Require source evidence of physical aluminum form for the billet-stock series."""

import re
import unicodedata
from dataclasses import dataclass
from hashlib import sha256 as hash_bytes

import pymupdf

from .paths import ROOT, local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "aluminum-inventory-series-scope-v1"
BILLET_SERIES = "al_billet_stock"
NORM_MARKER = "fact-norm-v7-aluminum-series"
STRUCTURE_FLAG = "source-structure-facts-v21"
BILLET = "billet"
INGOT = "ingot"
PRIMARY = "primary_aluminum"
OTHER = "other_form"
MIXED = "mixed_forms"
UNPROVED = "unproved"

# A product or report header such as 铝, 沪铝, 铝周报 has no physical form.
_FORM = r"电解铝(?:锭|棒)|铝棒|铝锭|原铝|电解铝|氧化铝|铝液|铝板带|铝土矿|再生铝"
_STOCK = r"(?:社会库存|库存|社库|厂库|港存|仓单)"
_FORM_RE = re.compile(_FORM)
_STOCK_RE = re.compile(_STOCK)
_SCOPE_BETWEEN = re.compile(
    r"(?:[的]|国内|主要(?:消费地|市场)|样本(?:企业|市场)|周度|日度|社会|现货|显性|合计|总量|总|地区)*"
)
_BROKEN_AT = re.compile(r"[。；;！!？?]")
_NON_STOCK = re.compile(r"(?:产量|出库|到货|价格|消费|开工|成本|需求|产能)")
_BOUND_QUOTES = {
    "native_block",
    "native_adjacent_blocks",
    "native_multi_blocks",
    "native_continued_quote",
    "ocr_line",
    "ocr_adjacent_lines",
    "ocr_column_lines",
}
_STRONG_FORMS = {
    "铝棒": BILLET,
    "电解铝棒": BILLET,
    "铝锭": INGOT,
    "电解铝锭": INGOT,
    "电解铝": PRIMARY,
    "原铝": PRIMARY,
}


@dataclass(frozen=True)
class InventoryForm:
    form: str
    source_phrase: str | None = None


def compact(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or ""))).replace(
        "−", "-"
    )


def _form(word):
    return _STRONG_FORMS.get(word, OTHER)


def _anchors(source):
    """Get each inventory-bearing noun and ignore disconnected neighboring mentions."""
    anchors = []
    for section in _BROKEN_AT.split(source):
        lexical = list(_FORM_RE.finditer(section))
        for index, match in enumerate(lexical):
            next_start = (
                lexical[index + 1].start() if index + 1 < len(lexical) else len(section)
            )
            between = section[match.end() : next_start]
            stock = _STOCK_RE.match(between) or next(
                (
                    s
                    for s in _STOCK_RE.finditer(between)
                    if _SCOPE_BETWEEN.fullmatch(between[: s.start()])
                ),
                None,
            )
            if stock:
                anchors.append(
                    (
                        _form(match[0]),
                        section[match.start() : match.end() + stock.end()],
                        section[match.end() + stock.end() : next_start],
                    )
                )
    return anchors


def _owner_forms(value):
    """Identify the row's declared form without treating an umbrella term as a subtype."""
    words = {_form(m[0]) for m in _FORM_RE.finditer(value)}
    if PRIMARY in words and words & {BILLET, INGOT}:
        words.remove(PRIMARY)
    return words


def _is_mixed_inventory(value):
    return bool(
        re.search(rf"(?:{_FORM})(?:及|与|和|、|/|\+)(?:{_FORM}){_STOCK}", value)
    )


def classify_inventory_form(fact, *, source_quote=None):
    """Return a conservative classification using a source-bound quote.

    The caller supplies a checked source_quote for historical audit. The ordinary
    projection can use its validated quote, but neighboring evidence alone is
    never positive evidence unless that neighbor is independently bound.
    """
    source = compact(fact.get("quote") if source_quote is None else source_quote)
    subject = compact(fact.get("subject"))
    metric = compact(fact.get("metric"))
    owner = _owner_forms(subject + " " + metric)
    if not source:
        return InventoryForm(UNPROVED)
    if _is_mixed_inventory(source):
        return InventoryForm(MIXED, source)
    if len(owner) > 1:
        return InventoryForm(UNPROVED)
    anchors = _anchors(source)
    forms = {form for form, _, _ in anchors}
    if len(forms) == 1:
        form = next(iter(forms))
        if (
            owner
            and owner != {form}
            and not (owner == {PRIMARY} and form in {BILLET, INGOT})
        ):
            return InventoryForm(UNPROVED)
        return InventoryForm(
            form, next(phrase for k, phrase, _ in anchors if k == form)
        )
    # One explicit row form can disambiguate a quote that lists independent
    # stock figures for multiple forms, but never a sum of those forms.
    if len(forms) > 1 and len(owner) == 1:
        form = next(iter(owner))
        raw = compact(fact.get("raw_value_text"))
        if not raw or not re.fullmatch(r"[+\-]?\d+(?:\.\d+)?", raw):
            return InventoryForm(UNPROVED)
        value = re.compile(r"(?<![+\-0-9.])" + re.escape(raw) + r"(?![0-9.])")
        bound = [(k, phrase) for k, phrase, tail in anchors if value.search(tail)]
        if (
            len(bound) == 1
            and bound[0][0] == form
            and not _NON_STOCK.search(subject + " " + metric)
        ):
            return InventoryForm(form, bound[0][1])
    return InventoryForm(UNPROVED)


def _value_pattern(fact):
    raw = compact(fact.get("raw_value_text"))
    if re.fullmatch(r"[+\-]?\d+(?:\.\d+)?", raw):
        return re.compile(r"(?<![+\-0-9.])" + re.escape(raw) + r"(?![0-9.])")
    return None


def guarded_series_candidate(fact, key):
    """Clear a billet candidate unless the normalized fact's own evidence proves it."""
    if key != BILLET_SERIES:
        return key
    evidence = fact.get("evidence") or {}
    quote = compact(fact.get("quote"))
    if (
        evidence.get("source_kind") not in _BOUND_QUOTES
        or not evidence.get("block_ids")
        or not evidence.get("bboxes")
        or not quote
        or "quote_not_found_on_page" in (fact.get("diagnostics") or ())
        or compact(evidence.get("matched_text")).count(quote) != 1
    ):
        return None
    value = _value_pattern(fact)
    if classify_inventory_form(fact).form != BILLET or value is None:
        return None
    return (
        key
        if any(
            form == BILLET and value.search(tail) for form, _, tail in _anchors(quote)
        )
        else None
    )


def native_quote_proof(row, page):
    ev = row.get("evidence") or {}
    quote = compact(row.get("quote"))
    if (
        not quote
        or page.rotation
        or ev.get("source_kind")
        not in (
            "native_block",
            "native_adjacent_blocks",
            "native_multi_blocks",
        )
    ):
        return None
    boxes = ev.get("bboxes") or []
    if (
        not boxes
        or len(ev.get("block_ids", ())) != len(boxes)
        or any(
            len(box) != 4
            or not 0 <= box[0] < box[2] <= 1
            or not 0 <= box[1] < box[3] <= 1
            for box in boxes
        )
    ):
        return None
    width, height = page.rect.width, page.rect.height
    crops = [
        page.get_textbox(
            pymupdf.Rect(a * width, b * height, c * width, d * height)
            + (-0.25, -0.25, 0.25, 0.25)
        )
        for a, b, c, d in boxes
    ]
    crop = compact("".join(crops))
    if crop.count(quote) != 1 or compact(ev.get("matched_text")).count(quote) != 1:
        return None
    return {
        "layer": "native_bound_quote",
        "bbox": boxes,
        "crop": crop,
        "quote": quote,
        "proof_sha256": hash_bytes(crop.encode()).hexdigest(),
    }


def ocr_quote_proof(row, page, route_page, prepared):
    from .historical_scanned_subreport import _bound_render
    from .luna_digest_v2_router import bind_quote_to_page

    ev = row.get("evidence") or {}
    ids = ev.get("block_ids") or []
    boxes = ev.get("bboxes") or []
    if (
        not ev.get("source_kind", "").startswith("ocr_")
        or not ids
        or len(ids) != len(boxes)
        or not route_page
        or bind_quote_to_page(row["quote"], route_page) != ev
    ):
        return None
    matches = []
    for location, data in prepared:
        frozen = data["pages"][row["page_number"] - 1]
        ocr = frozen.get("ocr") or {}
        if (
            frozen.get("status") != "ocr_required"
            or ocr.get("status") != "complete"
            or ocr.get("region") != [0, 0, 1, 1]
            or ocr.get("rois")
        ):
            continue
        by_id = {x["id"]: x for x in ocr.get("lines", ())}
        if not set(ids) <= by_id.keys() or any(
            x["bbox"] != b or x.get("is_axis_tick") or x.get("overlaps_native")
            for x, b in ((by_id[i], b) for i, b in zip(ids, boxes))
        ):
            continue
        literal = compact("".join(by_id[i]["text"] for i in ids))
        if (
            literal != compact(ev["matched_text"])
            or literal.count(compact(row["quote"])) != 1
        ):
            continue
        dpi = data.get("parse_config", {}).get("dpi")
        if type(dpi) is not int or not 1 <= dpi <= 400:
            continue
        if render := _bound_render(page, frozen, dpi):
            matches.append(
                {
                    "layer": "frozen_full_page_ocr",
                    "prepared_path": relative(location),
                    "prepared_sha256": sha256(location),
                    "original_render": render,
                    "bbox": boxes,
                    "crop": literal,
                    "quote": compact(row["quote"]),
                }
            )
    return (
        matches[0]
        if matches and len({r["original_render"]["sha256"] for r in matches}) == 1
        else None
    )


def prepared_sources(digest, page_count):
    result = []
    for path in sorted((ROOT / "artifacts" / digest / "parse").glob("*/prepared.json")):
        data = read_json(path)
        if (
            data.get("sha256") == digest
            and data.get("parser_version") == "pymupdf-ocr-layout-4"
            and len(data.get("pages", ())) == page_count
        ):
            result.append((path, data))
    return result


def reconcile_normalization(facts, pages, pdf, digest):
    """Apply v21 only to the affected series and verify a kept key against the physical PDF."""
    if not any(r.get("series_candidate_key") == BILLET_SERIES for r in facts):
        return facts
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Aluminum inventory normalization source PDF differs")
    updated = []
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        prepared = None
        for row in facts:
            if row.get("series_candidate_key") != BILLET_SERIES:
                updated.append(row)
                continue
            keep = guarded_series_candidate(row, BILLET_SERIES)
            number = row.get("page_number")
            bound = False
            if (
                keep
                and type(number) is int
                and number in pages
                and 1 <= number <= len(doc)
            ):
                evidence = row["evidence"]
                if evidence.get("page_number") == number:
                    if evidence.get("source_kind", "").startswith("ocr_"):
                        if prepared is None:
                            prepared = prepared_sources(digest, len(doc))
                        bound = ocr_quote_proof(
                            row, doc[number - 1], pages[number], prepared
                        )
                    else:
                        bound = native_quote_proof(row, doc[number - 1])
            updated.append(
                {
                    **row,
                    "series_candidate_key": BILLET_SERIES if bound else None,
                    "norm_rule_version": NORM_MARKER,
                }
            )
    return updated


def retain_stored_normalization(stored, normalized, *, legacy_v21=False):
    """Respect the v21 result during storage-only normalization."""
    candidate = normalized.get("series_candidate_key")
    if candidate not in {None, BILLET_SERIES}:
        return normalized
    if legacy_v21 and candidate == BILLET_SERIES:
        return {
            **normalized,
            "series_candidate_key": None,
            "norm_rule_version": NORM_MARKER,
        }
    if stored.get("norm_rule_version") != NORM_MARKER:
        return normalized
    prior = stored.get("series_candidate_key")
    if prior not in {None, BILLET_SERIES}:
        raise ValueError(
            "Unexpected series key for aluminum inventory normalization marker"
        )
    if prior and guarded_series_candidate(stored, prior) != prior:
        prior = None
    return {
        **normalized,
        "series_candidate_key": prior,
        "norm_rule_version": NORM_MARKER,
    }
