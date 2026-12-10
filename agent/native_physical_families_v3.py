"""Read complete printed physical-market assertions, conditions and monitoring clauses."""

from functools import lru_cache
import re

from .bound_interval_claim import _literal_span
from .historical_driver_fields import retained_driver_fields
from .historical_explicit_price_conclusions import _table_contaminated
from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_direction_claims import _continues_previous_page
from .native_driver_eligibility import eligible_state
from .native_driver_projection import painted_binding
from .native_metric_clause_v2 import _layout_receipt, _native_blocks
from .native_physical_prose_v2 import _HORIZON, _NATIVE, _SOURCE
from .native_source_scope_v3 import product_scope
from .native_family_paragraphs_v3 import quoted_paragraph
from .native_paragraph_owner_v3 import paragraph_owner
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-physical-clauses-v3"
_END = "。！？!?"
_SOURCE = re.compile(
    _SOURCE.pattern
    + r"|监测显示|市场(?:参与者|人士)(?:对|称|预计|表示)|市场对.{0,32}(?:担忧|预期|存疑)|市场(?:普遍|一致)(?:认为|预计)|市场反馈|市场关注|投资者关注|交易员关注|调查指出|人士指出|(?:机构|专家|协会|企业|厂商|市场人士)(?:预计|指出|预测|认为)|据悉|网传|据.{1,15}消息|多头|空头|[“”「」]"
)
_ORDER = re.compile(
    r"多单|空单|做多|做空|买入|卖出|止损|止盈|套利|套保|入场|持仓|加仓|减仓|交易策略|投资建议|短多|短空|低多|高空|高抛|低吸|短线多|短线空|多配|空配|观望为主|抄底"
)
_MARKET = re.compile(
    r"价|盘面|期货|合约|行情|估值|基差|月差|升水|贴水|贴近成本线|买盘|卖盘|市场情绪|看涨|看跌|"
    r"利好|利空|利多|利淡|看多|看空|偏多|偏空|强势运行|弱势运行|多空|走势|反弹|震荡|磨底|筑底|"
    r"涨势|跌势|回调|回撤|上涨|下跌|反转|抗跌|反内卷交易|易涨|易跌|上方|下方|空间有限|"
    r"上行驱动|下行驱动|跟涨|跟跌|估值|远月|近月|交易|买卖|仍将承压运行|价格中枢|表现最[强弱]|"
    r"预期向好|单边|高低硫结构|美盘|外盘|牛市|熊市|降息|加息|领涨|领跌|止涨|止跌|强弱切换|强弱分化|追涨|追跌|偏强整理|偏弱整理|底部修复|见顶|见底|看好后市|谨慎乐观|向[上下](?:空间|仍需)|[上下]行空间|企稳反抽|驱动(?:偏向|向|朝)[上下]|市场(?:整体|仍然|继续|仍)?趋[强弱]|均线|止盈|止损"
)
_NOUNS = {
    "supply": r"供应(?:端|面|量|压力)?|供给(?:端|量|压力)?|产能(?:利用率)?|生产效率|生产节奏|日产(?:量)?|产量|排产(?:量)?|装置|"
    r"产线|开工(?:负荷|水平|率)?|开割|负荷|供货|货源|投产|复产|减产|增产|停产|检修|冷修|进口(?:量)?|出口(?:量)?|"
    r"到港(?:量)?|到货(?:量)?|发运(?:量)?|出栏(?:量|均重)?|存栏(?:量)?|补栏|补苗|新生仔猪数量|日熔(?:量)?|屠宰量",
    "demand": r"需求(?:端|量|面|预期)?|消费(?:端|量|力)?|成交(?:量)?|刚需|表需|订单(?:量)?|采购(?:量)?|备货|提货|走货|销量|购销",
    "inventory": r"库存(?:水平|量|压力)?|仓单(?:量)?|港库|社库|厂库|累库|去库|去化|补库|库容|库销比",
    "cost_profit": r"生产成本|养殖成本|加工成本|原料成本|成本(?:端)?|养殖效益|利润(?:率)?|毛利|盈利|亏损|加工费",
    "balance": r"供需(?:格局|矛盾|面|平衡表|结构|平衡)?|基本面|产业格局|供强需弱|供弱需强|供过于求|供不应求|供大于求|供需双弱|供需双强",
}
_POS = r"增加|增多|增量|增长|回升|上升|上行|走高|改善|好转|复苏|扩[大张]|恢复|提升|攀升|抬升|转强|走强|增强|加快|转旺|旺盛|增产|投产|复产"
_NEG = r"减少|减量|下降|下滑|回落|降低|收缩|缩减|转弱|走弱|削弱|减弱|减轻|放缓|承压|走低|下行|受限|减产|冷修|停产|下调"
_STABLE = r"企稳|趋稳|持稳|平稳|持平|变化不大|维持稳定|走平|变化有限"
_STATE = r"宽松|偏松|紧张|偏紧|趋紧|紧平衡|过剩|短缺|缺口|疲软|疲弱|偏弱|偏强|坚挺|低迷|一般|不佳|不足|不振|乏力|有限|充裕|充足|"
_STATE += r"偏高|偏低|高位|低位|旺季|淡季|双强|双弱|两旺|两弱|供大于求|供过于求|供不应求|供强需弱|供弱需强|韧性|压力|持续兑现|错配"
_BUILD = r"累库|累积|累增|积累|累库存|转累"
_DRAW = r"去库|去化|消化|降库|转去"
_TERMS = {k: re.compile(p) for k, p in _NOUNS.items()}
_PRED = re.compile(rf"{_POS}|{_NEG}|{_STABLE}|{_STATE}|{_BUILD}|{_DRAW}")
_MOVES = {k: re.compile(p) for k, p in (("up", _POS), ("down", _NEG), ("flat", _STABLE))}
_LIMIT = re.compile(r"不|未|难|有限|放缓|压力|增速|增幅|减幅|降幅|节奏|或有.{0,4}空间|速度|弹性|不足|有待|风险")
_CONDITION = re.compile(r"若(?:非)?|如果|一旦|假设|倘若|假如|只要|除非|在[^，,。；;]{2,48}(?:情况下|前提下)")
_WATCH = re.compile(
    r"(?:重点|持续|后续|密切|需(?:要)?|仍需|应|仍要|谨防)?(?:关注|观察|跟踪|警惕|留意|防范|警觉)"
)
_RISK = re.compile(r"风险(?:因素|提示|点)?[:：]|警惕|防范|谨防|风险[。；;]?$")
_BUCKETS = {
    **_HORIZON,
    "上周": "short_term",
    "本周": "short_term",
    "当周": "short_term",
    "下周": "short_term",
    "短线": "short_term",
}
_TIME = re.compile(
    r"中长期|短期内?|近期|短线|中期|长期|近端|远期|[上下本当]周|[上下本]月|[上下]半年|[一二三四]季度|\d{1,2}月(?:份|[上中下]旬|初|末|底)?|后续|后期"
)
_HEADING = re.compile(
    r"(?:【(?:基本面|市场逻辑|行情研判|供应端|需求端|观点|核心逻辑|核心观点|市场观点|风险提示)】|"
    r"(?:基本面(?:分析|方面)?|供需(?:方面)?|供应(?:方面|端)?|需求(?:方面|端)?|库存(?:方面|端)?|"
    r"市场逻辑|核心逻辑|主要逻辑|核心观点|风险提示|逻辑|观点|简评|点评|评)[:：]|[◆■●])"
)
_DEPENDS = re.compile(
    r"^(?:但|然而|不过|相反|否则|反之|从而|所以|这(?:将|意味着|种)|且|因此|其中|与之相反|更重要的是)"
)
_OPEN = re.compile(
    r"^(?:调预期|幅仍|幅扩大|度较|年内的|方面看[,，]|从而)|(?:以及|预计|因为|其中|伴随|这将|如果|但是|和|从而|或将|，|、|及|，则|持续变|处于|正在|维持)[。！？!?]?$"
)
_UNKNOWN_MOVE = re.compile(
    r"(?:(?:短期|后续|中期|整体|仍将|预计|或将|未来|价格)?(?:将|或)?(?:维持|继续|仍)?)(?:偏强|偏弱|承压|走强|走弱|反弹|上行|下行|高位|低位)(?:运行|整理|为主|格局|震荡)?$"
)
_RELATED = re.compile(
    r"精矿|铜矿|矿价|铜杆|铜箔|铝棒|组件|(?:汽油|柴油|成品油|3S|坯布)(?:库存|需求|供应)|猪肉|禽肉|蛋鸡苗|再生铝|替代品|副产品|外盘|CBOT|LME",
    re.I,
)
_PREMISE_OWNER = re.compile(r"需求|开工|压榨|供应|到港|进口|买船|库存|产能|消费|投产|减产|备货|采购")
_OUTCOME_PREFIX = (
    r"(?:(?:但|而|预计|预期|国内|我国|短期|近期|后续|[一二三四]季度|\d{1,2}月(?:份)?|未来|因此|则)){0,4}"
)
_CLOSED_TAIL = re.compile(
    rf"(?:{_POS}|{_NEG}|{_STABLE}|{_STATE}|{_BUILD}|{_DRAW}|"
    r"压力|不大|明确|仍存|缓解|减产|预期|节奏|速度|检修|兑现|放慢|趋势|格局|持稳|改善|加剧)"
    r"(?:明显|为主|延续|不改|放缓|有限|预期|状态|格局|趋势|周期)?$"
)
_ACTION_WORD = re.compile(r"做[多空]|[多空]配|买入|卖出|回落做多|高位做空")


