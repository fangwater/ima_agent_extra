"""Keep a product's earnings outlook separate from its price outlook."""
import re


_PROFIT_OUTLOOK = re.compile(
    r"(?:盈利|利润|毛利)(?:[^。；]{0,24})(?:回归|修复|改善|回升|提升|扩大|扩张|增长|收窄|转正|转负)"
    r"|(?:回归|修复|改善|回升|提升|扩大|扩张|增长|收窄)(?:[^。；]{0,16})(?:盈利|利润|毛利)"
)
_UP_PRICE = re.compile(r"偏强|上涨|上行|走强|反弹|回升|受支撑")
_DOWN_PRICE = re.compile(r"偏弱|下跌|下行|走弱|承压|回落")
_NEGATED_OUTLOOK = re.compile(r"未必|不一定|难以|不能|不会|尚无|未见|缺乏|乏力|不足|受限")


def profit_outlook_without_target_price(row: dict) -> bool:
    """Flag a directional price label attached to a profit-only outlook.

    The product-price exception requires the target product and a matching
    directional price term in the original quote. A model-authored statement
    cannot supply missing source evidence.
    """
    if row.get("topic_slot") != "cost_profit":
        return False
    if not (row.get("price_implication") in {"bullish", "bearish"}
            or row.get("price_direction") in {"up", "down"}
            or row.get("price_level") not in {None, "unknown"}):
        return False
    statement = row.get("statement") or ""
    quote = row.get("quote") or ""
    if not _PROFIT_OUTLOOK.search(statement):
        return False
    product = row.get("target_product") or ""
    if not product:
        return True
    text = re.sub(r"\s+", "", quote)
    for clause in re.split(r"[。；;]", text):
        if not product in clause:
            continue
        for match in re.finditer(re.escape(product) + r"(?:现货|期货)?(?:价格|期价|价)", clause):
            suffix = clause[match.end():match.end()+24]
            if _NEGATED_OUTLOOK.search(suffix):
                continue
            direction = row.get("price_implication")
            if direction not in {"bullish", "bearish"}:
                direction = {"up": "bullish", "down": "bearish"}.get(row.get("price_direction"))
            cue = _UP_PRICE if direction == "bullish" else _DOWN_PRICE if direction == "bearish" else None
            if cue and cue.search(suffix):
                return False
    return True
