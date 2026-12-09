"""Recover one numbered fundamental driver in paired product outlook sections."""

import re

from .historical_driver_fields import retained_driver_fields
from .historical_driver_price_claims import _PERIODS
from .historical_view_fields import _proof, _text
from .view_driver_cells import _ROW_TARGETS

VERSION = "historical-paired-driver-sections-v2"
_DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_HEADER = re.compile(r"(?P<owner>.+?)(?P<rating>利多|利空)[:：]")
_BOUNDARY = re.compile(r"(?P<owner>.+?)(?:当前主要逻辑|主要逻辑|主要风险点)[:：]")
_ITEM = re.compile(r"(?P<ordinal>[1-9]\d?)[.．、](?P<body>.+?[。；;])")
_RATINGS = {"利多": ("bullish", "up"), "利空": ("bearish", "down")}
_CITATION = re.compile(r"据|援引|称|表示|认为|报告显示|研报|引用|[“”「」]")
_SUBJECTS = {
    "demand": ("需求", "消费"),
    "supply": ("供应", "供给", "产量"),
    "inventory": ("库存", "港口库存", "社会库存"),
    "cost_profit": ("成本", "进口成本", "利润"),
}
_UP = frozenset(("回升", "增加", "增长", "改善", "回暖"))
_DOWN = frozenset(("回落", "减少", "下降", "走弱", "疲软"))
_CHANGES = "|".join(sorted(_UP | _DOWN | {"增产", "减产"}))


_BYLINE = re.compile(
    r"(?:(?P<desk>[\u4e00-\u9fff]{2,18}(?:咨询部|研究部|研究所|研究中心))"
    r"|(?:分析师|研究员|作者|撰写人))[:：](?P<name>[\u4e00-\u9fff]{2,4})"
)
_CREDENTIALS = re.compile(
    r"(?:期货)?从业资格(?:证号|号)[:：]F[0-9]{6,9}"
    r"(?:投资咨询|交易咨询)资格(?:证号|号)[:：]Z[0-9]{6,9}"
)
_CITED_SIGNATURE = re.compile(r"^(?:据|援引|转引|引用|转载|来源|资料来源|数据来源|综合)")
_COVER_TITLE = re.compile(r"早报|日报|周报|月报|年报|专题报告|策略报告|研究报告")


def _byline_proof(name, page, pages):
    named = _text(name).replace("：", ":")
    if not named:
        return {}
    if named.lower() == "unknown":
        return None
    cover = (pages or {}).get(1)
    candidate_pages = [page]
    if cover and cover.get("page_number") == 1 and page.get("page_number") != 1:
        candidate_pages.append(cover)
    signatures = []
    for signing_page in candidate_pages:
        blocks = [b for b in signing_page.get("blocks", []) if b.get("bbox") and _text(b.get("text"))]
        for signature in blocks:
            text = _text(signature["text"])
            parsed = _BYLINE.fullmatch(text)
            if not parsed or _CITED_SIGNATURE.match(text):
                continue
            box = signature["bbox"]
            if signing_page is not page and not any(
                title["bbox"][3] <= box[1] and _COVER_TITLE.search(_text(title["text"])) for title in blocks
            ):
                continue
            credentials = [
                b for b in blocks
                if 0 <= b["bbox"][1] - box[3] <= 0.035
                and abs(b["bbox"][0] - box[0]) <= 0.035
                and _CREDENTIALS.fullmatch(_text(b["text"]))
            ]
            if len(credentials) != 1:
                continue
            desk, analyst = parsed["desk"], parsed["name"]
            accepted = {analyst, desk, f"{desk}:{analyst}"} if desk else {analyst}
            signatures.append((named in accepted, {
                "page_number": signing_page["page_number"],
                "signature_block_id": signature["id"],
                "signature_bbox": box,
                "credential_block_id": credentials[0]["id"],
                "credential_bbox": credentials[0]["bbox"],
            }))
    if not signatures or not all(matches for matches, _ in signatures):
        return None
    return signatures[0][1]


def _product(text):
    return _ROW_TARGETS.get(text.casefold())


def _in_column(left, right):
    return abs(left["bbox"][0] - right["bbox"][0]) <= 0.018


def _list_items(blocks):
    items = []
    for position, block in enumerate(blocks, 1):
        item = _ITEM.fullmatch(_text(block["text"]))
        if not item or int(item["ordinal"]) != position:
            return None
        items.append((block, item["body"]))
    return items


def _pair(page, owner, bound_id):
    blocks = [b for b in page.get("blocks", []) if b.get("bbox") and _text(b.get("text"))]
    bound = next((b for b in blocks if b["id"] == bound_id), None)
    if not bound or any(re.fullmatch(r"目[录錄]|CONTENTS", _text(b["text"])) for b in blocks):
        return None
    lane = sorted((b for b in blocks if _in_column(b, bound)), key=lambda b: b["bbox"][1])
    headings = [
        (index, parsed)
        for index, b in enumerate(lane)
        if (parsed := _HEADER.fullmatch(_text(b["text"])))
    ]
    if len(headings) != 2:
        return None
    (first, first_label), (second, second_label) = headings
    if first_label["rating"] == second_label["rating"] or {
        _product(first_label["owner"]), _product(second_label["owner"]),
    } != {owner}:
        return None
    boundary = next((
        index for index in range(second + 1, len(lane))
        if (end := _BOUNDARY.fullmatch(_text(lane[index]["text"]))) and _product(end["owner"]) == owner
    ), None)
    if boundary is None:
        return None
    section = lane[first:boundary + 1]
    if any(not 0 <= b["bbox"][1] - a["bbox"][3] <= 0.065 for a, b in zip(section, section[1:])):
        return None
    if any(not _in_column(lane[first], b) for b in section):
        return None
    listed = (_list_items(lane[first + 1:second]), _list_items(lane[second + 1:boundary]))
    if not all(listed):
        return None
    for (heading, parsed), entries in zip(headings, listed):
        for ordinal, (b, body) in enumerate(entries, 1):
            if b == bound:
                return body, parsed["rating"], {
                    "target_product": owner,
                    "heading_block_ids": [lane[first]["id"], lane[second]["id"]],
                    "heading_bboxes": [lane[first]["bbox"], lane[second]["bbox"]],
                    "rated_heading_block_id": lane[heading]["id"],
                    "boundary_block_id": lane[boundary]["id"],
                    "boundary_bbox": lane[boundary]["bbox"],
                    "numbered_block_ids": [[item["id"] for item, _ in side] for side in listed],
                    "ordinal": ordinal,
                    "factor_block_id": b["id"],
                }
    return None