@lru_cache(maxsize=300)
def owner(product):
    return re.compile(rf"(?:{_owner_pattern(product)})", re.I)


def _groups(text):
    return {key for key, pattern in _TERMS.items() if pattern.search(text)}


def _outcome(text):
    matches = list(_CONDITION.finditer(text))
    if not matches:
        return None, text
    if len(matches) != 1:
        return None, None
    (m,) = matches
    remainder = text[m.start() :]
    parts = re.split(r"[，,]", remainder, maxsplit=1)
    if len(parts) != 2 or not 3 <= len(parts[0]) <= 80 or not parts[1].rstrip(_END):
        return None, None
    return parts[0], parts[1]


def _untyped_market(text):
    for clause in re.split(r"[。，；,;！？]", text):
        if not clause:
            continue
        nouns = _groups(clause)
        if (
            _UNKNOWN_MOVE.fullmatch(clause)
            or (
                re.search(r"支撑|压制|制约|提振|拖累|打压", clause)
                and not re.search(
                    rf"(?:支撑|压制|制约|提振|拖累)(?:国内|其|终端|下游)?(?:{_NOUNS['demand']}|{_NOUNS['supply']})"
                    rf"|(?:需求|消费|开工|产量)(?:有|获|得到|受到|仍有|受到一定)支撑",
                    clause,
                )
            )
            or (
                not nouns
                and re.search(r"承压|偏[强弱]|[上下]移|[上下]行|走[强弱]|冲高|震荡|有压力|有支撑", clause)
            )
        ):
            return True
    return False


