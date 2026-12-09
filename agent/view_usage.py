"""Item-level product scope and explicit author wording for analytical use."""

import re
from .author_wording_v2 import explicit_author_wording_v2
from .author_advice_v3 import explicit_author_advice_v3
from .author_conviction_v4 import explicit_author_conviction_v4
from .author_conviction_monthly_v5 import explicit_author_monthly_conviction_v5

# Raw evidence and sparse, separately published decisions travel together on every
# database scoring path. The subquery is inlined by PostgreSQL.
SCORING_VIEWS = """(
    SELECT v.*, u.product AS usage_product, u.context_only AS usage_context_only,
           u.conviction AS usage_conviction, u.strategy_action AS usage_strategy_action
    FROM ima_reports.digest_v2_views v
    LEFT JOIN ima_reports.digest_v2_usage_v1 u USING (run_id,item_id)
)"""

COPPER_COMPONENT_VERSION = "copper-component-scope-v2"
COPPER_COMPONENTS = (
    "再生铜杆", "黄铜棒", "铜板带", "再生铜", "铜箔", "铜管", "铜材", "铜杆", "铜棒",
)
_COMPONENT = re.compile("|".join(COPPER_COMPONENTS))
_COMPONENT_TARGETS = {"铜", "沪铜", "铜价", "铜期货", *COPPER_COMPONENTS}
_OTHER_COPPER_SUBJECT = re.compile(
    r"精铜杆|铜矿|精矿|废铜|精铜|电解铜|粗铜|阳极铜|铜线缆|漆包线|电线电缆|"
    r"铜消费|用铜需求|铜需求|铜市|期价|盘面|合约|沪伦|伦铜|美铜|铜价|价差|升贴水|升水|贴水"
)
_COMPONENT_METRIC = re.compile(r"开工|库存|订单|产量|排产|供需|需求|供给|供应|消费|出货")


def bound_copper_component(view):
    """Identify a single explicitly named fabrication material and its own metric."""
    target = (view.get("target_product") or "").strip()
    if target not in _COMPONENT_TARGETS and not _CU_CODE.fullmatch(target):
        return None
    if (view.get("contract") or view.get("long_leg") or view.get("short_leg")
            or view.get("strategy_action") == "spread"
            or view.get("topic_slot") not in {"supply", "demand", "inventory"}):
        return None
    evidence = view.get("evidence") or {}
    number = view.get("page_number")
    texts = [re.sub(r"\s+", "", view.get(k) or "") for k in ("subject", "statement", "quote")]
    q = texts[-1]
    if (not number or evidence.get("page_number") != number or not evidence.get("block_ids")
            or len(evidence["block_ids"]) != len(evidence.get("bboxes") or [])
            or evidence.get("source_kind") not in {"native_block", "native_multi_blocks", "ocr_line", "ocr_column_lines"}
            or not q or q not in re.sub(r"\s+", "", evidence.get("matched_text") or "")):
        return None
    mentions = [set(_COMPONENT.findall(t)) for t in texts]
    if (not all(m == mentions[0] for m in mentions) or len(mentions[0]) != 1
            or any(_OTHER_COPPER_SUBJECT.search(t) or _COPPER_FUTURES.search(t) for t in texts)
            or not all(_COMPONENT_METRIC.search(t) for t in texts)):
        return None
    material, = mentions[0]
    if target in COPPER_COMPONENTS and target != material:
        return None
    return material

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


def product_scope(view, *, legacy=False):
    """Return the searchable item name and whether it is outside the contract series."""
    target = (view.get("target_product") or "").strip()
    name = _MATERIAL_ALIASES.get(target, target)
    if (view.get("evidence") or {}).get("option_order"):
        return name, True
    if not legacy:
        if name in COPPER_COMPONENTS:
            return name, True
        component = bound_copper_component(view)
        if component:
            return component, True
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
    if (view.get("evidence") or {}).get("option_order"):
        return None, None
    prior_conviction = view.get("usage_conviction") or view.get("old_conviction")
    prior_action = view.get("usage_strategy_action") or view.get("old_action")
    if view.get("review_status") not in {"verified", "code_validated"}:
        return prior_conviction, prior_action
    original_conviction, original_action = bound_author_wording(view)
    new_conviction, new_action = explicit_author_wording_v2(view)
    return (prior_conviction or original_conviction or new_conviction
            or explicit_author_conviction_v4(view) or explicit_author_monthly_conviction_v5(view),
            prior_action or original_action or new_action or explicit_author_advice_v3(view))


def bound_author_wording(view):
    """Read wording from bound author evidence, independently of item admission."""
    if (
        view.get("attribution_kind") != "author"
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


def usage_patch(view, *, legacy=False):
    name, context_only = product_scope(view, legacy=legacy)
    if legacy:
        conviction, action = (bound_author_wording(view) if view.get("review_status") in {"verified", "code_validated"}
                              else (None, None))
    else:
        conviction, action = explicit_wording(view)
    product = (
        name if name != (view.get("target_product") or "") or context_only else None
    )
    if product or conviction or action:
        return product, context_only, conviction, action
    return None
