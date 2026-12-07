"""Version 1 of item-level product scope and explicit wording for analytical use."""

import re

# These subjects remain searchable but do not have their own contract vote.
BASKETS = {
    "macro_or_sector",
    "其他",
    "unknown",
    "宏观或板块",
    "期货市场",
    "macro",
    "宏观",
    "市场",
    "商品",
    "板块",
    "综合",
    "有色",
    "有色金属",
    "有色板块",
    "基本金属",
}
_COPPER_MATERIAL = re.compile(
    r"铜精矿|铜矿石|铜矿|精铜杆|精炼铜|电解铜|精铜|废铜|粗铜|阴极铜|锗"
)
_COPPER_FUTURES = re.compile(
    r"沪铜|铜期货|铜期价|(?<![粗精废解炼极伦美货水])铜价|(?<![a-zA-Z])CU[0-9]{3,4}", re.I
)
_CU_CODE = re.compile(r"CU(?:[0-9]{3,4})?", re.I)
_FOREIGN_MARKETS = {
    "伦铜": re.compile(r"伦铜|LME", re.I),
    "美铜": re.compile(r"(?<!在)美铜|COMEX", re.I),
}
_DOMESTIC_COPPER = re.compile(r"沪铜|国内铜价|沪伦|CU[0-9]{3,4}", re.I)
_SPOT = re.compile(r"现货|平水铜")
_COPPER_SECTORS = {"有色", "有色金属", "有色板块", "基本金属"}
_CONTEXT = (
    BASKETS
    | set(_FOREIGN_MARKETS)
    | {"铜现货", "铜矿", "铜精矿", "精铜", "精铜杆", "废铜", "粗铜", "锗", "铜产业链"}
)
_MATERIAL_ALIASES = {
    "LME铜": "伦铜",
    "COMEX铜": "美铜",
    "现货铜": "铜现货",
    "铜矿石": "铜矿",
    "精炼铜": "精铜",
    "电解铜": "精铜",
    "阴极铜": "精铜",
}


def product_scope(view):
    """Return the searchable item name and whether it is outside the contract series."""
    target = (view.get("target_product") or "").strip()
    name = _MATERIAL_ALIASES.get(target, target)
    if name in _CONTEXT:
        return name, True
    if (
        target in {"铜", "沪铜", "铜价", "铜期货"}
        or _CU_CODE.fullmatch(target)
        or not target
    ):
        subject = view.get("subject") or ""
        statement = view.get("statement") or ""
        quote = view.get("quote") or ""
        copper_call = _COPPER_FUTURES.search(
            subject + " " + statement
        ) and _COPPER_FUTURES.search(quote)
        copper_context = bool(target) or "铜" in subject or set(view.get("products") or []) in ({"铜"}, {"沪铜"})
        if copper_context:
            if subject in _COPPER_SECTORS and re.search(r"有色|基本金属|板块", quote) and not copper_call:
                return subject, True
            foreign = [name for name, market in _FOREIGN_MARKETS.items()
                       if market.search(subject) and market.search(quote)]
            if len(foreign) == 1 and not _DOMESTIC_COPPER.search(quote):
                return foreign[0], True
        nodes = {_MATERIAL_ALIASES.get(x, x) for x in _COPPER_MATERIAL.findall(subject)}
        if not nodes and not _COPPER_FUTURES.search(subject):
            nodes = {
                _MATERIAL_ALIASES.get(x, x) for x in _COPPER_MATERIAL.findall(statement)
            }
        if not nodes and re.search(r"矿端|精矿|加工费|矿山", subject):
            nodes = {
                _MATERIAL_ALIASES.get(x, x) for x in _COPPER_MATERIAL.findall(quote)
            }
        if nodes and not copper_call:
            return (next(iter(nodes)) if len(nodes) == 1 else "铜产业链"), True
        if copper_context and not copper_call:
            if "矿端" in subject and re.search(r"矿端|铜矿|矿区", quote):
                return "铜矿", True
            if _SPOT.search(subject) and (_SPOT.search(quote) or subject == "现货价格"):
                return "铜现货", True
        if target or copper_call:
            return "铜", False
        if set(view.get("products") or []) in ({"铜"}, {"沪铜"}):
            return "其他", True
    return target, False