def _metric_sign(text, topic):
    # A change in the level, the rate and the pressure can all have different signs.
    # Only fully parsed, compatible readings get a directional metric.
    values = []
    other = [p for k, p in _TERMS.items() if k != topic]
    for clause in re.split(r"[，,；;。！？!?]", text):
        matches = list(_TERMS[topic].finditer(clause))
        for idx, noun in enumerate(matches):
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(clause)
            pred = clause[noun.end() : end]
            limit = min((m.start() for p in other if (m := p.search(pred))), default=len(pred))
            pred = pred[:limit]
            if topic == "inventory" and re.fullmatch(r"累库|去库|去化", noun[0]):
                pred = noun[0] + pred
            if not pred and len(matches) > 1:
                continue
            typed = _PRED.search(pred)
            if not typed:
                continue
            if _LIMIT.search(noun[0] + pred) or re.search(r"转为|由.{1,16}至", pred):
                values.append("unknown")
                continue
            if topic == "inventory" and re.search(_BUILD + "|" + _DRAW, pred):
                moves = {
                    key
                    for key, pattern in (("loose_or_build", _BUILD), ("tight_or_draw", _DRAW))
                    if re.search(pattern, pred)
                }
            else:
                moves = {k for k, p in _MOVES.items() if p.search(pred)}
            values.append(moves.pop() if len(moves) == 1 else "unknown")
    return values[0] if values and len(set(values)) == 1 else "unknown"


