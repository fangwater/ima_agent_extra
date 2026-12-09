"""Prove that bound prose predicates describe physical metrics, then clear a price field."""

import re
from functools import lru_cache

import pymupdf

from .historical_single_fundamental_view import _owner_pattern, _parse
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .non_price_backlog_triage import DIAGNOSTIC
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "historical-physical-price-field-v1"
PENDING = "non_price_direction_cleared_pending_semantic_review"
_TOPICS = {"supply", "demand", "inventory", "cost_profit", "other"}
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_SENTENCE = r"[。！？!?；;]"
_CLAUSE = r"[，,、。！？!?；;]"
_MARKET = re.compile(
    r"价|盘面|期货|现货|合约|行情|走势|基差|月差|升水|贴水|内外盘|[美外]盘|"
    r"利多|利空|利好|利淡|看多|看空|偏多|偏空|偏强运行|偏弱运行|反弹|回调|震荡|"
    r"上涨|下跌|涨幅|跌幅|提涨|提降|上方|下方|支撑|承压|压制|托底|估值|涨跌|波动率|"
    r"做多|做空|买入|卖出|开仓|平仓|止损|止盈|滚动|套保|套利|布局|多配|空配"
)
_SCOPE_BLOCKED = re.compile(
    r"若|如果|一旦|假如|除非|前提|取决于|转述|援引|报道|表示|指出|披露|调查显示|"
    r"据.{0,18}(?:称|显示|预期|预计|判断)|市场(?:普遍)?(?:预期|预计|观点)|[“”「」]|"
    r"免责声明|仅供参考|策略|建议"
)
_FRAME = (
    r"当前|近期|目前|短期内|短期|中期|长期|中长期|后续|后期|未来|当下|"
    r"今[年月]|本[周月]|上[周月]|下[周月]|此前|节前|节后|[一二三四]季度|"
    r"[0-9]{1,2}月(?:份)?|国内|海外|全国|全球|国内外|中国|美国|巴西|印尼|"
    r"下游|上游|终端|表观|社会|商业|港口|主流|工厂|油厂|产区|国内油厂|企业|"
    r"主产区|行业|产业链|原料端|成品端|海外市场|整体|季节性|边际|样本|周度|月度|年度|总"
)
_MODAL = r"预计将|预期将|或将|仍将|将会|还有|有望|可能|或有|有|预计|预期|仍|或|将|会"
_DETAIL = (
    r"维持|延续|持续|继续|依然|仍然|尚|进一步|逐步|快速|缓慢|小幅|小量|大幅|明显|"
    r"显著|略有|有所|同比|环比|已经|保持|再度|出现|呈现|处于|进入|趋于|较为|偏"
)
# Partition complete carriers by the quantity they name. Predicates are bound
# to a carrier head, so an unaffiliated '回升' may never silently refer to price.
_CARRIERS = {
    "supply": r"供应(?:端|量|压力|前景)?|供给(?:端|量|压力)?|产量|产能|排产(?:量)?|开工(?:率)?|到港(?:量)?|发运(?:量)?|进口量|出口量",
    "demand": r"消费(?:量|需求)?|需求(?:端|量|预期)?|订单(?:量)?|采购(?:量)?|表需",
    "balance": r"基本面|供需(?:格局|平衡|关系|矛盾|面)?",
    "inventory": r"库存(?:量|压力)?|仓单(?:量)?|港库|社库|厂库",
    "cost_profit": r"生产成本|成本(?:端)?|加工费|冶炼费|利润|盈利(?:空间)?|亏损(?:幅度)?",
}
_MOVEMENTS = {
    "up": r"增加|增长|增多|回升|上升|提高|提升|抬升|上行|扩大|扩张|攀升|补库|累库|累积|累增|积累|微增",
    "down": r"减少|下降|下滑|回落|下行|降低|收缩|收窄|压缩|缩小|去化|去库|萎缩",
    "stronger": r"复苏|改善|好转|恢复|提振|转强|走强|宽松|充足|宽裕|偏宽松|过剩|供大于求|供强需弱|缓解|松动",
    "weaker": r"疲软|疲弱|走弱|转弱|走差|转差|弱化|偏弱|不振|低迷|乏力|不足|走低|放缓",
    "tight": r"偏紧|紧张|紧平衡|紧缺|短缺",
    "steady": r"持稳|持平|稳定|平稳|不变|中性|弱平衡|双弱|两弱|难改|未改",
    "high": r"高企|高位|较高|偏高|居高",
    "low": r"低位|偏低|较低|低迷",
    "season": r"淡季|旺季",
}
_PRE = r"^(?:(?:但|而|且|同时|此外|另外|其中|并且|以及|并)(?=.{3,}))?"
_LABEL = r"^(?:展望|供应端|供给端|需求端|库存端|成本端|基本面|整体来看|短期来看|主要逻辑|核心观点)[:：]"


