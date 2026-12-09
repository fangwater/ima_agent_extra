"""Conservative, source-bound triage of an invalid direction on a physical view.

The result is a field correction proposal, never an admission decision. A
separate complete projection and semantic review must resolve other fields.
"""
from __future__ import annotations

import re

from .cached_view_evidence import bind_unique_cached_view_quote
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import bind_quote_to_page, compact_text, detect_page_products

VERSION = "non-price-backlog-triage-v2"
DIAGNOSTIC = "non_price_topic_cannot_assert_price_direction"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_PRICE = re.compile(
    r"价|月差|盘面|行情|合约|期货|现货|交易|走势|涨|跌|反弹|回调|看多|看空|利多|利空|"
    r"偏多|偏空|承压|压制|支撑|托底|做多|做空|多头|空头|上行空间|下行空间|"
    r"表现最强|表现最弱|强势|弱势|趋强|趋弱|估值|C结构|风险偏好|产业矛盾|"
    r"基本面最好的阶段|格局变差"
)
_ROLE_OR_CONDITION = re.compile(
    r"若|如果|一旦|假如|除非|前提|取决于|据|援引|报道称|调查显示|"
    r"(?:机构|公司|市场|分析师|交易员|贸易商).{0,12}(?:预计|预期|认为|表示|称)|"
    r"目录|免责声明|仅供参考|[“”「」]"
)
_PHYSICAL = re.compile(
    r"供需|供应|供给|需求|产量|产能|出栏|到港|发运|库存|仓单|累库|去库|"
    r"消费|开工|成本|利润|盈利|基差|升水|贴水|过剩|短缺"
)


def pending_price_field_correction(record: dict, page: dict, report_products=()) -> dict | None:
    """Return a bound price-field correction that explicitly remains pending.

    The quote itself must be a product-specific physical claim with no price
    wording. Price implication and all other semantic fields remain untouched.
    """
    if (DIAGNOSTIC not in (record.get("diagnostics") or ())
            or record.get("topic_slot") not in {"supply", "demand", "inventory", "cost_profit", "basis_spread"}
            or record.get("price_direction") not in {"up", "down", "range"}
            or record.get("stance_type") != "fundamental_driver"
            or record.get("assertion_role") != "forecast_or_view"
            or record.get("attribution_kind") != "author"
            or record.get("condition_text")
            or record.get("strategy_action") not in {None, "none"}
            or record.get("page_number") not in {None, page.get("page_number")}):
        return None
    quote = compact_text(record.get("quote") or "")
    statement = compact_text(record.get("statement") or "")
    if (not 10 <= len(quote) <= 240 or not statement or not re.search(r"[。！？；;]$", quote)
            or _PRICE.search(quote + statement)
            or not _PHYSICAL.search(quote)):
        return None
    target = PRODUCT_SYNONYMS.get(record.get("target_product"), record.get("target_product"))
    if target not in PRODUCT_CATALOG:
        return None
    named = target in quote
    scope = set(detect_page_products({"text": quote}))
    if scope - {target} or (not named and set(report_products or ()) != {target}):
        return None
    proof = bind_quote_to_page(record["quote"], page)
    unique = bind_unique_cached_view_quote(record["quote"], page)
    if (not proof or proof.get("source_kind") not in _NATIVE or not proof.get("bboxes")
            or not unique or unique.get("block_ids") != proof.get("block_ids")
            or unique.get("bboxes") != proof.get("bboxes")):
        return None
    # Table labels can carry a price rating while the bound prose cell only
    # describes a physical metric. Require a separate row-aware rule there.
    for box in proof["bboxes"]:
        for table in page.get("tables", []):
            tbox = table.get("bbox")
            if (isinstance(tbox, (list, tuple)) and len(tbox) == 4
                    and min(box[3], tbox[3]) > max(box[1], tbox[1])
                    and tbox[2] <= box[0] <= tbox[2] + 0.05):
                return None
    source = compact_text(proof.get("matched_text") or "")
    if (source.count(quote) != 1 or _PRICE.search(source)
            or set(detect_page_products({"text": source})) - {target}):
        return None
    before, _, after = source.partition(quote)
    # A quoted clause may inherit a condition or third-party speaker from the
    # same sentence. In that case no automated field correction is proposed.
    context = re.split(r"[。！？!?；;]", before)[-1] + quote
    if not re.search(r"[。！？!?；;]$", quote):
        context += re.split(r"[。！？!?；;]", after)[0]
    if _ROLE_OR_CONDITION.search(context):
        return None
    return {"status": "pending_only", "rule_version": VERSION,
            "changes": {"price_direction": None},
            "reason": "non_price_topic_direction_invalid; price_implication_and_other_fields_unreviewed",
            "binding": {key: proof[key] for key in ("page_number", "source_kind", "block_ids", "bboxes")}}
