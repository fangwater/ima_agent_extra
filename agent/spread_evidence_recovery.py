"""Field-level corrections for native spread statements with explicit scope."""

import re

from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import normalize_binding_text
from .spread_claim_recovery import _product_symbols, _source, _text

VERSION = "spread-evidence-recovery-v1"
DIAGNOSTIC = "spread_leg_not_in_bound_evidence"

_MONTH = r"(?:0?[1-9]|1[0-2])"
_ORDER = r"(?:做多|做空|买入|卖出|多|空|买|卖)"
_MONTH_PAIR = re.compile(
    rf"(?:(?:\d+[.、．])?(?:跨期|套利)[:：])?(?:建议|可考虑|可择机|择机|可)?"
    rf"(?P<side1>{_ORDER})(?P<month1>{_MONTH})(?:月)?(?:合约)?[、，,]?"
    rf"(?P<side2>{_ORDER})(?P<month2>{_MONTH})(?:月)?(?:合约)?(?:反套|正套|(?:的)?(?:跨期)?套利)?"
)
_RELATIVE_PAIR = re.compile(
    rf"(?:月间套利以|跨期套利以|关注)?(?P<side1>{_ORDER})(?P<first>近|远)(?:月)?"
    rf"[、，,]?(?P<side2>{_ORDER}|抛)(?P<second>近|远)(?:月)?(?:为主|套利机会)?"
)
_WEIGHTED_PAIR = re.compile(
    r"(?:跨品种[:：])?(?:建议)?(?P<condition>逢低|逢高)?(?:做)?(?P<side>多|空)"
    r"(?P<left>(?P<left_symbol>[A-Z]{1,3})\d{2,4})[-−–—－]"
    r"(?P<weight>[1-9]\d*(?:\.\d+)?)[×*](?P<right>(?P<right_symbol>[A-Z]{1,3})\d{2,4})"
    r"(?:跨品种)?价差", re.I
)
_OUTLOOK = re.compile(
    r"(?P<series>[^：:，,。；;！？]{1,18}?)价差"
    r"(?:短期|后续|中长期|中期)?(?:亦|仍|或|有望|预计|可能|延续|将|继续|小幅)*"
    r"(?:短期|中期)?(?P<direction>走阔|走扩|扩大|缩小|收窄|偏强运行|偏弱运行|走强|走弱|回落)"
)
_TRADE = re.compile(
    r"逢[低高]|策略|组合|套利|交易|机会|持有|正套|反套|止[盈损]|加仓|建仓|开仓|平仓|"
    r"买|卖|做[多空扩缩]|建议|如果|若|取消|不宜|不建议|观望"
)
_SECTION = re.compile(r"^[◆●■]?([^：:]{1,14})[:：]")
_TRADE_FIELDS = ("entry_zone", "stop_loss", "target_zone")
_KNOWN_SYMBOLS = {item["symbol"] for item in PRODUCT_CATALOG.values() if item.get("symbol")}
_POLYOLEFIN_SPREAD_NAMES = {"LP", "L-P", "L-PP", "L与PP", "聚乙烯与聚丙烯"}
_POLYOLEFIN_PRODUCTS = {"聚乙烯", "聚丙烯", "聚烯烃"}


def _is_long(side):
    return side in {"多", "做多", "买", "买入"}


def _clean(value):
    return _text(value).rstrip("！!；;。")


def has_spread_form(quote):
    text = _clean(quote)
    return any(pattern.fullmatch(text) for pattern in (_MONTH_PAIR, _RELATIVE_PAIR, _WEIGHTED_PAIR, _OUTLOOK))


def _roles(match, first, second):
    if not match or first == second or _is_long(match["side1"]) == _is_long(match["side2"]):
        return None
    return (first, second) if _is_long(match["side1"]) else (second, first)


def _month_roles(match):
    if not match:
        return None
    return _roles(match, int(match["month1"]), int(match["month2"]))


def _relative_roles(match):
    if not match:
        return None
    return _roles(match, match["first"], match["second"])


def _has_native_trade_line(quote, units, index):
    """Refuse excerpts from lines with exits, negation, or a different action."""
    for unit in units[index:index + 2]:
        for line in unit["text"].splitlines():
            line = _clean(line)
            if quote not in line:
                continue
            before, after = line.split(quote, 1)
            return not after and (
                not before or re.fullmatch(r"(?:\d+[.、．])?(?:跨期|套利|跨品种)[:：]", before)
                or re.fullmatch(r"[◆●■]?[^：:]{1,12}[:：](?:套利[:：])?", before)
                and _product_heading(before)
            )
    return False


def _product_heading(value):
    match = _SECTION.match(value)
    if not match:
        return None
    name = PRODUCT_SYNONYMS.get(match[1], match[1])
    return name if name in PRODUCT_CATALOG else None


def _product_scope(product, units, index, report_products):
    for unit in reversed(units[:index + 1]):
        section = _product_heading(_text(unit["text"]))
        if section:
            return section == product
    return {PRODUCT_SYNONYMS.get(name, name) for name in report_products} == {product}