def _read(body, target, topic, implication, condition, period):
    if _CITATION.search(body):
        return None
    if condition:
        if not re.match(r"若|如果|一旦", condition) or not body.startswith((condition + "，", condition + ",")):
            return None
        body = body[len(condition) + 1:]
    elif re.search(r"若|如果|一旦|除非|但|不过", body):
        return None
    names = "|".join(re.escape(name) for name, product in _ROW_TARGETS.items() if product == target)
    possible_period = re.escape(period) if period else ""
    subjects = "|".join(_SUBJECTS[topic])
    direct_change = r"|(?P<production>增产|减产)" if topic == "supply" else ""
    change_required = "?" if topic == "cost_profit" else ""
    driver = re.fullmatch(
        rf"(?P<period>{possible_period})(?P<area>新季国产|国产|国内|进口|全球|海外)?"
        rf"(?P<owner>{names})(?:(?P<metric>{subjects})(?P<change>{_CHANGES}){change_required}{direct_change})"
        rf"(?P<expectation>预期)?"
        rf"(?P<effect>支撑|提振|压制|拖累)(?:国内|全球|海外)?(?P<asset>{names})"
        rf"(?P<market>盘面底部|价格预期|期货价格|现货价格|价格|期价|盘面)[。；;]",
        body, re.IGNORECASE,
    )
    if not driver:
        return None
    effect = "bullish" if driver["effect"] in {"支撑", "提振"} else "bearish"
    if effect != implication or driver["market"] == "盘面底部" and implication != "bullish":
        return None
    production = driver.groupdict().get("production")
    change = production or driver["change"]
    direction = "up" if change in _UP | {"增产"} else "down" if change in _DOWN | {"减产"} else "unknown"
    metric = "产量" if production else driver["metric"]
    return metric, direction


def decision(row, evidence, page, pages):
    if (
        not evidence or row.get("review_status") != "needs_code_repair" or row.get("diagnostics") != [_DIAGNOSTIC]
        or row.get("stance_type") != "fundamental_driver" or row.get("topic_slot") not in _SUBJECTS
        or row.get("assertion_role") != "forecast_or_view" or row.get("attribution_kind") != "author"
        or row.get("price_level") not in {None, "unknown"} or row.get("strategy_action") not in {None, "none"}
        or any(row.get(k) is not None for k in (
            "contract", "horizon_start", "horizon_end", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg",
        ))
        or row.get("page_number") != page.get("page_number")
        or (pages is not None and pages.get(page.get("page_number")) != page)
    ):
        return None
    byline = _byline_proof(row.get("attribution_name"), page, pages)
    if byline is None:
        return None
    target = _product(_text(row.get("target_product")))
    period = _text(row.get("horizon_text"))
    if not target or row.get("horizon_bucket") != _PERIODS.get(period):
        return None
    proof = _proof(row, page, evidence)
    if not proof or proof["source_kind"] != "native_block" or len(proof["block_ids"]) != 1:
        return None
    paired = _pair(page, target, proof["block_ids"][0])
    if not paired:
        return None
    body, rating, scope = paired
    quote = _text(row.get("quote"))
    if quote not in {body, _text(proof["matched_text"])}:
        return None
    implication, price_side = _RATINGS[rating]
    condition = _text(row.get("condition_text"))
    parsed = _read(body, target, row["topic_slot"], implication, condition, period)
    if not parsed:
        return None
    metric, direction = parsed
    if (
        row.get("price_direction") != price_side
        or row.get("price_implication") not in {implication, "unknown"}
        or row.get("metric_direction") not in {direction, "unknown", price_side}
        or row.get("direction") not in {direction, "unknown", price_side}
    ):
        return None
    subject = _text(row.get("subject"))
    if not subject or _product(subject) != target and not (metric in subject and subject in body):
        return None
    printed = re.match(r"\s*[1-9]\d?[.．、]\s*(.+)\Z", proof["matched_text"], flags=re.DOTALL)
    if not printed or _text(printed[1]) != body:
        return None
    return {
        "fields": {
            "statement": printed[1], "direction": direction, "metric_direction": direction,
            "price_direction": None, "price_implication": implication,
            **retained_driver_fields(row, body, assessment=body[len(condition) + 1:] if condition else body),
        },
        "evidence": proof,
        "rule": "numbered_driver_under_paired_product_ratings",
        "rule_version": VERSION,
        "source_proof": {**scope, "rating": rating, "metric": metric, **({"byline": byline} if byline else {})},
    }