def _named_terminal_outcome(text, target, family):
    """A competing physical input may precede a separately named target outcome."""
    clauses = re.split(r"[，,。；;！？!?]", text.rstrip(_END))
    if not 2 <= len(clauses) <= 5 or any(not c for c in clauses):
        return None
    last = clauses[-1]
    head = re.match(rf"{_OUTCOME_PREFIX}(?:{owner(target).pattern})", last, re.I)
    if not head or not _TERMS[family].search(last[head.end() :]) or not _PRED.search(last[head.end() :]):
        return None
    if set(detect_page_products({"text": last})) != {target} or _RELATED.search(last):
        return None
    lead = "，".join(clauses[:-1])
    if not _PREMISE_OWNER.search(lead) or _CONDITION.search(lead) or _WATCH.search(lead):
        return None
    return last


_FRAME = re.compile(
    r"^(?:从)?(?P<frame>中长期|短期内?|中期|长期|近期)(?:来看|来看待|看|而言|视角看|展望)?[，,：:]"
)
_PERIOD_TEXT = re.compile(
    r"(?:(?:20\d{2}年)?\d{1,2}月份?(?:[上中下]旬|初|末|底)?|(?:今年|明年)?[一二三四]季度|"
    r"(?:上|下)半年)(?:前|后|附近)?"
)
_QUALITIES = {
    "hedged": re.compile(r"有望|或将|可能"),
    "moderate": re.compile(r"较大概率|大概率"),
    "strong": re.compile(r"几乎确定|确定无疑"),
}
_MODAL_CONFLICT = re.compile(r"并非|未必|不(?:太|大)?可能|可能性|尚难|概率(?:不高|有限)|难以确定|未见|不见得")


def _printed_period(conclusion, previous, family):
    markers = list(dict.fromkeys(_TIME.findall(conclusion)))
    frame = _FRAME.match(conclusion)
    if frame and not ((set(markers) & set(_BUCKETS)) - {frame["frame"]}):
        return frame["frame"]
    prior = _text(previous)
    if prior and (_PERIOD_TEXT.fullmatch(prior) or _TIME.fullmatch(prior)):
        # A calendar qualifier belongs to the target metric only when it is
        # local to that assessment. Preserve the actual printed span.
        related = [
            clause
            for clause in re.split(r"[，,。；;！？!?]", conclusion)
            if prior in clause and _TERMS[family].search(clause) and _PRED.search(clause)
        ]
        if len(related) == 1 and (len(markers) == 1 or _PERIOD_TEXT.fullmatch(prior)):
            return prior
    if len(markers) == 1 and (
        conclusion.startswith(markers[0]) or re.search(rf"(?:预计|预期){re.escape(markers[0])}", conclusion)
    ):
        return markers[0]
    return None


def _printed_conviction(conclusion, family):
    clauses = [clause for clause in re.split(r"[，,。；;！？!?]", conclusion) if clause]
    levels = set()
    for clause in clauses:
        cues = {level for level, words in _QUALITIES.items() if words.search(clause)}
        if not cues:
            continue
        if (
            _MODAL_CONFLICT.search(clause)
            or not _TERMS[family].search(clause)
            or not _PRED.search(clause)
            or _WATCH.search(clause)
            or _groups(clause) - {family}
        ):
            return "unknown"
        levels.update(cues)
    return levels.pop() if len(levels) == 1 else "unknown"


