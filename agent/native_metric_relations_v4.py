"""Bind a printed metric assessment to its own object and reproduce the complete source."""

import re

from . import native_original_context_v4 as context, native_physical_families_v3 as physical_v3
from . import native_product_digest_rows_v4 as digest_rows
from .historical_driver_fields import retained_driver_fields
from .historical_view_fields import _proof, _text
from .historical_explicit_price_conclusions import _table_contaminated
from .native_driver_projection import painted_binding
from .native_claim_bylines import _visible
from .numbered_risk_product_scope import _paper_lines
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_router import detect_page_products
from .native_driver_eligibility import eligible_state
from .native_market_prose_v2 import _ATTRIBUTION, _CONDITION_CUE, _CONTRACT, _FORECAST, _target
from .native_physical_prose_v2 import _NATIVE

VERSION = "native-scoped-metric-relations-v4"
# Keep different objects distinct, including the speed of inventory changes
# and a signed basis versus the size of a discount.
_OBJECTS = {
    "cost_profit": {
        "processing_fee": r"加工费(?:用)?|加工差",
        "margin": r"(?:盘面|现货|加工|养殖|压榨|冶炼|生产|进口|出口)利润|毛利(?:润)?|利润",
        "cost": r"(?:生产|养殖|加工|原料|进口)成本|成本(?:端)?",
    },
    "basis_spread": {
        "basis": r"(?:期现|现货|盘面)?基差(?:报价)?",
        "calendar_spread": r"月间价差|跨月价差|月差",
        "premium_discount": r"(?:现货)?升贴水",
        "discount_size": r"(?:现货)?贴水",
        "premium_size": r"(?:现货)?升水",
    },
    "inventory": {
        "draw_pace": r"去(?:库|化)(?:速度|进度|节奏|速率|幅度)|库存降幅",
        "build_pace": r"累库(?:速度|进度|节奏|速率|幅度)|库存增幅",
        "inventory_level": r"(?:社会|港口|企业|商业|总|工厂|厂内)?库存(?:水平|量)?|厂库|社库|港库|仓单量",
        "stock_cycle": r"累库|去库|降库",
    },
    "supply": {
        "capacity": r"新增产能|新产能|产能投放|产能投产|新增装置|新装置|产能",
        "production": r"产量|日产|排产|开工率|开工负荷|负荷|开工",
        "arrivals": r"到港量|到货量|发运量|进口量|出栏量|出栏均重|到港|发运|出栏",
        "transport": r"运力(?:供给|供应)?|船舶投放|有效运力",
        "availability": r"供应(?:量|端|面)?|供给(?:量|端|面)?|货源",
    },
    "demand": {
        "consumption": r"国内需求|需求(?:端|面|量)?|消费(?:端|量)?|订单(?:量)?|表需|采购量|销量",
    },
    "balance": {"balance": r"供需(?:格局|结构|平衡|基本面|面|矛盾)?|基本面|供需双弱|过剩|供大于求"},
}
_TOPIC = {name: topic for topic, objects in _OBJECTS.items() for name in objects}
_WORDS = re.compile(
    "|".join(f"(?P<{name}>{regex})" for objects in _OBJECTS.values() for name, regex in objects.items())
)
_MOVES = {
    "up": r"回升|上升|上行|走高|抬升|增加|增多|攀升|扩张|走扩|走阔|走强|回暖|回补|提升|上调|加快|扩大|增长|改善",
    "down": r"回落|下降|下行|走低|降低|减少|缩减|下滑|走弱|收窄|收缩|降温|放缓|减慢|下调|压缩|转弱|回吐",
    "range": r"(?:低位|高位|区间|窄幅|宽幅|横盘)?(?:震荡|振荡|波动)(?:整理|运行)?",
    "flat": r"持稳|企稳|稳定|平稳|持平|走平|变动不大|变化不大",
    "unknown": r"偏弱|偏强|承压|偏紧|宽松|紧张|偏松|紧平衡|平衡|不及预期|低位|高位|低迷|疲软|过剩|不足|疲弱|不佳|坚挺|强劲|韧性|压力|扭亏|亏损|受限|释放|兑现|投放|投产|检修|复产|旺季|淡季|短缺|维持弱势|维持强势",
}
_PRED = re.compile("|".join(f"(?P<{k}>{v})" for k, v in _MOVES.items()))
_QUALIFIED = re.compile(
    r"空间|有限|难|未|不(?!大$)|压力|风险|尚待|有待|幅度|速度|节奏|动能|预期差|可能性|概率不"
)
_SPLIT = re.compile(r"[，,；;。！？!?、]+")
_HEADER = re.compile(r"^(?:投资建议|行情研判|供应端|需求端|库存方面|观点|基本面|策略观点|展望)[:：]")
# A quoted assessment of a spread may use trading vocabulary as a modifier
# ("盘面加工费"). Only suppress that vocabulary inside the proven object.
_NON_METRIC = re.compile(
    r"价|策略|涨|跌|关注|跟踪|不确定性|空配|多配|上方|下方|观点分歧|现货及|现货和|期现货|盘面|期价|期货|合约|走势|市场情绪|估值|多空|看[多空]|利[多空好]|偏[多空]|套利|正套|反套|筑底|见顶|跟[涨跌]|支撑|托底|压制|压低|拖累|拉动[价盘]|涨跌|上涨|下跌|报涨|跌停|涨停|买入|卖出|多单|空单|观望|建议|操作"
)
_SUBPRODUCT = re.compile(
    physical_v3._RELATED.pattern + r"|锂矿|硅片|电池片|生丝|硅料|铝土矿|棉纱线|铝水|钢坯|废铜"
)
_PAST_PRICE = re.compile(
    r"^(?:上周|昨日|上一交易日|周五收盘|截至上周五)(?:国内)?[^，,；;。]{0,12}(?:期价|收盘价|现货价格)(?:已经|累计|小幅|大幅|环比|较前日)*(?:上涨|下跌|回升|回落|收涨|收跌)(?:了)?(?:[0-9.]+[%％]?)?$"
)
_VOL = re.compile(
    r"(?:波动(?:率|性|幅度|风险)?|不确定性)(?:仍将|或将|可能|或|将|会|进一步|有所|明显|显著|持续|仍然|较|偏|加速|明显地)*(?:放大|加剧|加大|上升|增加|增强|扩大|较大|较高|高企|上行)|(?:可能|或将|将|或)(?:会|出现|迎来|面临|有)?(?:较大|大幅|剧烈|明显|更大)波动(?:风险)?"
)
_VOL_WATCH = re.compile(r"(?:注意|警惕|关注|留意|防范|谨防)[^，,。；;]{0,32}(?:波动风险|波动率|不确定性)")
_ACTION = re.compile(r"套利|做[多空]|观望|多单|空单|逢高|逢低|长线多|卖出|买入")
_SHARED_OWNER = re.compile(r"豆系|黑色系|能化板块|油脂板块|有色板块|贵金属板块|煤焦钢|产业链整体")
_SAFE_MOD = r"(?:(?:将|会|仍|预计|预期|或|有望|可能|持续|逐步|继续|有所|明显|稳步|加速|小幅|大幅|边际|进一步|环比|同比|季节性|在|维持|出现|呈现|短期|整体|一定程度上|则|受到|遭到|延续|保持|低位|高位|窄幅|区间|偏|将会|震荡)){0,7}"
_EXPLICIT = re.compile(
    r"^(?:【(?:行情展望|核心观点|逻辑分析|投资建议|研究观点|供需展望)】|(?:行情研判|核心观点|后市展望|投资建议|观点及策略|逻辑分析)[:：])"
)
_NEXT = re.compile(
    r"^(?:[0-9]+[.、][0-9]*(?:[、. ]|[（(])?|【|图表?[0-9]|[一二三四五六七八九十]+[、.]|免责声明|风险提示)"
)


