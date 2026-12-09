"""Recover explicitly stated, independently reviewable price outlooks."""

from functools import lru_cache
import re

from .historical_explicit_price_conclusions import (
    _BLOCKED, _CUT, _IMPLICATION, _MARKET, _NATIVE, _PHYSICAL, _TIME,
    _market_class, _owner, _row_guard, analyze,
)
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products

VERSION = "source-bound-explicit-price-companions-v1"

# Bare pressure and limits on a potential move do not assert a direction.
_UP = r"震荡(?:偏强|上行|走强|上涨)|偏强(?:运行|震荡)?|走强|上行|上涨|走高|企稳回升|反弹|上移"
_DOWN = r"震荡(?:偏弱|下行|走弱|下跌)|偏弱(?:运行|震荡)?|承压(?:下行|走弱)|下行|下跌|回落|走弱|走低|下移"
_MODAL = r"预计仍将|预计将|预计|有望|仍将|将会|将|或将|可能"
_MODALITY = {"预计仍将": "forecast", "预计将": "forecast", "预计": "forecast",
             "仍将": "forecast", "将会": "forecast", "将": "forecast",
             "有望": "possible", "或将": "possible", "可能": "possible"}
_SCOPE_CONFLICT = re.compile(
    r"尽管|不过|然而|假如|倘若|情景|概率|空间|幅度|限制|制约|难以|乏力|"
    r"未能|未见|不宜|不及|预计值|普遍预期|机构预期|分别|强于|弱于|相对|高于|低于|"
    r"前提下|条件下|假设|有待|暂且|可能性"
)
_PRICE_CUE = re.compile(r"价格|期价|现货价|盘面|油价|猪价|镍价|铜价|铝价|金价|银价|报价")
_HORIZON_ONLY = {"短期", "短期内", "中期", "长期", "中长期", "下周", "后市", "后续", "未来"}


@lru_cache(maxsize=512)
def _pattern(product):
    return re.compile(
        rf"(?:(?P<front_modal>{_MODAL})?(?P<front_period>{_TIME})?|"
        rf"(?P<lead_period>{_TIME})(?P<lead_modal>{_MODAL}))"
        rf"(?P<owner>{re.escape(product)})?(?P<market>{_MARKET}|现货)"
        rf"(?P<subject_center>运行重心)?(?P<tail_period>{_TIME})?"
        rf"(?P<center_before_modal>运行重心)?(?P<tail_modal>{_MODAL})?"
        rf"(?P<predicate_center>运行重心)?(?:(?P<up>{_UP})|(?P<down>{_DOWN}))"
    )


def _claims(text, target, sole_report):
    if _BLOCKED.search(text) or _SCOPE_CONFLICT.search(text):
        return []
    parts = []
    pattern = _pattern(target)
    for sentence in _CUT.split(text):
        clauses = list(filter(None, re.split(r"[，,]", sentence)))
        for clause in clauses:
            match = pattern.fullmatch(clause)
            if not match:
                continue
            physical = [other for other in clauses if other != clause]
            if any(_PRICE_CUE.search(other) or other.startswith("但")
                   or ("但" in other and not _PHYSICAL.search(other)) for other in physical):
                continue
            owner = match["owner"]
            if not owner and (
                not sole_report or match["market"] in {"价", "价格", "市场价格"}
                or set(detect_page_products({"text": sentence})) != {target}
            ):
                continue
            front_period = match["front_period"] or match["lead_period"]
            if front_period and match["tail_period"]:
                continue
            front, tail = match["front_modal"] or match["lead_modal"], match["tail_modal"]
            if front and tail and not (front == "预计" and tail in {"仍将", "将"}):
                continue
            modal = front or tail or ""
            period = front_period or match["tail_period"] or ""
            if not modal and period not in _HORIZON_ONLY:
                continue
            direction = "up" if match["up"] else "down"
            predicate = match[direction]
            center = sum(bool(match[key]) for key in ("subject_center", "center_before_modal", "predicate_center"))
            if bool(center) != (predicate in {"上移", "下移"}) or center > 1:
                continue
            parts.append({
                "literal": clause, "sentence": sentence, "direction": direction,
                "market": _market_class(match["market"]), "period": period,
                "market_literal": match["market"], "explicit_owner": owner,
                "modal": modal, "modality": _MODALITY.get(modal, "stated_horizon"),
                "predicate": predicate, "center": bool(center), "causal_marker": None,
                "physical_context": physical,
            })
    return parts


def focal_surface(row, products):
    if not _row_guard(row) or row["price_direction"] not in {"up", "down"}:
        return "unsupported_row", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "not_native", None
    product = _owner(row)
    if product not in PRODUCT_CATALOG:
        return "unresolved_product", None
    sole = {PRODUCT_SYNONYMS.get(p, p) for p in products or ()} == {product}
    quote, statement = _text(row["quote"]), _text(row["statement"])
    if not 6 <= len(quote) <= 500:
        return "unsupported_quote_length", None
    quote_prices = _claims(quote, product, sole)
    stated_prices = _claims(statement, product, sole)
    if len(quote_prices) != 1 or len(stated_prices) != 1:
        return "no_unique_agreeing_price_conclusion", None
    price, = quote_prices
    stated, = stated_prices
    if any(price[k] != stated[k] for k in ("direction", "market", "period", "modality", "center")):
        return "statement_price_conflicts", None
    if price["direction"] != row["price_direction"] or row.get("price_implication") not in {
        "unknown", _IMPLICATION[price["direction"]],
    }:
        return "archived_direction_conflicts", None
    if not any(_PHYSICAL.search(clause) for clause in price["physical_context"]):
        return "physical_context_not_in_focal_sentence", None
    return "hybrid_scope", {"price": price, "stated": [stated], "sole_report": sole}


def candidate(row, page, products, physical, pages, digest):
    return analyze(row, page, products, physical, pages, digest, surface=focal_surface,
                   claims=_claims, rule_version=VERSION)