def _reading(row, text):
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    body = _HEADING.sub("", _text(text), count=1).strip("：:")
    if (
        target not in PRODUCT_CATALOG
        or not 5 <= len(body) <= 460
        or _MARKET.search(body)
        or _SOURCE.search(body)
        or _ORDER.search(body)
        or _OPEN.search(body)
        or _untyped_market(body)
    ):
        return None
    condition, conclusion = _outcome(body)
    if not conclusion or (row.get("condition_text") and _text(row["condition_text"]) != condition):
        return None
    if condition and (
        re.search(r"^(?:若|如果)(?:是|没有|有|并非)(?:这样|如此|的话|该情况)", condition)
        or _WATCH.search(body[: body.index(condition)])
    ):
        return None
    subject = _text(row.get("subject"))
    summary = _text(row.get("statement"))
    if _MARKET.search(summary) or _ORDER.search(summary) or _untyped_market(summary):
        return None
    source_groups = _groups(conclusion)
    summary_groups = _groups(summary + "。" + subject)
    topic = row.get("topic_slot")
    shared = source_groups & summary_groups
    if topic in _TERMS and topic in shared:
        family = topic
    elif topic in ("supply", "demand", "other") and "balance" in shared:
        family = "balance"
    elif topic in ("risk", "policy", "other") and len(shared) == 1:
        (family,) = shared
    else:
        return None
    watch = _WATCH.search(body)
    watch_only = bool(
        watch
        and not condition
        and not _PRED.search(body[: watch.start()])
        and (watch.start() <= 10 or _RISK.search(body[: watch.start()]))
    )
    if watch_only:
        if not _TERMS[family].search(body[watch.end() :]) or _ACTION_WORD.search(summary):
            return None
        assertion = "risk_factor" if _RISK.search(body) else "monitoring"
    else:
        if (
            not _PRED.search(conclusion)
            or _DEPENDS.match(body)
            or row.get("assertion_role") != "forecast_or_view"
        ):
            return None
        assertion = "forecast_or_view"
    # Prevent projected commodity outcomes from inheriting the direction of
    # a premise, a second product, or a different location in the supply chain.
    competing = set(detect_page_products({"text": body})) - {target}
    if competing or _RELATED.search(body):
        if condition:
            if set(detect_page_products({"text": conclusion})) != {target} or _RELATED.search(conclusion):
                return None
        else:
            conclusion = _named_terminal_outcome(body, target, family)
            if not conclusion:
                return None
    named = owner(target).search(conclusion)
    if named and (
        _RELATED.search(conclusion)
        or (
            family not in _groups(conclusion[named.end() :])
            and not re.search(
                rf"(?:{_TERMS[family].pattern}).{{0,4}}(?:{owner(target).pattern})", conclusion, re.I
            )
        )
    ):
        return None
    period = _printed_period(conclusion, row.get("horizon_text"), family)
    return {
        "family": family,
        "condition": condition,
        "assertion": assertion,
        "period": period,
        "explicit_owner": bool(named),
        "source_groups": sorted(source_groups),
        "outcome": conclusion,
    }


def surface(row, products=None):
    e = row.get("evidence") or {}
    if (
        not eligible_state(row)
        or e.get("source_kind") not in _NATIVE
        or not e.get("bboxes")
        or row.get("attribution_kind") != "author"
        or row.get("stance_type") not in ("fundamental_driver", "risk_watch")
        or row.get("strategy_action") not in (None, "none")
        or any(
            row.get(k)
            for k in (
                "contract",
                "entry_zone",
                "stop_loss",
                "target_zone",
                "long_leg",
                "short_leg",
                "horizon_start",
                "horizon_end",
            )
        )
    ):
        return "outside_physical_claim_family", None
    quote = _text(row.get("quote"))
    if not quote or _text(e.get("matched_text")).count(quote) != 1:
        return "ambiguous_physical_fragment", None
    decision = _reading(row, quote)
    return ("physical_family_candidate", decision) if decision else ("no_typed_physical_claim", None)