@lru_cache(maxsize=512)
def _clauses(target):
    owner = rf"(?:{_owner_pattern(target)})(?:[:：]|的)?" if target else r"(?!)"
    frame = rf"(?:(?:{_FRAME}|{_MODAL})){{0,4}}"
    moves = "|".join(rf"(?P<{group}>{terms})" for group, terms in _MOVEMENTS.items())
    head = rf"{frame}(?P<owner>{owner})?{frame}"
    metric = "|".join(rf"(?P<{group}>{terms})" for group, terms in _CARRIERS.items())
    suffix = r"(?:预期|趋势|态势|格局|状态|水平)?"
    return re.compile(rf"{head}(?:{metric}){frame}(?:(?:{_DETAIL})){{0,4}}(?:{moves}){suffix}")


def _metrics(text, target):
    if not text or _MARKET.search(text) or _SCOPE_BLOCKED.search(text):
        return None
    label = re.match(rf"^(?:{_owner_pattern(target)})[:：]", text) if target else None
    named = bool(label)
    if label:
        text = text[label.end():]
    parsed = []
    sections = re.split(_CLAUSE, text.rstrip("。！？!?；;"))
    if len(sections) > 10:
        return None
    for clause in sections:
        clause = re.sub(_PRE, "", clause, count=1)
        clause = re.sub(_LABEL, "", clause, count=1)
        if not 3 <= len(clause) <= 112:
            return None
        if match := _clauses(target).fullmatch(clause):
            named |= bool(match["owner"])
            parsed.append((
                next(kind for kind in _CARRIERS if match[kind]),
                next(kind for kind in _MOVEMENTS if match[kind]),
            ))
            continue
        # Reuse existing complete metric grammar for decimal amounts, modal
        # placement, and named inventory verbs without an explicit stock noun.
        readings = set()
        for topic in ("supply", "demand", "inventory", "cost_profit"):
            for structure in _parse(clause, topic, target, implicit=True):
                if not structure.condition and not structure.premise:
                    readings.add((topic, structure.direction, structure.owner))
        alternatives = {(topic, direction) for topic, direction, _ in readings}
        if len(alternatives) != 1:
            return None
        topic, direction = next(iter(alternatives))
        named |= any(bool(owner) for _, _, owner in readings)
        parsed.append((topic, {"loose_or_build": "up", "tight_or_draw": "down", "flat": "steady"}.get(direction, direction)))
    return parsed, named


def eligible(row):
    return (
        row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
    )


