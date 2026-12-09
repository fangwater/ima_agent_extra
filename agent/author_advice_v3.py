"""Explicit product-scoped author advice missed by earlier wording rules."""
from __future__ import annotations

import re

from .author_wording_v2 import bound_author_source, _OTHER_ACTION, _ROLE_LIMIT

VERSION = "explicit-author-advice-v3"
_END = re.compile(r"(?:策略上|操作上)(?:，)?(?:建议(?:短期|短线)?观望|暂时观望)[。.]?$")
_SUMMARY_END = re.compile(r"(?:策略上|操作上)?(?:建议)?(?:短期|短线|暂时)?观望[。.]?$")


def explicit_author_advice_v3(view: dict) -> str | None:
    """Return wait-and-see only for a final, unqualified author action clause."""
    if (view.get("strategy_action") != "none"
            or view.get("stance_type") not in {"price_outlook", "trading_strategy"}
            or view.get("contract")
            or any(view.get(key) for key in
                   ("long_leg", "short_leg", "entry_zone", "stop_loss", "target_zone"))):
        return None
    bound = bound_author_source(view)
    if not bound:
        return None
    quote, statement, preceding = bound
    target = view.get("target_product") or ""
    if (not target or target not in statement
            or _ROLE_LIMIT.search(quote + statement + preceding[-80:])):
        return None
    match = _END.search(quote)
    summary = _SUMMARY_END.search(statement)
    if not match or not summary:
        return None
    before = quote[:match.start()]
    local = re.split(r"[。！？!?；;]", before)[-1]
    if (target not in local or _OTHER_ACTION.search(before)
            or _OTHER_ACTION.search(statement[:summary.start()])
            or quote.count("观望") != 1 or statement.count("观望") != 1):
        return None
    return "wait_and_see"
