"""Recover complete, neutral risk lists under an independently bound product heading."""

import re

from .historical_driver_fields import retained_driver_fields
from .historical_view_fields import _proof, _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products

VERSION = "historical-risk-watch-v2"
GUARD_VERSION = "page-field-evidence-v9"
RULE = "product_scoped_neutral_risk_list"
TARGET_CONFLICT = "target_product_conflicts_with_bound_block"
NON_PRICE_DIRECTION = "non_price_topic_cannot_assert_price_direction"
_DIAGNOSTICS = {TARGET_CONFLICT, NON_PRICE_DIRECTION, "price_implication_contradicts_price_direction"}
_BULLET = r"[◆◼▪➢✓⚫●•\-\ue000-\uf8ff]*"
_LIST = re.compile(rf"{_BULLET}(?:关注风险点|风险关注|风险提示|风险点)[:：](?P<body>.+)")
_TOC = re.compile(r"目录|CONTENTS|[⋯…]{2,}|\.{3,}")
_SIGNAL = re.compile(
    r"上行|下行|上行风险|下行风险|向上|向下|看涨|看跌|看多|看空|利空|利多|"
    r"做多|做空|止损|止盈|突破|见顶|探底|承压|提供支撑|形成支撑|压制|建议|操作|"
    r"预计|有望|可能|或将|或有|行情|盘面|合约|偏强|偏弱|强势|弱势|中枢|高位运行|低位运行|元[/／每]吨|反弹|回调|震荡|"
    r"(?:价|报价)[^、，,；;。]{0,6}(?:涨|跌|高|低|回落|走弱|走强)|"
    r"涨价|跌价|报道称|报告称|表示|认为|援引|据悉|资料来源|数据来源|[“”「」]"
)
_RISK_NOUN = re.compile(
    r"政策|消息|产|库存|存栏|需求|供给|供应|消费|天气|利润|价格|开工|检修|地缘|"
    r"局势|进度|出口|进口|宏观|交割|订单|节奏|投放|成本|扰动|变化|变动|波动|"
    r"冲突|通关|发运|到港|拍卖|环保|贸易|运力|替代|监管|资金|利率"
)
_SECTION = re.compile(r"观点[:：](?P<product>.+)|(?:观点[-—]|主要观点[-—])(?P<vertical>.+)")
_COLON = re.compile(r"(?P<product>[^:：]{1,16})[:：](?P<subtitle>[^:：]{1,48})")
_REPORT_EXTRAS = re.compile(r"^(?:本报告非|请务必阅读|敬请参阅|资料来源|数据来源)")


_HORIZONS = {
    "今日": "daily", "当日": "daily", "日内": "daily",
    "本周": "short_term", "下周": "short_term", "未来一周": "short_term",
    "短期": "short_term", "短期内": "short_term", "中期": "medium_term",
    "长期": "long_term", "长期内": "long_term",
}
_TIME_WORDS = re.compile("|".join(sorted(_HORIZONS, key=lambda term: (-len(term), term))))


def _retained_fields(row, quote, target):
    listed = _LIST.fullmatch(quote)["body"]
    retained = retained_driver_fields(row, listed)
    subject = _text(row.get("subject"))
    if set(detect_page_products({"text": subject})) - {target}:
        retained["subject"] = "风险因素"
    return retained


def _canonical(surface):
    canonical = PRODUCT_SYNONYMS.get(surface, surface)
    return canonical if canonical in PRODUCT_CATALOG else None


def _header(block):
    lines = [_text(line) for line in block["text"].splitlines() if _text(line)]
    combined = "".join(lines)
    if _TOC.search(combined):
        return None
    direct = _SECTION.fullmatch(combined)
    if direct:
        return _canonical(direct["product"] or direct["vertical"])
    if len(lines) > 1 and not (len(lines) == 2 and re.fullmatch(r"\d{1,2}", lines[1])):
        return None
    title = _COLON.fullmatch(lines[0]) if lines else None
    if title:
        return _canonical(title["product"])
    return _canonical(lines[0]) if lines else None


def _overlap(left, right):
    return min(left[2], right[2]) - max(left[0], right[0])


