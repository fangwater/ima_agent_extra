"""Evidence-bound corrections for the analytical price-implication field."""

import re


def derived_price_implication(view):
    """Only resolve a single literal price call or an explicit balanced conclusion."""
    original = view.get("price_implication")
    if original not in ("unknown", "range") or view.get("condition_text"):
        return None
    if view.get("review_status") not in ("verified", "code_validated"):
        return None
    evidence = view.get("evidence") or {}
    quote = re.sub(r"\s+", "", view.get("quote") or "").strip("。；;")
    matched = re.sub(r"\s+", "", evidence.get("matched_text") or "")
    if not quote or quote not in matched:
        return None
    stance = view.get("stance_type")
    if stance not in ("price_outlook", "fundamental_driver", "trading_strategy"):
        return None
    product = re.escape(view.get("target_product") or "")
    body = (
        re.sub(rf"^(?:{product})(?:期价|价格|期货|价格走势)?[：:]?", "", quote)
        if product
        else quote
    )
    # A final range call can coexist with balanced drivers. Only reclassify an
    # explicit two-sided conclusion with no range/one-sided forecast attached.
    balanced = r"(?:多空(?:分歧|交织|博弈|拉锯)|涨跌两难)"
    watch_only = r"(?:[，,；;](?:当前|目前|短期|短线|暂时|操作上|建议|宜|投资者|以|维持)*(?:观望)(?:为主|为宜)?)?"
    balanced_call = re.fullmatch(
        r"(?:目前|当前|短期|短线|市场|基本面|供需|盘面)*"
        + balanced
        + r"(?:明显|大|较大|激烈|加剧|较强|为主)?"
        + watch_only,
        body,
    )
    if (
        balanced_call
        and view.get("price_direction") in (None, "", "unknown")
        and view.get("direction") not in ("up", "down")
    ):
        return "two_sided"
    # Some driver quotes explicitly conclude that opposing forces coexist.
    # Require the item's own summary to carry that same conclusion, and reject
    # directional, conditional, negated or range conclusions in either text.
    summary = re.sub(r"\s+", "", view.get("statement") or "")
    both = r"多空(?:分歧|交织|博弈)|涨跌两难"
    if (
        stance == "fundamental_driver"
        and original == "unknown"
        and product
        and re.search(product, quote)
        and re.search(product, summary)
        and re.search(both, quote)
        and re.search(both, summary)
        and view.get("price_direction") in (None, "", "unknown")
        and view.get("direction") in (None, "", "unknown", "range")
        and not re.search(
            r"未|没有|并无|不再|缓解|收敛|消退|减弱|缩小|告终|若|如果|有望|预计|震荡|偏[强弱多空]|看[涨跌多空]",
            quote + summary,
        )
        and re.search(
            r"(?:多空(?:交织|分歧|博弈)|涨跌两难)(?:显著|明显|加剧|放大|出现|较大|明显加剧)*$",
            quote,
        )
    ):
        return "two_sided"
    if (
        stance != "price_outlook"
        or view.get("topic_slot") != "price"
        or original != "unknown"
    ):
        return None
    call = re.fullmatch(
        r"(?:预计|短期|短线|日内|或|仍将|将|维持|盘面|期价|价格|高位|低位|区间|宽幅|窄幅)*"
        r"(震荡偏强|震荡偏弱|偏强震荡|偏弱震荡|震荡)(?:运行|为主)?",
        body,
    )
    if not call:
        return None
    label, pdir = {
        "震荡偏强": ("bullish", "up"),
        "偏强震荡": ("bullish", "up"),
        "震荡偏弱": ("bearish", "down"),
        "偏弱震荡": ("bearish", "down"),
        "震荡": ("range", "range"),
    }[call[1]]
    if view.get("price_direction") == pdir and view.get("direction") in (
        None,
        "",
        "unknown",
        pdir,
    ):
        return label
    return None