def _labelled_sentence(row, page, physical, target):
    """An entire printed, author-labelled block ending at a section break."""
    quote = _text(row.get("quote"))
    if not _EXPLICIT.match(quote) or not quote.endswith("。") or len(quote) > 300:
        return None
    bound = _proof(row, page, row["evidence"])
    if (
        not bound
        or bound["source_kind"] != "native_block"
        or physical.rotation
        or physical.number + 1 != row["page_number"]
        or page["page_number"] != row["page_number"]
        or _text(bound["matched_text"]) != quote
        or _table_contaminated(bound, page)
    ):
        return None
    ink = painted_binding(physical, bound, quote)
    if not ink:
        return None
    glyphs = ink["literal_lines"]
    lines = _paper_lines(physical)
    if "".join(line["text"] for line in glyphs) != quote or _text(physical.get_text()).count(quote) != 1:
        return None
    first, last = glyphs[0]["bbox"], glyphs[-1]["bbox"]
    same_column = [line for line in lines if abs(line["bbox"][0] - first[0]) <= 0.06]
    after = min(
        (line for line in same_column if line["bbox"][1] > last[3] - 0.001),
        key=lambda line: line["bbox"][1],
        default=None,
    )
    if not after or not _NEXT.match(after["text"]) or after["bbox"][1] - last[3] > 0.10:
        return None
    before = max(
        (line for line in same_column if line["bbox"][3] <= first[1] + 0.001),
        key=lambda line: line["bbox"][3],
        default=None,
    )
    if before and (physical_v3._SOURCE.search(before["text"]) or _CONDITION_CUE.search(before["text"])):
        return None
    anchors = _visible(physical, [after])
    if not anchors:
        return None
    return (
        row["quote"],
        bound,
        bound,
        {"kind": "complete_labelled_assessment_before_section", "lines": anchors},
    )


