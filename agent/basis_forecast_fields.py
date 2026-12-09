"""Field-level correction for a complete, named basis forecast.

The direction of a basis is not an outright product-price direction.  This
rule only removes price fields after the complete sentence is verified against
the original PDF and its archived page geometry.  It leaves the basis view and
other independently supported fields intact.
"""

from __future__ import annotations

import re

from .historical_view_fields import _proof, _text
from .historical_edition_identity_preflight import clean, native_lines
from .historical_issue_date_facts import _cover_report_date
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS


VERSION = "basis-forecast-fields-v1"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_SENTENCE_END = "。！？!?；;"
_NO_EXTRA = ("价格", "期价", "盘面", "合约", "现货和", "现货及", "及基差", "和基差",
             "支撑", "压制", "利多", "利空", "看多", "看空", "买入", "卖出")
_PREDICATE = r"震荡偏弱|震荡偏强|偏弱|偏强|走弱|走强|下行|上行|坚挺|疲弱|持稳|稳定"
_LINK = r"(?:短期内|短期|中期|长期|近期|后续|未来|本周|下周|仍将|或将|将|仍|继续|持续|维持|保持|预计|预期|或|大概率|进一步|震荡|格局|态势|不变){0,7}"
_POLARITY = {"震荡偏弱": "weak", "偏弱": "weak", "走弱": "weak", "下行": "weak", "疲弱": "weak",
             "震荡偏强": "strong", "偏强": "strong", "走强": "strong", "上行": "strong", "坚挺": "strong",
             "持稳": "steady", "稳定": "steady"}
_TIME = re.compile(r"短期内|短期|中期|长期|近期|后续|未来|本周|下周")
_CONDITION_OR_QUOTE = re.compile(r"若|如果|一旦|除非|前提|据.{0,15}(?:称|表示|预测)|援引|[“”「」]")
_FOLLOWING_PRICE = re.compile(r"^(?:因此|因而|这将|从而|故|由此).{0,40}(?:价格|期价|盘面|现货价|期货价).{0,30}(?:上涨|下跌|上行|下行|走强|走弱|偏强|偏弱|支撑|压制)")
_PAGE_HEADER_DATE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日(?:星期[一二三四五六日天])?")


def _header_dates(page):
    """Collect only standalone native date lines at the actual top of a page."""
    from datetime import date

    found = []
    for line in native_lines(page):
        box = line["box"]
        if box[1] >= .08 or box[3] >= .09:
            continue
        match = _PAGE_HEADER_DATE.fullmatch(clean(line["text"]))
        if not match:
            continue
        try:
            stamp = date(*(int(value) for value in match.groups()))
        except ValueError:
            return None
        found.append((stamp, line))
    return found if found and len({stamp for stamp, _ in found}) == 1 else None


def _named_basis(text: str, target: str):
    if not text or any(token in text for token in _NO_EXTRA):
        return None
    pattern = (rf"(?:预计|预期|料|或将|仍将)?{re.escape(target)}(?:现货)?基差"
               rf"{_LINK}(?P<predicate>{_PREDICATE})(?:格局|态势|趋势)?(?:不变|为主|运行|调整)?")
    match = re.fullmatch(pattern, text.rstrip(_SENTENCE_END))
    if not match:
        return None
    return _POLARITY[match["predicate"]], tuple(_TIME.findall(text))


def surface(row: dict) -> bool:
    """Cheap semantic screen; this alone never authorizes a field correction."""
    if (row.get("topic_slot") != "basis_spread"
            or row.get("stance_type") != "fundamental_driver"
            or row.get("assertion_role") != "forecast_or_view"
            or row.get("attribution_kind") != "author"
            or row.get("strategy_action") not in {None, "none"}
            or row.get("condition_text")
            or any(row.get(k) for k in ("contract", "entry_zone", "stop_loss", "target_zone",
                                          "long_leg", "short_leg", "horizon_start", "horizon_end"))
            or row.get("price_level") not in {None, "unknown"}):
        return False
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return False
    quote = _text(row.get("quote"))
    if not 8 <= len(quote) <= 100 or not quote.endswith(tuple(_SENTENCE_END)):
        return False
    parsed = _named_basis(quote, target)
    if parsed is None:
        return False
    subject = _text(row.get("subject"))
    if subject not in {target + "基差", target + "现货基差"}:
        return False
    statement = _text(row.get("statement"))
    stated = _named_basis(statement, target)
    if stated != parsed:
        return False
    if row.get("horizon_text") and _text(row["horizon_text"]) not in quote:
        return False
    return row.get("price_direction") in {None, "unknown", "up", "down", "flat", "range"}


