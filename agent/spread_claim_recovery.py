"""Recover only source-explicit legs, or remove trade fields from an explicit comparison."""

import re

from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import _page_ocr_lines, bind_quote_to_page, normalize_binding_text

VERSION = "spread-claim-recovery-v1"
_DIAGNOSTICS = {"spread_leg_not_in_bound_evidence", "trading_strategy_missing_action"}
_CODE = r"[A-Z]{1,3}\d{2,4}(?![\dA-Z])"
_EXPLICIT = re.compile(rf"(?P<buy>做多|买入|多)(?P<long>{_CODE})[、，,]?(?P<sell>做空|卖出|空)(?P<short>{_CODE})", re.I)
_PAIR = re.compile(r"(?P<symbol>[A-Z]{1,3})(?P<first>\d{2,4})[-−–—](?P<second>[A-Z]{0,3}\d{2,4})(?P<side>正套|反套)", re.I)
_MONTHS = re.compile(r"轻仓持有(?P<m1>0?[1-9]|1[0-2])[-−–—](?P<m2>0?[1-9]|1[0-2])反套[，,]并做好止盈设置")
_NEAR = re.compile(r"套利[:：](?P<condition>近端弱现实[、，,]远端强预期(?:特征|格局)下)[，,]买远抛近继续持有")
_OBSERVATION = re.compile(r"(?:(?:套利方面)[，,])?(?P<symbol>[A-Z]{1,3})(?P<first>0[1-9]|1[0-2])&(?P<second>0[1-9]|1[0-2])价差偏强运行")
_ACTION = re.compile(r"买(?:入|近|远)|卖(?:出|空)|做(?:多|空)|逢[高低]|布局|建仓|加仓|开仓|平仓|止盈|止损|持有|正套|反套|做缩|做扩")
_NEGATED = re.compile(r"不宜|不建议|无需|并非|禁止|不能|不再|取消|如果|若|一旦|除非|假设")
_PRODUCT_SPLIT = re.compile(r"[/／]")

def _text(value):
    return normalize_binding_text(value or "").rstrip("。").translate(str.maketrans("％（）", "%()"))


def _page_units(page):
    return [block for block in page.get("blocks", []) if block.get("bbox") and block.get("text")]


def _source(row, evidence, page):
    quote = _text(row.get("quote"))
    if (
        not quote
        or not evidence
        or not evidence.get("bboxes")
        or evidence.get("page_number") != page.get("page_number")
        or evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks", "native_multi_blocks", "ocr_adjacent_lines"}
        or row.get("assertion_role") != "forecast_or_view"
        or row.get("attribution_kind") != "author"
        or row.get("horizon_start") or row.get("horizon_end")
    ):
        return None
    proof = _text(evidence.get("matched_text"))
    units = _page_units(page)
    if evidence["source_kind"] == "ocr_adjacent_lines":
        units = [{**line, "id": line["ocr_id"]} for line in _page_ocr_lines(page) if not line.get("is_axis_tick")]
    joined = _text("".join(unit["text"] for unit in units))
    if not proof or proof.count(quote) != 1 or joined.count(quote) != 1:
        return None
    scope = set(evidence.get("block_ids", ()))
    indices = [i for i, unit in enumerate(units) if unit.get("id") in scope]
    if not indices:
        return None
    before = re.split(r"[。！？；;]", proof.split(quote, 1)[0])[-1]
    if re.search(r"若|如果|不建议|不宜|取消", before[-35:]):
        return None
    author = _text(row.get("attribution_name"))
    if author and author not in joined:
        return None
    return quote, proof, units, min(indices)


def _product_symbols(row):
    targets = set(_PRODUCT_SPLIT.split(_text(row.get("target_product"))))
    canonical = {PRODUCT_SYNONYMS.get(target, target) for target in targets}
    symbols = {PRODUCT_CATALOG.get(product, {}).get("symbol") for product in canonical}
    return canonical, symbols - {None}


def _strict_scope(product, units, index):
    """Require the page's instrument heading or a named local futures analysis."""
    blocks = [_text(unit["text"]) for unit in units]
    heading = re.compile(re.escape(product) + r"(?:早评|日报|周报|期货策略|期权)[:：]?")
    if any(heading.match(block) for block in blocks[:6]):
        return True
    if any(re.search(re.escape(product) + r"期货(?:盘面|主力|合约)", block)
           for block in blocks[max(0, index - 7):index]):
        return True
    return False


def _binding_quote(new_quote, page, units):
    compact = _text(new_quote)
    if _text("".join(unit["text"] for unit in units)).count(compact) != 1:
        return None
    proof = bind_quote_to_page(new_quote, page)
    if not proof or not proof.get("bboxes") or not proof.get("source_kind", "").startswith("native_"):
        return None
    return new_quote


def _leg_pair(match):
    left = match["symbol"].upper() + match["first"]
    second = re.fullmatch(r"([A-Z]{0,3})(\d{2,4})", match["second"], re.I)
    right = (second[1] or match["symbol"]).upper() + second[2]
    if (
        len(match["first"]) != len(second[2])
        or not (1 <= int(match["first"][-2:]) <= 12 and 1 <= int(second[2][-2:]) <= 12)
        or left == right
    ):
        return None
    return (left, right) if match["side"] == "正套" else (right, left)