def _standalone(physical, bound, literal, glyphs, target):
    layout = _layout_receipt(physical, bound, literal, glyphs, target)
    if layout:
        return layout
    # A routed first line can begin immediately after a printed chapter title.
    # Verify both the original block and the physically separate preceding line.
    text = _text(literal)
    blocks = [(box, raw) for box, raw in _native_blocks(physical) if _text(raw).startswith(text)]
    if len(blocks) != 1 or not text.endswith(tuple(_END)):
        return None
    box, _ = blocks[0]
    first = glyphs[0]["bbox"]
    if abs(first[1] - box[1]) > 0.012 or first[0] < box[0] - 0.004:
        return None
    lines = [
        p
        for p in _paper_lines(physical)
        if p["bbox"][3] <= first[1] + 0.001
        and min(p["bbox"][2], first[2]) - max(p["bbox"][0], first[0]) > 0.008
    ]
    prev = max(lines, key=lambda p: p["bbox"][3], default=None)
    if prev:
        h = prev["bbox"][3] - prev["bbox"][1]
        if _SOURCE.search(prev["text"]) or _CONDITION.search(prev["text"]):
            return None
        if (
            not prev["text"].endswith(tuple(_END))
            and not _HEADING.fullmatch(prev["text"])
            and (first[1] - prev["bbox"][3] < max(0.012, h * 1.2) or len(prev["text"]) > 45)
        ):
            return None
        return {"preceding_text": prev["text"], "preceding_bbox": prev["bbox"], "native_block": box}
    if physical.number == 0 and box[1] > 0.04 and first[1] < 0.32:
        return {"first_folio": True, "native_block": box}
    return None


def printed_window(row, page, physical, target):
    quote = _text(row["quote"])
    archived = _proof(row, page, row["evidence"])
    if (
        not archived
        or _table_contaminated(archived, page)
        or physical.rotation
        or physical.number + 1 != row["page_number"]
        or page["page_number"] != row["page_number"]
        or not painted_binding(physical, archived, quote)
    ):
        return None
    full = _text(physical.get_text())
    if full.count(quote) != 1:
        return None
    before, _, after = full.partition(quote)
    previous = re.split(r"[。！？!?]", before.rstrip(_END))[-1]
    if (
        not before
        and _continues_previous_page(physical)
        or _SOURCE.search(previous)
        or _DEPENDS.match(after)
        and quote.endswith(tuple(_END))
    ):
        return None
    # Start with the complete original routed quotation, then try the enclosing
    # sentence on the actual page. Preserve the archived first extraction.
    texts = [quote]
    left = re.split(r"[。！？!?]", before)[-1]
    right = re.match(r"[^。！？!?]{0,200}[。！？!?]", after)
    if len(left) <= 180 and (quote.endswith(tuple(_END)) or right):
        texts.append(left + quote + ("" if quote.endswith(tuple(_END)) else right[0]))
    for text in dict.fromkeys(texts):
        if not 5 <= len(text) <= 460 or full.count(text) != 1:
            continue
        lead, _, tail = full.partition(text)
        if _DEPENDS.match(tail) or _SOURCE.search(re.split(r"[。！？!?]", lead.rstrip(_END))[-1]):
            continue
        raw = row["quote"] if text == quote else _literal_span(text, page)
        if not raw:
            continue
        bound = archived if text == quote else _proof({**row, "quote": raw}, page)
        if (
            not bound
            or _table_contaminated(bound, page)
            or not set(bound["block_ids"]) & set(archived["block_ids"])
        ):
            continue
        painted = painted_binding(physical, bound, raw)
        if not painted:
            continue
        printed_label = _HEADING.search(lead[-18:])
        starts = bool(lead and lead[-1] in _END or printed_label and lead.endswith(printed_label[0]))
        if starts and text.endswith(tuple(_END)):
            geometry = {"closed_sentence": True}
        else:
            geometry = _standalone(physical, bound, raw, painted["literal_lines"], target)
        if geometry:
            return raw, bound, archived, geometry
    return None