def _ownership(page, block, target):
    risk = block["bbox"]
    blocks = [b for b in page.get("blocks", []) if b.get("bbox") and _text(b.get("text"))]
    if any(re.fullmatch(r"目[录錄]|CONTENTS", _text(b["text"])) for b in blocks):
        return None
    preceding = []
    for candidate in blocks:
        box = candidate["bbox"]
        if box[3] > risk[1]:
            continue
        supporting = []
        if _overlap(box, risk) <= 0:
            # Three-column outlook tables put the risk prose in their detail column.
            if not re.fullmatch(r"观点[:：].+", _text(candidate["text"])):
                continue
            table_headers = [
                b for b in blocks
                if _text(b["text"]) == "观点定性详情"
                and box[3] <= b["bbox"][1] <= b["bbox"][3] <= risk[1]
                and risk[1] - b["bbox"][3] <= 0.08
                and abs(b["bbox"][0] - box[0]) <= 0.05
                and _overlap(b["bbox"], risk) >= 0.15
            ]
            if len(table_headers) != 1:
                continue
            supporting = table_headers
        product = _header(candidate)
        # A shallow first-row title is distinct from body references to a driver.
        if product and box[1] <= 0.22 and box[3] - box[1] >= 0.025:
            preceding.append(([candidate, *supporting], product))
    vertical = []
    for candidate in blocks:
        box = candidate["bbox"]
        label = _text(candidate["text"])
        if not re.fullmatch(r"[-—][^:：]+", label) or _canonical(label[1:]) != target:
            continue
        if not (0 <= risk[0] - box[2] <= 0.08 and box[2] - box[0] < 0.07
                and 0 <= risk[1] - box[3] <= 0.08 and box[3] - box[1] >= 0.14):
            continue
        top = [
            b for b in blocks if _text(b["text"]) == "观点"
            and 0 <= box[1] - b["bbox"][3] <= 0.02 and _overlap(box, b["bbox"]) >= 0.02
        ]
        subjects = [
            b for b in blocks if b["bbox"][1] < box[1]
            and abs(b["bbox"][0] - risk[0]) <= 0.025
            and _text(b["text"]).lstrip("➢✓◆").startswith(f"目前{target}交易的主要逻辑")
        ]
        if len(top) == len(subjects) == 1:
            vertical.append([top[0], candidate, subjects[0]])
    if len(preceding) == 1 and preceding[0][1] == target and not vertical:
        headings = preceding[0][0]
    elif not preceding and len(vertical) == 1:
        headings = vertical[0]
    else:
        return None
    earliest = min(b["bbox"][1] for b in headings)
    heading_ids = {b["id"] for b in headings}
    for other in blocks:
        if other["id"] in heading_ids or other["id"] == block["id"]:
            continue
        box = other["bbox"]
        if not earliest <= box[1] <= risk[3] or _overlap(box, risk) <= 0:
            continue
        # Even a smaller intervening heading can switch the subject.
        if _header(other) not in {None, target}:
            return None
        if _TOC.search(_text(other["text"])):
            return None
    return {
        "target_product": target,
        "heading_block_ids": [b["id"] for b in headings],
        "heading_bboxes": [b["bbox"] for b in headings],
        "heading_texts": [b["text"] for b in headings],
        "risk_block_id": block["id"],
        "risk_bbox": risk,
    }


def _risk_list(quote, block):
    lines = block["text"].splitlines()
    starts = [i for i, line in enumerate(lines) if _LIST.fullmatch(_text(line))]
    if len(starts) != 1:
        return False
    start, = starts
    if start and re.search(r"来源|据|表示|报道|转述|认为|报告称|研报称|[“”「」]", _text(lines[start - 1])):
        return False
    full = _text("\n".join(lines[start:])).rstrip("。")
    previous = _text(lines[start - 1]) if start else ""
    with_bullet = previous + full if previous and re.fullmatch(_BULLET, previous) else full
    if quote not in {full, with_bullet, re.sub(rf"^{_BULLET}", "", full)}:
        return False
    body = _LIST.fullmatch(quote)["body"]
    if _SIGNAL.search(body) or re.search(r"[:：！？!?]", body):
        return False
    body = re.sub(r"(?:^|(?<=[；;。]))\d+[.、]", "", body)
    items = re.split(r"[、，,；;。]", body)
    return bool(items) and all(item and _RISK_NOUN.search(item) for item in items)