def source_proof(row: dict, page: dict, physical_page, *, report_date=None) -> dict | None:
    """Check the archived source box, unique whole sentence, and original PDF."""
    if (not surface(row) or row.get("page_number") != page.get("page_number")
            or physical_page.number + 1 != row.get("page_number") or physical_page.rotation):
        return None
    cover_date = _cover_report_date(physical_page.parent[0])
    cover_headers = _header_dates(physical_page.parent[0])
    page_headers = _header_dates(physical_page)
    if cover_date is None or not cover_headers or not page_headers:
        return None
    page_date = page_headers[0][0]
    if (cover_headers[0][0] != cover_date or page_date != cover_date
            or report_date and report_date != cover_date.isoformat()):
        return None
    evidence = row.get("evidence") or {}
    proof = _proof(row, page, evidence)
    if (not proof or proof.get("source_kind") not in _NATIVE
            or proof.get("source_kind") != evidence.get("source_kind")
            or _text(proof.get("matched_text")) != _text(evidence.get("matched_text"))):
        return None
    quote = _text(row["quote"])
    source = _text(proof["matched_text"])
    if source.count(quote) != 1:
        return None
    width, height = physical_page.rect.width, physical_page.rect.height
    boxes = [physical_page.get_textbox((x0 * width - .35, y0 * height - .35,
                                        x1 * width + .35, y1 * height + .35))
             for x0, y0, x1, y1 in proof["bboxes"]]
    physical = _text(physical_page.get_text())
    if (_text("".join(boxes)) != source or physical.count(quote) != 1):
        return None
    # Check the adjoining physical sentences, including text outside the
    # selected cached block. This prevents a clipped block from hiding scope.
    before, _, after = physical.partition(quote)
    if before and before[-1] not in _SENTENCE_END:
        return None
    previous = re.split(r"[。！？!?；;]", before.rstrip(_SENTENCE_END))[-1]
    following = re.split(r"[。！？!?；;]", after, maxsplit=1)[0]
    if (_CONDITION_OR_QUOTE.search(previous) or _CONDITION_OR_QUOTE.search(following)
            or _FOLLOWING_PRICE.search(following)):
        return None
    return {"rule_version": VERSION, "page_number": row["page_number"],
            "report_date": cover_date.isoformat(), "page_header_date": page_date.isoformat(),
            "cover_header_lines": [line for _, line in cover_headers],
            "page_header_lines": [line for _, line in page_headers],
            "source_kind": proof["source_kind"], "block_ids": proof["block_ids"],
            "bboxes": proof["bboxes"], "quote": row["quote"]}


def project_candidate(row: dict, page: dict, physical_page, *, report_date=None) -> dict:
    """Return only price fields that must change, or an empty patch.

    The optional ``report_date`` must agree with the PDF cover and page header.
    The caller also binds the PDF checksum to its archived report bundle.
    """
    result = decision(row, page, physical_page, report_date=report_date)
    return result[0] if result else {}


def decision(row: dict, page: dict, physical_page, *, report_date=None) -> tuple[dict, dict] | None:
    """Return a field patch and frozen source proof after one PDF verification."""
    proof = source_proof(row, page, physical_page, report_date=report_date)
    if proof is None:
        return None
    patch = {}
    if row.get("price_direction") not in {None, "unknown"}:
        patch["price_direction"] = None
    if row.get("price_implication") not in {None, "unknown"}:
        patch["price_implication"] = "unknown"
    return (patch, proof) if patch else None