def missing_physical_assertion(summary, source):
    """Keep a compound first extraction pending when another asserted metric lacks a source."""
    absent = (_groups(summary) - _groups(source)) - {"balance"}
    for clause in re.split(r"[，,；;。！？!?]", summary):
        for family in absent:
            term = _TERMS[family].search(clause)
            if term and _PRED.search(clause[term.end() :]):
                return True
    return False


def analyze(row, page, physical, products=None):
    reason, initial = surface(row, products)
    if not initial:
        return reason, None
    target = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    window = printed_window(row, page, physical, target) or quoted_paragraph(row, page, physical, target)
    if not window:
        return "physical_clause_printed_boundaries_unproved", None
    literal, bound, archived, geometry = window
    text = _text(literal)
    if not text.endswith(tuple(_END)) and not _CLOSED_TAIL.search(re.split(r"[，,；;。！？!?]", text)[-1]):
        return "physical_clause_open_predicate", None
    if missing_physical_assertion(_text(row.get("statement")), text):
        return "another_summarized_metric_lacks_printed_context", None
    final = _reading(row, text)
    if (
        not final
        or any(initial[k] != final[k] for k in ("family", "assertion"))
        or initial["condition"]
        and initial["condition"] != final["condition"]
        or initial["period"]
        and final["period"] != initial["period"]
    ):
        return "expanded_physical_clause_has_different_role", None
    if final["explicit_owner"]:
        scope = {"product": target, "scope": "named_in_physical_outcome", "page_number": row["page_number"]}
    else:
        bound_row = {**row, "quote": literal, "evidence": bound}
        if geometry.get("kind") == "complete_ruled_logic_cell" and geometry.get("product") == target:
            scope = {
                "version": geometry["version"],
                "product": target,
                "scope": geometry["kind"],
                "lines": geometry["lines"],
            }
        else:
            scope = product_scope(bound_row, page, physical, products) or paragraph_owner(
                bound_row, page, physical, target
            )
        if not scope:
            return "physical_clause_has_no_verified_product", None
    family = final["family"]
    action = final["assertion"]
    topic = row.get("topic_slot")
    if action != "forecast_or_view":
        topic = "risk"
    elif topic in ("risk", "policy", "other") and family != "balance":
        topic = family
    conclusion = final["outcome"]
    metric = (
        _metric_sign(conclusion, family) if family != "balance" and action == "forecast_or_view" else "unknown"
    )
    summary_sign = _metric_sign(_text(row.get("statement")), family) if family != "balance" else "unknown"
    if summary_sign != metric:
        metric = "unknown"
    # Keep a compound, balance or directionless metric literal with its own
    # qualifiers. Individual indicators are not substitutes for a market price.
    subject = row.get("subject")
    period = final["period"]
    fields = {
        "statement": text,
        "quote": literal,
        "subject": subject if subject and _text(subject) in text else target,
        "topic_slot": topic,
        "assertion_role": action,
        "stance_type": "fundamental_driver" if action == "forecast_or_view" else "risk_watch",
        "price_direction": None,
        "price_implication": "unknown",
        "price_level": "unknown",
        "direction": "unknown",
        "metric_direction": metric,
        "condition_text": final["condition"],
        "horizon_text": period,
        "horizon_bucket": _BUCKETS.get(period, "unspecified"),
        **retained_driver_fields(row, text),
    }
    if action == "forecast_or_view":
        fields["conviction"] = _printed_conviction(conclusion, family)
    return "bound_physical_family", {
        "fields": fields,
        "rule_version": VERSION,
        "admission": False,
        "source_evidence": bound,
        "archived_evidence": archived,
        "semantics": final,
        "product_scope": scope,
        "layout": geometry,
    }