def scope_proof(row, evidence, page):
    """Reprove product and complete list from the same page the projector bound."""
    if (
        not evidence or evidence.get("page_number") != page.get("page_number")
        or row.get("stance_type") != "risk_watch" or row.get("topic_slot") != "risk"
        or row.get("assertion_role") not in {"risk_factor", "monitoring"}
        or row.get("attribution_kind") != "author" or row.get("attribution_name")
        or row.get("strategy_action") not in {None, "none"}
        or row.get("price_level") not in {None, "unknown"}
        or row.get("horizon_start") or row.get("horizon_end")
        or any(row.get(k) is not None for k in ("contract", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg"))
        or row.get("page_number") != page.get("page_number")
    ):
        return None
    target = _canonical(row.get("target_product"))
    quote = _text(row.get("quote")).rstrip("。")
    if not target or not _LIST.fullmatch(quote):
        return None
    condition = _text(row.get("condition_text"))
    horizon = _text(row.get("horizon_text"))
    if condition and condition not in quote:
        return None
    if horizon:
        if not row.get("horizon_bucket") or _HORIZONS.get(horizon) != row.get("horizon_bucket"):
            return None
        if set(_TIME_WORDS.findall(_LIST.fullmatch(quote)["body"])) != {horizon}:
            return None
    elif row.get("horizon_bucket") not in {None, "unspecified"}:
        return None
    proof = _proof(row, page, evidence)
    if (
        not proof or proof["source_kind"] != "native_block" or len(proof["block_ids"]) != 1
        or evidence.get("source_kind") != proof["source_kind"]
        or _text(evidence.get("matched_text")) != _text(proof.get("matched_text"))
    ):
        return None
    block_id, = proof["block_ids"]
    block = next((b for b in page.get("blocks", []) if b["id"] == block_id), None)
    if block is None or not _risk_list(quote, block):
        return None
    # A close unlabelled following body block could continue an unpunctuated list.
    box = block["bbox"]
    if not _text(block["text"]).endswith("。") and any(
        b.get("bbox") and 0 <= b["bbox"][1] - box[3] <= 0.035
        and _overlap(b["bbox"], box) > 0 and _text(b.get("text"))
        and not _REPORT_EXTRAS.match(_text(b["text"]))
        for b in page.get("blocks", []) if b["id"] != block_id
    ):
        return None
    ownership = _ownership(page, block, target)
    return (proof, ownership) if ownership else None


def decision(row, evidence, page, pages):
    diagnostics = set(row.get("diagnostics") or ())
    if (
        row.get("review_status") != "needs_code_repair" or not diagnostics
        or diagnostics - _DIAGNOSTICS or not diagnostics & {TARGET_CONFLICT, NON_PRICE_DIRECTION}
        or (pages is not None and pages.get(page.get("page_number")) != page)
    ):
        return None
    source = scope_proof(row, evidence, page)
    if not source:
        return None
    proof, ownership = source
    fields = {
        "statement": row["quote"], "direction": "unknown", "metric_direction": "unknown",
        "price_direction": None, "price_implication": "unknown",
        **_retained_fields(row, _text(row["quote"]).rstrip("。"), ownership["target_product"]),
    }
    return {"fields": fields, "evidence": proof, "rule": RULE, "rule_version": VERSION, "source_proof": ownership}



def projector_risk_ownership(row, evidence, page, *, version):
    """Authorize the product-scope exception only for the versioned historical projection."""
    if version != GUARD_VERSION or not evidence:
        return None
    if (
        not row.get("quote") or row.get("statement") != row["quote"]
        or row.get("direction") != "unknown" or row.get("metric_direction") != "unknown"
        or row.get("price_direction") is not None or row.get("price_implication") != "unknown"
    ):
        return None
    pinned = {**row, "page_number": row.get("page_number", page.get("page_number"))}
    source = scope_proof(pinned, evidence, page)
    if not source:
        return None
    ownership = source[1]
    fields = _retained_fields(pinned, _text(row["quote"]).rstrip("。"), ownership["target_product"])
    return ownership if all(row.get(key) == value for key, value in fields.items()) else None
