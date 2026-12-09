"""Additional source-bound author wording for analytical usage labels.

This module only supplements conviction and advice. It never changes a view's
review status or asserts that its other analytical fields are correct.
"""
from __future__ import annotations

import re

VERSION = "explicit-author-wording-v2"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_UNSAFE = re.compile(r"若|如果|一旦|除非|不建议|不宜|此前|曾经|上周建议|据.{0,15}(?:称|认为|预计)|[“”「」]")
_OTHER_ACTION = re.compile(r"建议|做多|做空|布空|多单|空单|加仓|减仓|止盈|止损|套保|套利")
_ROLE_LIMIT = re.compile(r"企业|下游|上游|贸易商|客户|买方|卖方|套保|套利|对冲|期权|库存管理")
_CITED_CONTEXT = re.compile(r"若|如果|一旦|除非|据.{0,20}(?:称|认为|预计)|(?:机构|公司|贸易商).{0,12}(?:认为|预计|表示|称)")
_COTTON = re.compile(r"(?:短期)?郑棉大概率维持区间震荡(?:走势)?[。.]?")
_COTTON_SUMMARY = re.compile(r"(?:短期)?郑棉大概率维持区间震荡(?:走势)?[。.]?")
_OUTLOOK = r"宽幅震荡|震荡偏弱|偏弱震荡|震荡偏强|偏强震荡"
_LEVEL = r"[\d.]+和[\d.]+(?:元/吨|元/克|元/千克|点)?"
_LEVELS = rf"(?:，(?:并将下探|并将上攻)?(?:支撑位{_LEVEL}，阻力位{_LEVEL}|阻力位{_LEVEL}，支撑位{_LEVEL}))?"
_CONTRACT_FORECAST = re.compile(
    rf"预期，(?P<date>\d{{1,2}}月\d{{1,2}}日)，(?P<product>[\u4e00-\u9fff]{{1,8}})期货主力合约"
    rf"(?P<contract>[A-Z]{{1,3}}\d{{3,4}})大概率将(?P<outlook>{_OUTLOOK}){_LEVELS}。?"
)
_MONTHLY_FORECAST = re.compile(
    rf"预期，(?P<date>20\d{{2}}年\d{{1,2}}月)，(?P<product>[\u4e00-\u9fff]{{1,8}})期货主力连续合约"
    rf"大概率将(?P<outlook>{_OUTLOOK}){_LEVELS}。?"
)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def bound_author_source(view: dict) -> tuple[str, str, str] | None:
    if (view.get("review_status") not in {"verified", "code_validated"}
            or view.get("attribution_kind") != "author"
            or view.get("condition_text")):
        return None
    quote = _compact(view.get("quote"))
    statement = _compact(view.get("statement"))
    evidence = view.get("evidence") or {}
    source = _compact(evidence.get("matched_text"))
    if (not quote or not statement or _UNSAFE.search(quote + statement)
            or evidence.get("source_kind") not in _NATIVE
            or str(evidence.get("page_number")) != str(view.get("page_number"))
            or not evidence.get("block_ids") or not evidence.get("bboxes")
            or len(evidence["block_ids"]) != len(evidence["bboxes"])
            or source.count(quote) != 1):
        return None
    preceding = re.split(r"[。！？!?；;]", source.partition(quote)[0])[-1]
    if _CITED_CONTEXT.search(preceding[-80:]):
        return None
    return quote, statement, preceding


def bound_contract_outlook(view: dict) -> str | None:
    """Return only a dated author outlook bound to the same product and instrument."""
    bound = bound_author_source(view)
    if not bound or view.get("stance_type") != "price_outlook":
        return None
    quote, statement, _ = bound
    daily = _CONTRACT_FORECAST.fullmatch(quote)
    monthly = _MONTHLY_FORECAST.fullmatch(quote) if daily is None else None
    match = daily or monthly
    if not match or match["product"] != view.get("target_product"):
        return None
    if daily:
        if view.get("contract") != match["contract"]:
            return None
        from .luna_digest_v2_labels import PRODUCT_CATALOG
        symbol = PRODUCT_CATALOG.get(match["product"], {}).get("symbol")
        if symbol != re.match(r"[A-Z]+", match["contract"])[0]:
            return None
        expected = (f'{match["date"]}{match["product"]}期货{match["contract"]}合约'
                    f'大概率{match["outlook"]}。')
    else:
        if view.get("contract") not in {None, ""}:
            return None
        expected = (f'{match["product"]}期货主力连续合约{match["date"]}'
                    f'大概率{match["outlook"]}。')
    return match["outlook"] if statement == expected else None


def explicit_author_wording_v2(view: dict) -> tuple[str | None, str | None]:
    """Return bounded labels supported by a unique native author quote."""
    if view.get("stance_type") not in {"price_outlook", "trading_strategy"}:
        return None, None
    bound = bound_author_source(view)
    if not bound:
        return None, None
    quote, statement, preceding = bound

    conviction = None
    if (view.get("conviction") == "moderate"
            and view.get("stance_type") == "price_outlook"
            and view.get("target_product") == "棉花"
            and _COTTON.fullmatch(quote)
            and _COTTON_SUMMARY.fullmatch(statement)):
        conviction = "strong"
    if (view.get("conviction") == "moderate" and not conviction
            and bound_contract_outlook(view)):
        conviction = "strong"

    action = None
    if (view.get("strategy_action") == "none"
            and view.get("target_product")
            and view["target_product"] in quote
            and quote.endswith("建议保持观望。")
            and statement.endswith("建议观望。")
            and quote.count("建议") == 1
            and statement.count("建议") == 1
            and not _ROLE_LIMIT.search(quote + statement + preceding[-80:])
            and not _OTHER_ACTION.search(quote[:-len("建议保持观望。")])
            and not _OTHER_ACTION.search(statement[:-len("建议观望。")])
            and view.get("contract") is None
            and not any(view.get(key) for key in ("long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone"))):
        action = "wait_and_see"
    return conviction, action