def _calendar_pair(row, quote, proof, units, index, report_products):
    products, _ = _product_symbols(row)
    if len(products) != 1 or row.get("contract") or row.get("horizon_text"):
        return None
    product = next(iter(products))
    if product not in PRODUCT_CATALOG or not _product_scope(product, units, index, report_products):
        return None
    statement = _clean(row["statement"])
    # Only the row's named underlying may qualify the action's legs.
    statement = statement.replace(product, "").removeprefix("跨期")
    months = _MONTH_PAIR.fullmatch(quote)
    if months and _has_native_trade_line(quote, units, index):
        roles = _month_roles(months)
        if not roles or roles != _month_roles(_MONTH_PAIR.fullmatch(statement)):
            return None
        printed = (months["month1"], months["month2"])
        if int(printed[0]) != roles[0]:
            printed = printed[::-1]
        return tuple(month + ("月" if "月" in quote else "") for month in printed)
    relative = _relative_roles(_RELATIVE_PAIR.fullmatch(quote))
    if (
        relative
        and relative == _relative_roles(_RELATIVE_PAIR.fullmatch(statement))
        and _sentence_context_safe(quote, proof)
        and ("套利" in quote or _has_native_trade_line(quote, units, index))
    ):
        # Relative maturity stays relative, even when a dated contract appears elsewhere.
        return tuple(maturity + "月" + product for maturity in relative)
    return None


def _weighted_pair(row, quote, units, index):
    match = _WEIGHTED_PAIR.fullmatch(quote)
    statement = _WEIGHTED_PAIR.fullmatch(_clean(row["statement"]))
    if not match or not statement or not _has_native_trade_line(quote, units, index):
        return None
    fields = ("condition", "side", "left", "right", "weight")
    if any((match[key] or "").upper() != (statement[key] or "").upper() for key in fields):
        return None
    symbols = {match[key].upper() for key in ("left_symbol", "right_symbol")}
    products, targets = _product_symbols(row)
    if len(symbols) != 2 or not symbols <= _KNOWN_SYMBOLS or len(products) != len(targets) or not targets <= symbols:
        return None
    codes = match["left"].upper(), match["right"].upper()
    if any(not 1 <= int(code[-2:]) <= 12 for code in codes):
        return None
    if row.get("contract") and row["contract"].upper() not in codes:
        return None
    if row.get("horizon_text"):
        return None
    if not row.get("condition_text") or _text(row["condition_text"]) == match["condition"]:
        legs = codes[0], match["weight"] + "*" + codes[1]
        return legs if match["side"] == "多" else legs[::-1]
    return None


def _sentence_context_safe(quote, proof):
    start = proof.find(quote)
    if start < 0:
        return False
    before = re.split(r"[。；;！？]", proof[:start])[-1]
    after = re.split(r"[。；;！？]", proof[start + len(quote):], maxsplit=1)[0]
    return not (_TRADE.search(before + after) or re.search(r"(?:图表?|表)\d", before))


def _outlook_without_trade(row, quote, proof):
    if row.get("stance_type") not in {"fundamental_driver", "price_outlook"} or row.get("strategy_action") != "none":
        return False
    statement = _clean(row["statement"])
    if row.get("condition_text") or "关注" in quote + statement or _TRADE.search(quote + statement):
        return False
    match = _OUTLOOK.fullmatch(quote.removeprefix("预计"))
    stated = _OUTLOOK.fullmatch(statement.removeprefix("预计"))
    if not match or not stated or match["direction"] != stated["direction"]:
        return False
    series = match["series"]
    if not re.fullmatch(r"[A-Za-z0-9\u4e00-\u9fff/&−–—-]+", series):
        return False
    products, _ = _product_symbols(row)
    stated_series = stated["series"]
    if {series, stated_series} <= _POLYOLEFIN_SPREAD_NAMES:
        scope = products <= _POLYOLEFIN_PRODUCTS
    else:
        scope = series == stated_series and all(product and product in series for product in products)
    # A clipped sentence can hide the intended transaction on either side.
    return scope and _sentence_context_safe(quote, proof)


def _proposal(row, evidence, page, report_products):
    if not evidence or not evidence.get("source_kind", "").startswith("native_"):
        return None
    source = _source(row, evidence, page)
    if not source or any(row.get(field) for field in _TRADE_FIELDS) or row.get("topic_slot") != "basis_spread":
        return None
    quote, _, units, index = source
    proof = normalize_binding_text(evidence.get("matched_text") or "")
    if _outlook_without_trade(row, quote, proof):
        return None, None
    if row.get("stance_type") != "trading_strategy" or row.get("strategy_action") != "spread":
        return None
    return _weighted_pair(row, quote, units, index) or (
        _calendar_pair(row, quote, proof, units, index, report_products) if not row.get("condition_text") else None
    )


def recovery(row, evidence, page, diagnostics, *, report_products=()):
    """Return a patch to the two leg fields only, with the original quote unchanged."""
    if set(diagnostics) != {DIAGNOSTIC}:
        return {}
    legs = _proposal(row, evidence, page, report_products)
    if legs is None:
        return {}
    return {field: value for field, value in zip(("long_leg", "short_leg"), legs) if row.get(field) != value}


def supported_strategy(row, evidence, page, *, report_products=()):
    """Verify the full signed pair when the literal guard cannot parse the source."""
    if row.get("strategy_action") != "spread":
        return False
    legs = _proposal(row, evidence, page, report_products)
    return legs is not None and legs == (row.get("long_leg"), row.get("short_leg"))
