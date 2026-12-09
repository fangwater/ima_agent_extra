"""Reconstruct a single source-stated physical driver and price conclusion."""

import re

from .historical_driver_price_claims import (
    _END, _PERIODS, _PRICE_FIELDS, _RISK, _SURFACES, _exact_target, _inherited_context_is_clear,
    _native_owned_heading, _physical, _price,
)
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products

VERSION = "historical-view-reconstruct-v1"
_DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_UNSUPPORTED = (
    "condition_text", "contract", "horizon_start", "horizon_end",
    "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
)
_NO_CUT = re.compile(
    r"[…]|\d|[；;]|转而|转为|反转|相比|强于|弱于|同时|分别|先.{0,12}后|或将?[涨跌]"
)
_CONTEXT_BREAK = re.compile(r"^[。！？!?]*(?:但|不过|然而|相反|前提|除非|仅限|若|如果|不排除)")
_CAUSAL = re.compile(r"[,，]|(?=推动|压制|支撑|为[^，,。]{1,12}价|对[^，,。]{1,12}价)")
_UNITS = {"native_block", "native_adjacent_blocks", "native_multi_blocks", "ocr_line", "ocr_adjacent_lines"}
_LOWER = r"低库存|库存偏低|库存位于低位|库存处于低位|库存低位"
_UPPER = r"高库存|库存偏高|库存位于高位|库存处于高位|库存高企"


def _extra_driver(text, topic, owner):
    prefix = re.fullmatch(
        rf"(?:因|由于|叠加)?(?P<area>国内外|国内|海外|全球|港口|厂内|LME|SHFE)?(?P<owner>{owner})?"
        rf"(?P<condition>供应扰动(?:加剧|增强)|{_LOWER}|{_UPPER})",
        text,
    )
    if not prefix:
        return None
    term = prefix["condition"]
    if topic == "supply" and term.startswith("供应扰动"):
        result = ("supply", "supply", "disruption_growing", "unknown")
    elif topic == "inventory" and re.fullmatch(_LOWER, term):
        result = ("inventory", "inventory", "low_level", "tight_or_draw")
    elif topic == "inventory" and re.fullmatch(_UPPER, term):
        result = ("inventory", "inventory", "high_level", "loose_or_build")
    else:
        return None
    return (*result, prefix["area"], None), bool(prefix["owner"])


def _qualitative_price(text, owner, period):
    lane = r"(?P<market>现货价格|期货价格|现货价|期货价|期价|价格|价|盘面)"
    strength = r"(?P<strength>一定|明显|较强|较好|底部|下方)?"
    if not period:
        combined = re.fullmatch(
            rf"(?P<effect>支撑|压制)(?P<owner>{owner})?{lane}"
            rf"(?P<flow>继续|延续|仍然|仍)?(?P<trend>偏强|偏弱)(?:运行)?",
            text,
        )
        if combined:
            trend = combined["trend"]
            direction = "up" if trend == "偏强" else "down"
            if combined["effect"] != ("支撑" if direction == "up" else "压制"):
                return None
            market = _market(combined["market"])
            return (
                market, "strong" if direction == "up" else "weak", direction, "asserted",
                bool(combined["flow"]), "",
            ), bool(combined["owner"])
        bare = re.fullmatch(rf"(?P<effect>支撑|压制)(?P<owner>{owner})?{lane}", text)
        if bare:
            effect = bare["effect"]
            return (
                _market(bare["market"]), "supported" if effect == "支撑" else "under_pressure",
                "up" if effect == "支撑" else "down", "asserted", False, "",
            ), bool(bare["owner"])
        causal = re.fullmatch(
            rf"(?:为|对)?(?P<owner>{owner})?{lane}(?:提供|形成|带来|构成){strength}(?P<effect>支撑|压制)",
            text,
        )
        if causal:
            effect = causal["effect"]
            return (
                _market(causal["market"]), "supported" if effect == "支撑" else "under_pressure",
                "up" if effect == "支撑" else "down", "asserted", False, causal["strength"] or "",
            ), bool(causal["owner"])
    return _price(text.replace("延续偏强", "继续偏强").replace("延续偏弱", "继续偏弱"), owner, period)


def _market(surface):
    if surface.startswith("现货"):
        return "spot"
    if surface.startswith("期") or surface == "盘面":
        return "futures"
    return "unspecified"