def surface(row):
    if (
        not eligible(row)
        or row.get("topic_slot") not in _TOPICS or row.get("stance_type") != "fundamental_driver"
        or row.get("assertion_role") != "forecast_or_view" or row.get("attribution_kind") != "author"
        or row.get("condition_text") or row.get("strategy_action") not in {None, "none"}
        or row.get("price_direction") not in {"up", "down", "flat", "range"}
        or any(row.get(key) for key in ("contract", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg"))
    ):
        return "unsupported_row", None
    evidence = row.get("evidence") or {}
    if evidence.get("source_kind") not in _NATIVE or not evidence.get("bboxes"):
        return "non_native_source", None
    quote, statement = (_text(row.get(key)) for key in ("quote", "statement"))
    if not 8 <= len(quote) <= 280 or not 6 <= len(statement) <= 280:
        return "length_outside_proof", None
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return "unknown_product", None
    if _MARKET.search(quote + statement) or _SCOPE_BLOCKED.search(quote + statement):
        return "market_or_scope_ambiguity", None
    original, stated = _metrics(quote, target), _metrics(statement, target)
    if not original or not stated:
        return "unproved_physical_clause", None
    # Require the same physical head/state sequence. This is proof for clearing
    # traded price only. Differences in quantities, time or certainty remain pending.
    if original[0] != stated[0]:
        return "different_physical_predicates", None
    scopes = set(detect_page_products({"text": quote + "。" + statement}))
    if scopes - {target}:
        return "mixed_products", None
    same = quote.rstrip("。") == statement.rstrip("。")
    return "surface_passed", {
        "metrics": [{"carrier": carrier, "state_class": state} for carrier, state in original[0]], "wording": "verbatim" if same else "paired_physical_predicates",
        "quote_names_product": original[1], "statement_names_product": stated[1],
    }


def _allowed_scope_prefix(prefix, row, *, include_quote=""):
    target = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    owned = re.compile(rf"^(?:{_owner_pattern(target)})[:：]")
    section = re.compile(r"^(?:供应端|供给端|需求端|库存端|成本端|基本面|主要逻辑)[:：]")
    if include_quote:
        return bool(owned.match(prefix + include_quote) or section.match(prefix + include_quote))
    return bool(owned.fullmatch(prefix) or section.fullmatch(prefix))



def _bound_prose(row, page, report_products, physical, *, supported_quote=None, check_neighbors=False,
                 scoped_clause=None, neighbor_scope=None):
    evidence = row["evidence"]
    archived = _proof(row, page, evidence)
    if not archived or archived["source_kind"] != evidence["source_kind"]:
        return "original_binding_unproved", None
    if _text(archived.get("matched_text")) != _text(evidence.get("matched_text")):
        return "original_context_changed", None
    source = _text(archived["matched_text"])
    quote = _text(row["quote"])
    if source.count(quote) != 1:
        return "bound_quote_ambiguous", None
    before, _, after = source.partition(quote)
    left = re.split(_SENTENCE, before)
    right = re.split(_SENTENCE, after)
    macro = left[-1]
    last = "" if re.search(_SENTENCE + "$", quote) else right[0]
    target = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    constructed = macro + quote + last
    complete = (not macro or _allowed_scope_prefix(macro, row)) and not last
    wholly_physical = bool(not complete and _metrics(constructed, target))
    clause_context = scoped_clause(macro, last, right, quote) if scoped_clause and not complete else None
    if clause_context is not None:
        context = clause_context
    elif not complete and not wholly_physical:
        # Layout-only boundaries must be explicit typed prose or a named product
        # row. A clipped text sentence or adjacent rating cannot supply a field.
        lines = archived["matched_text"].splitlines()
        matches = [(n, _text(line)) for n, line in enumerate(lines) if quote in _text(line)]
        if len(matches) != 1:
            return "quote_scope_incomplete", None
        index, line = matches[0]
        prefix, _, suffix = line.partition(quote)
        if (suffix.strip("。；;") or not _allowed_scope_prefix(prefix, row, include_quote=quote)
                or any(re.match(r"^(?:但|不过|若|如果|仍将|预计|盘面|价格|策略|建议)", _text(lines[n]))
                       for n in range(max(0, index - 1), min(len(lines), index + 2)) if n != index)):
            return "quote_scope_incomplete", None
        context = line
    else:
        # The immediate prose neighborhood still vetoes a market conclusion,
        # citation, condition, or strategy across a sentence delimiter.
        preceding = left[-2] if len(left) > 1 else ""
        following = right[0] if re.search(_SENTENCE + "$", quote) else (right[1] if len(right) > 1 else "")
        context = "。".join((preceding, constructed, following))
    guarded_context = context.replace(quote, supported_quote, 1) if supported_quote is not None else context
    if _MARKET.search(guarded_context) or _SCOPE_BLOCKED.search(context):
        return "neighboring_market_or_source_scope", None
    # A table can put a price rating in another cell on the same row.
    if page.get("inline_view_tables") and not page.get("tables"):
        return "table_context_unavailable", None
    for bbox in archived["bboxes"]:
        for table in page.get("tables", []):
            box = table.get("bbox")
            if box and min(box[3], bbox[3]) > max(box[1], bbox[1]) and (
                min(box[2], bbox[2]) > max(box[0], bbox[0]) or 0 <= bbox[0] - box[2] <= .05
            ):
                return "table_or_rating_context", None
    if physical.rotation or _text(physical.get_text()).count(quote) != 1:
        return "physical_page_quote_ambiguous", None
    width, height = physical.rect.width, physical.rect.height
    textboxes = [
        physical.get_textbox((x0 * width - .35, y0 * height - .35, x1 * width + .35, y1 * height + .35))
        for x0, y0, x1, y1 in archived["bboxes"]
    ]
    if _text("".join(textboxes)) != source:
        return "physical_block_context_changed", None
    canonical = PRODUCT_SYNONYMS.get(row["target_product"], row["target_product"])
    context_products = set(detect_page_products({"text": context}))
    if context_products - {canonical}:
        return "mixed_products_in_bound_context", None
    if not context_products and set(report_products or ()) != {canonical}:
        return "unproved_product_scope", None
    result = {"original": archived, "checked_context": context}
    if clause_context is not None:
        result["complete_quote_clause"] = {"prefix": macro, "following_sentence": right[0] if right else ""}
    if check_neighbors:
        neighbors = _close_native_neighbors(page, archived)
        separate = {}
        for block in neighbors:
            x0, y0, x1, y1 = block["bbox"]
            actual = _text(physical.get_textbox((x0 * width - .35, y0 * height - .35,
                                                x1 * width + .35, y1 * height + .35)))
            if actual != _text(block["text"]):
                return "physical_neighbor_context_changed", None
            if (_MARKET.search(actual) or _SCOPE_BLOCKED.search(actual)
                    or set(detect_page_products({"text": actual})) - {canonical}):
                boundary = neighbor_scope(actual, block, archived) if neighbor_scope else None
                if not boundary:
                    return "neighboring_market_or_source_scope", None
                separate[block["id"]] = boundary
        result["neighbor_blocks"] = [{"block_id": block["id"], "bbox": block["bbox"], "text": block["text"]}
                                     for block in neighbors]
        if separate:
            result["separate_neighbor_scopes"] = separate
    return "bound", result


def _close_native_neighbors(page, archived):
    blocks = [block for block in page.get("blocks", ()) if block.get("bbox") and block.get("text")]
    bound = set(archived["block_ids"])
    neighbors = []
    for block in blocks:
        if block["id"] in bound:
            continue
        x0, y0, x1, y1 = block["bbox"]
        for left, top, right, bottom in archived["bboxes"]:
            overlap = min(right, x1) - max(left, x0)
            gap = max(top - y1, y0 - bottom, 0)
            if gap <= .025 and overlap >= .55 * min(right - left, x1 - x0):
                neighbors.append(block)
                break
    return neighbors


def analyze(row, page, report_products, physical):
    state, semantic = surface(row)
    if semantic is None:
        return state, None
    state, evidence = _bound_prose(row, page, report_products, physical)
    if evidence is None:
        return state, None
    return "partial_correction", {
        "rule_version": VERSION,
        "status": "partial_correction",
        "changes": {"price_direction": {"from": row["price_direction"], "to": None}},
        "original_diagnostics": row["diagnostics"],
        "original_review_reason": row.get("review_reason"),
        "remaining_checks": ["price_implication", "metric_direction", "horizon", "assertion_role", "attribution", "coverage"],
        "surface": semantic,
        "binding": evidence,
    }


def correct(row, proof):
    return {
        **row, "price_direction": None, "diagnostics": [PENDING],
        "review_reason": "physical_predicate_price_field_corrected_awaiting_semantic_review",
        "code_repairs": [*(row.get("code_repairs") or ()), proof],
    }


def reconcile_initial_views(rows, pages, pdf, digest, options):
    candidates = {row["item_id"] for row in rows if row["page_number"] in pages and surface(row)[1]}
    if not candidates:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Physical-view source PDF checksum differs")
    result = []
    with PYMUPDF_LOCK, pymupdf.open(path) as source:
        for row in rows:
            number = row["page_number"]
            if row["item_id"] in candidates and 1 <= number <= len(source):
                _, proof = analyze(row, pages[number], options.get("report_products"), source[number - 1])
                if proof:
                    result.append(correct(row, proof))
                    continue
            result.append(row)
    return result