# Match a complete advice clause. Optional words must never swallow negation or conditions.
_ACTIONS = {
    "观望": "wait_and_see",
    "暂时观望": "wait_and_see",
    "暂且观望": "wait_and_see",
    "做多": "long",
    "逢低做多": "long",
    "做空": "short",
    "逢高做空": "short",
    "减仓": "reduce",
    "持有多单": "hold",
    "持有空单": "hold",
}
_ADVICE = re.compile(r"(?:操作上)?建议(" + "|".join(_ACTIONS) + r")(?:为主)?")
_CLAUSE = re.compile(r"[。；;，,！？!?：:]")
_CONFLICT = re.compile(
    r"若|如果|除非|一旦|否则|不宜|不建议|而非|期权|套保|套利|买方|卖方|企业|下游|此前|上周建议|曾建议"
)
_PRICE_CALL = re.compile(
    r"(?:我们认为|预计)?(?:短期|近期|中期|长期|日内)?(?:国内)?(?P<subject>[\u4e00-\u9fffA-Za-z0-9]{1,12}?)"
    r"(?:短期|近期|中期|长期|日内)?"
    r"(?P<qualifier>大概率|可能|或)(?:将|会|仍|以|继续|维持|延续|保持|呈现|出现)*"
    r"(?:区间|平台|宽幅|窄幅|低位|高位)?(?:震荡|偏强|偏弱|上涨|下跌|反弹|回落)(?:格局|运行|走势|为主)?"
)


def explicit_wording(view):
    """Only supplement author advice or the qualifier of a single bound price call."""
    if (
        view.get("review_status") not in {"verified", "code_validated"}
        or view.get("attribution_kind") != "author"
        or view.get("condition_text")
        or view.get("stance_type") not in {"trading_strategy", "price_outlook"}
    ):
        return None, None
    evidence = view.get("evidence") or {}
    q = re.sub(r"\s+", "", view.get("quote") or "")
    s = re.sub(r"\s+", "", view.get("statement") or "")
    if (
        not q
        or str(evidence.get("page_number")) != str(view.get("page_number"))
        or q not in re.sub(r"\s+", "", evidence.get("matched_text") or "")
        or _CONFLICT.search(q + s)
    ):
        return None, None
    action = None
    if view.get("strategy_action") == "none" and "建议" in q and "建议" in s:
        clauses = [c for c in _CLAUSE.split(q) if c]
        conclusion = _ADVICE.fullmatch(clauses[-1]) if clauses else None
        if (
            conclusion
            and s.rstrip("。；").endswith(conclusion.group())
            and q.count("建议") == 1
            and not re.search(r"观望|做[多空]|[多空]单|[减加]仓", "".join(clauses[:-1]))
        ):
            action = _ACTIONS[conclusion[1]]
    conviction = None
    if (
        view.get("conviction") == "moderate"
        and view.get("stance_type") == "price_outlook"
    ):
        clauses = [c for c in _CLAUSE.split(q) if c]
        call = clauses[-1] if clauses else ""
        if re.search(
            r"大概率|可能|或|预计|看[涨跌多空]|但|然而", "".join(clauses[:-1])
        ):
            return None, action
        m = _PRICE_CALL.fullmatch(call)
        target = view.get("target_product") or ""
        subject_names = {
            target,
            target + "市场",
            target + "盘面",
            target + "价格",
            target + "价",
        }
        subject_names.update(
            {
                "棉花": ("棉价", "郑棉价格"),
                "黄金": ("金价",),
                "白银": ("银价",),
                "钢材": ("钢价",),
            }.get(target, ())
        )
        if (
            m
            and target
            and m["subject"] in subject_names
            and call.removeprefix("预计").removeprefix("我们认为") in s
        ):
            conviction = "strong" if m["qualifier"] == "大概率" else "hedged"
    return conviction, action


def usage_patch(view):
    name, context_only = product_scope(view)
    conviction, action = explicit_wording(view)
    product = (
        name if name != (view.get("target_product") or "") or context_only else None
    )
    if product or conviction or action:
        return product, context_only, conviction, action
    return None