def evidence_window(row, page, physical, target):
    return (
        _labelled_sentence(row, page, physical, target)
        or digest_rows.window(row, page, physical, target)
        or physical_v3.printed_window(row, page, physical, target)
        or physical_v3.quoted_paragraph(row, page, physical, target)
        or context.window(row, page, physical, target)
    )


def owner_scope(row, page, physical, products, target, literal, bound, layout):
    if (
        layout.get("kind") in ("complete_ruled_logic_cell", digest_rows.KIND)
        and layout.get("product") == target
    ):
        return {"scope": layout["kind"], "product": target, "lines": layout["lines"]}
    bound_row = {**row, "quote": literal, "evidence": bound}
    return context.product_scope(bound_row, page, physical, products) or physical_v3.paragraph_owner(
        bound_row, page, physical, target
    )


_NOT_PERIOD = {"整体", "总体", "总体上", "预计", "大概率", "持续", "依然", "偏强", "偏弱", "供需方面"}
_CALENDAR = re.compile(
    r"(?:[12]?[0-9]{2,3}年?)?(?:[1-4]季度|Q[1-4]|H[12]|[1-9]月(?:底|初|末|上旬|中旬|下旬)?|1[0-2]月(?:底|初|末|上旬|中旬|下旬)?)|全年|节后|节前|年内|今年|明年|旺季|淡季",
    re.I,
)


def _period(row, focal, noun):
    # 1-5月差 is a contract pair. A temporal qualifier on a distinct input
    # ("短期扰动不改过剩") does not date the assessed metric.
    focal = re.sub(r"[A-Za-z]{0,3}[0-9]{1,2}[-－–][0-9]{1,2}(?=月差)", "", focal)
    range_pattern = (
        r"(?:20[0-9]{2}年)?(?:1[0-2]|[1-9])月?(?:[-—－–~至到、])(?:1[0-2]|[1-9])月(?:份|底|初|末)?"
    )
    date_ranges = re.findall(range_pattern, focal)
    calendar_text = re.sub(range_pattern, "", focal)
    markers = set(date_ranges) | set(physical_v3._TIME.findall(calendar_text))
    if len(markers) > 1:
        return False, None
    chosen = next(iter(markers), None)
    if chosen and noun in focal and focal.index(chosen) < focal.index(noun):
        middle = focal.split(chosen, 1)[1].split(noun, 1)[0]
        if _WORDS.search(middle) or re.search(
            r"扰动|因|受|不改|导致|带来|伴随|带动|影响|拖累|使得|过后|之后", middle
        ):
            chosen = None
    old = _text(row.get("horizon_text"))
    if old and old != chosen and old not in _NOT_PERIOD and not re.fullmatch(_FORECAST, old):
        if old not in focal or chosen or not _CALENDAR.fullmatch(old):
            return False, None
        chosen = old
    return True, chosen


def _assessment(clause):
    matches = list(_WORDS.finditer(clause))
    result = []
    for index, word in enumerate(matches):
        name = word.lastgroup
        tail = clause[word.end() : matches[index + 1].start() if index + 1 < len(matches) else len(clause)]
        if name == "stock_cycle":
            motion = "loose_or_build" if word[0] == "累库" else "tight_or_draw"
            if _QUALIFIED.search(clause) or re.search(
                r"难以|无法|尚未|不再|尚难|能力|结束|逆转|扭转|减缓|空间|见顶|放慢|放缓|停滞", clause
            ):
                motion = "unknown"
        else:
            assessment = _PRED.search(tail)
            if not assessment:
                if name == "balance" and word[0] in ("过剩", "供大于求"):
                    result.append((name, word[0], "unknown"))
                continue
            motion = assessment.lastgroup
            if (
                re.search(r"负增长|负增速|由负转正|由正转负|增速|降幅收窄|降幅扩大", tail)
                or _QUALIFIED.search(tail)
                or len({m.lastgroup for m in _PRED.finditer(tail)} - {"unknown"}) > 1
            ):
                motion = "unknown"
            if motion != "unknown" and not re.fullmatch(
                _SAFE_MOD + re.escape(assessment[0]) + r"(?:运行|整理|为主|态势|趋势|预期)?", tail
            ):
                motion = "unknown"
            if name == "discount_size" and motion not in {"range", "flat"}:
                # "贴水收窄" names the spread, without a signed basis convention.
                motion = "unknown"
        result.append((name, word[0], motion))
    return result