def _claim(text, topic, owner, period):
    if not text or _RISK.search(text) or _NO_CUT.search(text):
        return None
    text = re.sub(r"^(?:整体来看|总体来看|综合来看)[:：，,]", "", text, count=1)
    anchor = re.match(rf"(?:{owner})[:：]", text)
    body = text[anchor.end():] if anchor else text
    splits = []
    commas = [i for i, ch in enumerate(body) if ch in "，,"]
    if len(commas) == 1:
        i = commas[0]
        splits.append((body[:i], body[i + 1:]))
    elif not commas:
        splits.extend((body[:m.start()], body[m.end():]) for m in _CAUSAL.finditer(body) if m.start())
    results = set()
    for lhs, rhs in splits:
        physical = _physical(lhs, topic, owner) or _extra_driver(lhs, topic, owner)
        priced = _qualitative_price(rhs, owner, period)
        if physical and priced:
            results.add((physical[0], priced[0], bool(anchor or physical[1] or priced[1])))
    return next(iter(results)) if len(results) == 1 else None


def _same_claim(source, old_text, topic, owner, period):
    # Old statements may omit continuative wording or explicitly supply the
    # causal connector. Keep the source wording and only accept the same
    # economic actor, metric, market, strength and conclusion.
    candidate = _claim(old_text, topic, owner, period)
    if not candidate:
        return False
    physical, priced, _ = source
    other_physical, other_price, _ = candidate
    if priced[:4] != other_price[:4] or priced[5] != other_price[5]:
        return False
    if other_price[4] and not priced[4]:
        return False
    return physical[:5] == other_physical[:5] and (
        physical[5] == other_physical[5] or physical[5] == "continuing" and other_physical[5] is None
    )


def _source_scope(row, page, evidence, quote, owner):
    heading = _native_owned_heading(row, page, evidence, quote, owner)
    proof, local = heading if heading else (_proof(row, page, evidence), {})
    if not proof or proof["source_kind"] not in _UNITS:
        return None
    source = _text(proof.get("matched_text"))
    if source.count(quote) != 1:
        return None
    before, _, after = source.partition(quote)
    if before and before[-1] not in _END or after and after[0] not in _END:
        return None
    if _CONTEXT_BREAK.match(after) or quote.startswith("叠加") and not _inherited_context_is_clear(page, proof, before):
        return None
    if not heading and (name := _text(row.get("attribution_name"))):
        text = _text(page.get("text")) or _text("".join(
            b.get("text") or "" for b in page.get("blocks", [])
        ))
        if name not in text or re.search(r"(?:引自|援引|来源[:：])" + re.escape(name) + r"(?:称|预计|认为)", text):
            return None
    return proof, local


def decision(row, evidence, page, pages):
    """Return a code proposal after independently decoding the complete source."""
    topic = row.get("topic_slot")
    if (
        row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [_DIAGNOSTIC]
        or topic not in _SURFACES or row.get("attribution_kind") != "author"
        or row.get("assertion_role") != "forecast_or_view" or row.get("stance_type") != "fundamental_driver"
        or row.get("strategy_action") not in {None, "none"} or any(row.get(k) for k in _UNSUPPORTED)
        or row.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page["page_number"]) != page)
    ):
        return None
    period = _text(row.get("horizon_text"))
    if row.get("horizon_bucket") != _PERIODS.get(period):
        return None
    target = row.get("target_product") or ""
    owner = _exact_target(target)
    subject_scope = set(detect_page_products({"text": row.get("subject") or ""}))
    if not owner or subject_scope - {PRODUCT_SYNONYMS.get(target, target)}:
        return None
    quote = _text(row.get("quote")).rstrip("。")
    old_text = _text(row.get("statement")).rstrip("。")
    source_claim = _claim(quote, topic, owner, period)
    if not source_claim or not source_claim[2] or not _same_claim(source_claim, old_text, topic, owner, period):
        return None
    physical, priced, _ = source_claim
    if priced[3] == "asserted" and not period and (row.get("kind") == "forecast" or priced[1] in {"rise", "fall"}):
        return None
    implication = _PRICE_FIELDS[priced[2]]
    if row.get("price_direction") != priced[2] or row.get("price_implication") not in {implication, "unknown"}:
        return None
    if row.get("price_level") not in {None, "unknown"} and physical[2] not in {"low_level", "high_level"}:
        return None
    scope = _source_scope(row, page, evidence, quote, owner)
    if not scope:
        return None
    proof, author_proof = scope
    direction = physical[3] if physical[3] in {"up", "down"} else "unknown"
    fields = {
        "statement": (row.get("quote") or "").strip().replace("\n", "").rstrip("。") + "。",
        "direction": direction, "metric_direction": physical[3], "price_direction": None,
        "price_level": "unknown", "price_implication": implication, "conviction": "unknown",
        "driver_tags": [tag for tag in (row.get("driver_tags") or ()) if _text(tag) and _text(tag) in quote],
    }
    return {
        "fields": {key: value for key, value in fields.items() if row.get(key) != value},
        "rule": "single_subject_source_sentence_reconstructed", "rule_version": VERSION, "evidence": proof,
        "source_proof": {"physical": list(physical), "priced": list(priced), "period": period, **author_proof},
    }