def _coded_strategy(row, quote, proof, symbols):
    statement = _text(row.get("statement"))
    explicit = _EXPLICIT.match(quote)
    if explicit:
        chosen = explicit["long"].upper(), explicit["short"].upper()
        expected = _EXPLICIT.match(statement)
        products, _ = _product_symbols(row)
        prefixes = {re.match(r"[A-Z]+", code)[0] for code in chosen}
        # Use LI as the report's literal identifier only when each underlying
        # product is explicitly named in its rationale, without supplying a listing date.
        lithium_scope = products == {"氢氧化锂", "碳酸锂"} and prefixes == {"LI", "LC"} and all(
            product in quote for product in products
        )
        if not expected or (expected["long"].upper(), expected["short"].upper()) != chosen or not (prefixes <= symbols or lithium_scope):
            return None
        if not all(1 <= int(code[-2:]) <= 12 for code in chosen) or chosen[0] == chosen[1]:
            return None
        # The remainder of the quote may explain the strategy. No other action
        # or condition may be silently assigned to either leg.
        if _ACTION.search(quote[explicit.end():]) or _NEGATED.search(quote):
            return None
        return chosen, quote

    matches = list(_PAIR.finditer(proof))
    if len(matches) != 1:
        return None
    match = matches[0]
    strategy = match[0]
    pair = _leg_pair(match)
    products, _ = _product_symbols(row)
    prefixes = {re.match(r"[A-Z]+", code)[0] for code in pair} if pair else set()
    if not pair or _NEGATED.search(statement) or not prefixes & symbols:
        return None
    if strategy.casefold() not in statement.casefold():
        if re.search(_CODE, statement, re.I) or match["side"] not in statement:
            return None
        joined = statement + _text(row.get("subject"))
        if len(prefixes) == 1:
            if len(products) != 1 or not all(product in joined for product in products):
                return None
            if match["first"][-2:] + "-" + match["second"][-2:] not in statement and "近月" not in statement:
                return None
        else:
            named_products = {product for product, description in PRODUCT_CATALOG.items()
                              if description.get("symbol") in prefixes and product in joined}
            if {PRODUCT_CATALOG[product]["symbol"] for product in named_products} != prefixes:
                return None
    prefix = proof[:match.start()]
    if strategy in quote:
        # Refuse combined strategies with a distinct option or outright leg in the same quotation.
        if _ACTION.search(quote.replace(strategy, "", 1).removeprefix("可布局")):
            return None
        return pair, quote if quote.startswith(("可布局", "建议", "套利")) else None
    # Summary strategy cells sometimes put the trade on the line immediately
    # before the quoted rationale. Bind both lines together as one native span.
    suffix = proof[match.end():]
    if not prefix.endswith("套利") or not suffix.startswith(quote):
        return None
    if _ACTION.search(quote) or _NEGATED.search(quote):
        return None
    return pair, "套利" + strategy + quote


def _strategy_legs(row, quote, proof, units, index):
    if row.get("stance_type") != "trading_strategy" or row.get("strategy_action") != "spread":
        return None
    if row.get("condition_text") and _text(row["condition_text"]) not in quote:
        return None
    horizon = _text(row.get("horizon_text"))
    if re.fullmatch(r"(?:0?[1-9]|1[0-2])月", horizon):
        masthead = [_text(line) for unit in units[:4] for line in unit["text"].splitlines()]
        if not (horizon in masthead and any("月报" in block for block in masthead)):
            return None
    products, symbols = _product_symbols(row)
    coded = _coded_strategy(row, quote, proof, symbols)
    if coded and coded[1]:
        return coded[0], coded[1], row.get("condition_text")

    if len(products) != 1 or _NEGATED.search(quote):
        return None
    product = next(iter(products))
    if not _strict_scope(product, units, index):
        return None
    statement = _text(row.get("statement"))
    months = _MONTHS.fullmatch(quote)
    if months:
        first, second = months["m1"], months["m2"]
        if int(first) >= int(second) or not re.search(
            rf"轻仓持有{first}-{second}反套[，,]并(?:做好)?设置?止盈", statement
        ):
            return None
        return (second, first), quote, row.get("condition_text")
    near = _NEAR.fullmatch(quote)
    if near and "买远抛近" in statement and "继续持有" in statement and "近端弱现实" in statement and "远端强预期" in statement:
        return ("远月" + product, "近月" + product), quote, near["condition"]
    return None


def _observation(row, quote):
    if row.get("stance_type") != "fundamental_driver" or row.get("strategy_action") != "none":
        return False
    if any(row.get(key) for key in ("entry_zone", "stop_loss", "target_zone", "condition_text")):
        return False
    match = _OBSERVATION.fullmatch(quote)
    statement = _text(row.get("statement"))
    if not match or _ACTION.search(statement):
        return False
    _, symbols = _product_symbols(row)
    return match["symbol"] in symbols and statement in {
        match["symbol"] + match["first"] + "&" + match["second"] + "跨期价差偏强运行",
        match["symbol"] + match["first"] + "&" + match["second"] + "价差偏强运行",
    }