def _parse_metrics(text, target):
    if (
        len(text) > 490
        or _SHARED_OWNER.search(text)
        or _SUBPRODUCT.search(text)
        or physical_v3._SOURCE.search(text)
        or _ATTRIBUTION.search(text)
    ):
        return None
    if _CONDITION_CUE.search(text) or _CONTRACT.search(text) or _ACTION.search(text):
        return None
    body = _HEADER.sub("", text)
    clauses = [c for c in _SPLIT.split(body) if c]
    results = []
    for clause in clauses:
        if _PAST_PRICE.fullmatch(clause):
            results.append((clause, []))
            continue
        stripped = re.sub(
            r"(?:期货|盘面)(?=(?:现货)?(?:加工费|加工利润|基差))|现货(?=(?:基差|升贴水|升水|贴水))",
            "",
            clause,
        )
        stripped = re.sub(r"月间价差|跨月价差|基差报价", "相对指标", stripped)
        if _NON_METRIC.search(stripped) or set(detect_page_products({"text": clause})) - {target}:
            return None
        assessed = _assessment(clause)
        # Each substantive printed clause needs an identified metric. Unowned
        # trailing calls and adverse qualifications stay open for review.
        if not assessed and not (
            physical_v3._FRAME.fullmatch(clause + "，")
            or _HEADER.fullmatch(clause)
            or re.fullmatch(
                r"综合来看|总体而言|总体来看|整体而言|整体来看|从基本面看|从供需看|基本面上|结构角度", clause
            )
        ):
            return None
        results.append((clause, assessed))
    return results


def _reading(row, text):
    target = _target(row)
    summary = _text(row.get("statement"))
    if target not in PRODUCT_CATALOG or not summary or not text or _ACTION.search(text + "。" + summary):
        return None
    if row.get("condition_text") or row.get("attribution_kind") != "author":
        return None
    risk_body = re.sub(r"^(?:风险提示|风险因素|风险点)[:：]", "", text)
    risk_summary = re.sub(r"^(?:风险提示|风险因素|风险点)[:：]", "", summary)
    if row.get("topic_slot") == "risk" and (_VOL.search(risk_body) or _VOL_WATCH.search(risk_body)):
        source_watch = _VOL_WATCH.search(risk_body)
        if (
            not (_VOL.search(summary) or _VOL_WATCH.search(summary))
            or _NON_METRIC.search(re.sub(r"价格|不确定性|关注|跟踪", "", risk_body + "。" + risk_summary))
            or re.search(
                r"涨|跌|偏强|偏弱|[上下]行风险|震荡|看多|看空|如果|一旦|若|收益率|[无不未]需|无需|未必|不会|不高|不大|有限|不是|并非|基差|加工费|下游|原料|宏观不确定性",
                text + "。" + summary,
            )
            or physical_v3._SOURCE.search(text)
            or _ATTRIBUTION.search(text)
            or _CONDITION_CUE.search(text)
            or set(detect_page_products({"text": text + "。" + summary})) - {target}
            or len([c for c in _SPLIT.split(risk_body) if c]) > 1
        ):
            return None
        # Preserve the monitored object and avoid converting volatility into
        # an outright price direction or treating an instruction as conviction.
        obj = next((w for w in ("不确定性", "波动") if w in text and w in summary), None)
        if not obj:
            return None
        if obj == "不确定性" and not re.search(r"供应|供给|需求|库存|产量|投产|发运|到港", risk_body):
            return None
        role = "monitoring" if source_watch and "风险" not in text else "risk_factor"
        return {
            "family": "volatility_or_uncertainty",
            "topic": "risk",
            "object": obj,
            "motion": "unknown",
            "assessment": text,
            "explicit": False,
            "role": role,
        }
    if row.get("assertion_role") != "forecast_or_view":
        return None
    source = _parse_metrics(text, target)
    previous = _parse_metrics(summary, target)
    if not source or not previous:
        return None
    src = {name for _, facts in source for name, _, _ in facts}
    old = {name for _, facts in previous for name, _, _ in facts}
    if not old or not old <= src:
        return None
    topic = row.get("topic_slot")
    focus = {name for name in old if _TOPIC[name] == topic}
    if not focus and old == {"balance"} and topic in ("supply", "demand", "other"):
        focus = old
    if len(focus) != 1:
        return None
    (name,) = focus
    hits = [
        (clause, noun, motion) for clause, facts in source for kind, noun, motion in facts if kind == name
    ]
    motions = {m for _, facts in previous for kind, _, m in facts if kind == name}
    if len(hits) != 1 or len(motions) != 1:
        return None
    clause, noun, motion = hits[0]
    if motions != {motion}:
        return None
    if any(_TOPIC[k] == "basis_spread" for k in src) and topic != "basis_spread":
        return None
    if _TOPIC[name] == "balance":
        motion = "unknown"
    # A nearby product in an input clause cannot claim the terminal assessment.
    lead = clause.partition(noun)[0]
    explicit = bool(
        re.search(
            rf"(?:{physical_v3.owner(target).pattern})(?:的|现货|期货|盘面|后市|短期|国内)?$", lead, re.I
        )
    )
    if not explicit and name == "calendar_spread":
        symbol = PRODUCT_CATALOG[target].get("symbol", "")
        pair = re.fullmatch(r"([A-Za-z]{1,3})(0?[1-9]|1[0-2])[-－–](0?[1-9]|1[0-2])", lead)
        explicit = bool(pair and pair[1].upper() == symbol.upper() and int(pair[2]) != int(pair[3]))
    if not explicit and set(detect_page_products({"text": lead})) - {target}:
        return None
    return {
        "family": name,
        "topic": topic,
        "object": noun,
        "motion": motion,
        "assessment": clause,
        "explicit": explicit,
        "role": "forecast_or_view",
    }


