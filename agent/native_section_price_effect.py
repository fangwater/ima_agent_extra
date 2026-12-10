"""Bind an unnamed price effect to a single commodity's printed report heading."""

import re

from . import native_price_effect_claims as named
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_line_visibility import native_line_visibility
from .native_watermarked_text import native_literal_lines
from .physical_observation_scope import _title_anchors

VERSION = "native-section-price-effect-v1"
# Downstream goods, alternative grades and relative-price instruments can all
# have their own price while appearing under one commodity's report heading.
_OTHER_MARKETS = re.compile(r"矿价|矿端|矿石|精矿|原料|辅料|成品|成材|废料|再生|加工费|价差|基差|升贴水|运费|运价|租金|电价|油价|利润|进口成本|外盘|美盘|美豆|替代品|上下游价格")


def surface(row, products=None):
    if not products or len(set(products)) != 1:
        return "multiple_or_no_report_products", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if PRODUCT_SYNONYMS.get(products[0], products[0]) != target:
        return "report_product_differs", None
    if _OTHER_MARKETS.search(row.get("quote") or ""):
        return "other_possible_priced_object", None
    if named.surface(row, products)[1]:
        return "priced_object_already_named", None
    return named.surface(row, products, section_product=True)


def analyze(row, page, physical, products=None):
    reason, effect = surface(row, products)
    if not effect:
        return reason, None
    target = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    text = _text(physical.get_text())
    if set(detect_page_products({"text": text})) - {target} or _OTHER_MARKETS.search(text):
        return "competing_priced_object_on_page", None
    reason, proof = named.analyze(row, page, physical, products, section_product=True)
    if not proof:
        return reason, None
    bound = proof["source_evidence"]
    titles = _title_anchors(page, physical, target, above=min(box[1] for box in bound["bboxes"]))
    if len(titles) != 1:
        return "single_product_heading_unproved", None
    title, = titles
    lines = native_literal_lines(physical, {"page_number": row["page_number"], "bboxes": [title["bbox"]]}, title["quote"])
    if not lines or not all(native_line_visibility(physical, lines)):
        return "product_heading_not_visibly_printed", None
    proof["fields"]["subject"] = target + effect["priced"]
    return "source_bound_candidate", {**proof, "rule_version": VERSION, "heading": title, "heading_lines": lines}