def _option_short(row, quote, units, index):
    if (
        row.get("stance_type") != "trading_strategy"
        or row.get("strategy_action") not in {"none", "short"}
        or row.get("topic_slot") != "other"
        or row.get("price_implication") != "unknown"
        or row.get("price_direction") not in {None, "unknown"}
        or any(row.get(field) for field in ("contract", "entry_zone", "stop_loss", "long_leg", "short_leg", "condition_text"))
    ):
        return False
    match = re.fullmatch(r"场内期权可以关注(?P<month>0[1-9]|1[0-2])合约(?P<strike>\d+(?:\.\d+)?元/吨以上)卖出虚值看涨", quote)
    products, _ = _product_symbols(row)
    if not match or len(products) != 1 or not _strict_scope(next(iter(products)), units, index):
        return False
    if "期权" not in _text(row.get("subject")) or "虚值看涨" not in _text(row.get("statement")):
        return False
    return match["strike"] == _text(row.get("target_zone")) and quote.removeprefix("场内期权可以") == _text(row.get("statement"))


def _long_option_pair(row, quote, units):
    if (
        row.get("stance_type") != "trading_strategy"
        or row.get("strategy_action") != "spread"
        or row.get("short_leg")
        or row.get("condition_text")
        or row.get("price_implication") != "unknown"
        or _NEGATED.search(quote)
        or "买入宽跨式策略" not in quote
        or "买入宽跨式策略" not in _text(row.get("statement"))
        or "做多波动率" not in _text(row.get("statement"))
    ):
        return None
    match = re.search(
        r"如[:：](?P<legs>B_(?P<contract>[A-Z]{1,3}\d{4})C(?P<call>\d+)[，,]B_(?P=contract)P(?P<put>\d+))$", quote
    )
    products, symbols = _product_symbols(row)
    if (
        not match or len(products) != 1 or len(symbols) != 1
        or not match["contract"].startswith(next(iter(symbols)))
        or int(match["call"]) <= int(match["put"])
        or not 1 <= int(match["contract"][-2:]) <= 12
        or _text(row.get("contract")).casefold() != match["contract"].casefold()
    ):
        return None
    product = next(iter(products))
    if not any(product + "(" + next(iter(symbols)) + ")" in _text(unit["text"]) for unit in units[:15]):
        return None
    return match["legs"]


def recovery(row, evidence, page, diagnostics):
    """Return only independently evidenced corrections to trade fields."""
    if not set(diagnostics) or not set(diagnostics) <= _DIAGNOSTICS:
        return {}
    source = _source(row, evidence, page)
    if not source:
        return {}
    quote, proof, units, index = source
    if evidence["source_kind"] == "ocr_adjacent_lines":
        legs = _long_option_pair(row, quote, units)
        return {"long_leg": legs} if legs and legs != row.get("long_leg") else {}
    if _observation(row, quote):
        return {"long_leg": None, "short_leg": None}
    if _option_short(row, quote, units, index):
        qualifier = quote.split("关注", 1)[1].split("卖出", 1)[0]
        return {
            "strategy_action": "short", "condition_text": qualifier,
            "target_zone": None, "price_level": "unknown",
        }
    decision = _strategy_legs(row, quote, proof, units, index)
    if not decision:
        return {}
    (long, short), new_quote, condition = decision
    raw_quote = row["quote"]
    if new_quote != quote:
        # Find the selected extended source span by normalized character positions.
        original = evidence["matched_text"]
        positions = [(offset, _text(char)) for offset, char in enumerate(original) if _text(char)]
        compact = "".join(text for _, text in positions)
        if compact.count(new_quote) != 1:
            return {}
        start = compact.index(new_quote)
        raw_quote = original[positions[start][0]:positions[start + len(new_quote) - 1][0] + 1]
        if not _binding_quote(raw_quote, page, units):
            return {}
    proposal = {"quote": raw_quote, "long_leg": long, "short_leg": short, "condition_text": condition}
    return {key: value for key, value in proposal.items() if row.get(key) != value}


def supported_strategy(row, evidence, page):
    """Recognize a complete canonical pair when the old literal-leg guard cannot."""
    source = _source(row, evidence, page)
    if not source:
        return False
    quote, proof, units, index = source
    if evidence["source_kind"] == "ocr_adjacent_lines":
        return bool(row.get("long_leg") and _long_option_pair(row, quote, units) == row["long_leg"])
    # Newly addressed legacy rows may already contain the exact pair and only
    # need the strengthened binding check.
    decision = _strategy_legs(row, quote, proof, units, index)
    return bool(
        decision
        and decision[0] == (row.get("long_leg"), row.get("short_leg"))
        and decision[1] == quote
        and _text(decision[2]) == _text(row.get("condition_text"))
    )