def surface(row, products=None):
    archive = row.get("evidence") or {}
    if (
        not eligible_state(row)
        or archive.get("source_kind") not in _NATIVE
        or not archive.get("bboxes")
        or row.get("stance_type") not in ("fundamental_driver", "risk_watch")
        or row.get("strategy_action") not in (None, "none")
        or any(
            row.get(key)
            for key in (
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
        return "outside_metric_relations", None
    quote = _text(row.get("quote"))
    if not 4 <= len(quote) <= 480 or _text(archive.get("matched_text")).count(quote) != 1:
        return "metric_quote_not_unique", None
    parsed = _reading(row, quote)
    return ("candidate", parsed) if parsed else ("no_corresponding_single_metric", None)


def _local_conviction(decision):
    clause = decision["assessment"]
    if (
        decision["role"] != "forecast_or_view"
        or physical_v3._MODAL_CONFLICT.search(clause)
        or _QUALIFIED.search(clause)
        or len(list(_WORDS.finditer(clause))) != 1
    ):
        return "unknown"
    levels = {level for level, pattern in physical_v3._QUALITIES.items() if pattern.search(clause)}
    return next(iter(levels)) if len(levels) == 1 else "unknown"


def analyze(row, page, physical, products=None):
    reason, initial = surface(row, products)
    if not initial:
        return reason, None
    target = _target(row)
    window = evidence_window(row, page, physical, target)
    if not window:
        return "metric_relation_sentence_not_closed", None
    literal, bound, archived, layout = window
    text = _text(literal)
    decision = _reading(row, text)
    if not decision or any(decision[k] != initial[k] for k in ("family", "motion", "role", "object")):
        return "metric_relation_changes_in_full_source", None
    focal = decision["assessment"]
    ok, period = _period(row, focal, decision["object"])
    if not ok:
        return "metric_horizon_not_uniquely_bound", None
    if decision["explicit"]:
        scope = {"scope": "product_modifies_metric", "product": target, "page_number": row["page_number"]}
    else:
        scope = owner_scope(row, page, physical, products, target, literal, bound, layout)
        if not scope:
            return "metric_relation_owner_unproved", None
    fields = {
        "statement": text,
        "quote": literal,
        "subject": decision["object"],
        "topic_slot": decision["topic"],
        "assertion_role": decision["role"],
        "stance_type": "fundamental_driver" if decision["role"] == "forecast_or_view" else "risk_watch",
        "price_direction": None,
        "price_level": "unknown",
        "price_implication": "unknown",
        "direction": "unknown",
        "metric_direction": decision["motion"],
        "horizon_text": period,
        "horizon_bucket": physical_v3._BUCKETS.get(period, "unspecified"),
        "condition_text": None,
        **retained_driver_fields(row, text, assessment=focal),
    }
    fields["conviction"] = _local_conviction(decision)
    return "source_bound_metric_relation", {
        "fields": fields,
        "semantics": decision,
        "product_scope": scope,
        "source_evidence": bound,
        "archived_evidence": archived,
        "layout": layout,
        "rule_version": VERSION,
        "admission": False,
    }
