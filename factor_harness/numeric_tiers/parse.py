"""Rule-based extraction of explicit price anchors and magnitude wording.

Code only reads numbers that are written in the text; it never infers a level. Anything it cannot
bind unambiguously to the view's product, in the product's own CNY/point quotation, is rejected
with a reason (unit, multi-product clause, magnitude check, ...). Values are parsed with Decimal.

Anchor roles: range, support, resistance, target, stop, trigger, level (unspecified).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import math
import re
from typing import Iterable

# ---------------------------------------------------------------------------
# Lexicon
# ---------------------------------------------------------------------------

DASH = r"(?:-|—|–|－|~|～|至|到)"
_NUM = r"(?<![A-Za-z0-9.,])(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d+))?(\s*万(?!吨))?"
UNIT = (r"(元/吨|元/克|元/千克|元/公斤|元/桶|元/立方米|元/方|元/平方米|元/箱|元/斤|元/头|元|点|"
        r"美元/桶|美元/盎司|美元/吨|美元/蒲式耳|美元|美分/磅|美分/蒲式耳|美分|林吉特/吨|林吉特|港元|"
        r"万吨|千吨|吨|手|天|日|个月|月|年|号|周|个|家|倍|bp|BP|%|％)?")
NUM_RE = re.compile(_NUM + r"\s*" + UNIT)
RANGE_RE = re.compile(_NUM + r"\s*" + UNIT + r"\s*" + DASH + r"\s*" + _NUM + r"\s*" + UNIT)
BRACKET_RE = re.compile(r"[\[［(（]\s*" + _NUM + r"\s*[,，、]\s*" + _NUM + r"\s*[\]］)）]\s*" + UNIT)

FOREIGN_UNITS = {"美元/桶", "美元/盎司", "美元/吨", "美元/蒲式耳", "美元", "美分/磅", "美分/蒲式耳", "美分",
                 "林吉特/吨", "林吉特", "港元"}
NON_PRICE_UNITS = {"万吨", "千吨", "吨", "手", "天", "日", "个月", "月", "年", "号", "周", "个", "家", "倍",
                   "bp", "BP", "%", "％"}

# tokens removed before number parsing (never price levels)
_STRIP = [
    re.compile(r"[A-Za-z]{1,2}\s?\d{3,4}(?:\s*[-—]\s*[CPcp]\s*[-—]\s*\d+)?"),  # contract codes, option strikes
    re.compile(r"\d{2,4}\s*合约"),
    re.compile(r"\d{2,4}\s*[-/]\s*\d{2,4}\s*(?:价差|月差|合约|反套|正套)"),
    re.compile(r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?"),
    re.compile(r"\d{4}\s*年(?:度|底|初|末|内)?"),
    re.compile(r"\d{1,2}\s*(?:月份|月底|月初|月中|月下旬|月上旬|月中旬|月)"),
    re.compile(r"[Qq]\s*\d"),
    re.compile(r"\d+\s*(?:号胶|号)"),
]

ROLE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("stop", re.compile(r"止损")),
    ("target", re.compile(r"目标|止盈|看至|看到|上看|下看|有望(?:达到|上探|下探)")),
    ("support", re.compile(r"支撑|下方|下沿|底部|回落至|回调至|逢低|下探|下限")),
    ("resistance", re.compile(r"压力|阻力|上方|上沿|顶部|反弹至|逢高|上探|上限")),
    ("trigger", re.compile(r"突破|跌破|站稳|失守|跌至|涨至|升至|降至|跌穿|站上|上破|下破")),
]
RANGE_CONTEXT = re.compile(r"区间|震荡|运行|波动|参考|估值|附近|整理|盘整|之间|范围")

MAG_STRONG = re.compile(r"大幅|暴涨|暴跌|急涨|急跌|显著(?:上涨|下跌|走强|走弱|反弹|回落)|强势|大涨|大跌|深跌|快速(?:上涨|下跌|拉升|回落)")
MAG_WEAK = re.compile(r"小幅|温和|窄幅|微涨|微跌|略(?:强|弱|涨|跌)|偏强|偏弱|小涨|小跌")
RANGEBOUND = re.compile(r"震荡|区间|盘整|整理|横盘")
WIDE = re.compile(r"宽幅|大幅震荡|波动(?:加大|放大|加剧)")
NARROW = re.compile(r"窄幅|波动(?:收窄|减小|降低)|低波")

NEGATION = re.compile(r"(?:缺乏|难以|难有|难|不会|不宜|不具备|不至于|不太可能|无|没有|未必|有限的?)\s*$")


def _has_unnegated(pat: re.Pattern[str], text: str) -> bool:
    """True if `pat` matches somewhere not directly preceded (within 6 chars) by a negation."""
    for m in pat.finditer(text):
        if not NEGATION.search(text[max(0, m.start() - 6):m.start()]):
            return True
    return False


CLAUSE_SPLIT = re.compile(r"[。；;！!？?\n，]|(?<!\d),|,(?!\d)")
_BRACKET_GROUP = re.compile(r"[\[［(（][^\]］)）]{0,40}[\]］)）]")


def _protect_brackets(text: str) -> str:
    """Commas inside [lo, hi] brackets must not split clauses."""
    return _BRACKET_GROUP.sub(lambda m: m.group(0).replace(",", "、").replace("，", "、"), text)


@dataclass
class Anchor:
    role: str
    lo: Decimal
    hi: Decimal
    unit: str | None
    raw: str
    status: str = "ok"            # ok | foreign_unit | non_price_unit | magnitude | inverted | wide
    note: str | None = None

    @property
    def mid(self) -> float:
        return float((self.lo + self.hi) / 2)


@dataclass
class ParseResult:
    anchors: list[Anchor] = field(default_factory=list)
    mag_tier: str = "none"           # strong | weak | none
    rangebound_word: bool = False
    width_word: str = "none"         # wide | narrow | none
    skipped_clauses: dict[str, int] = field(default_factory=dict)

    def ok(self) -> list[Anchor]:
        return [a for a in self.anchors if a.status == "ok"]


def _dec(intpart: str, frac: str | None, wan: str | None) -> Decimal | None:
    try:
        v = Decimal(intpart.replace(",", "") + (("." + frac) if frac else ""))
    except InvalidOperation:
        return None
    if wan and wan.strip():
        v = v * Decimal(10000)
    return v


def _strip_non_prices(text: str) -> str:
    for pat in _STRIP:
        text = pat.sub(lambda m: " " * len(m.group(0)), text)
    return text


def _role_of(context: str) -> str | None:
    for role, pat in ROLE_PATTERNS:
        if pat.search(context):
            return role
    return None


def _unit_status(*units: str | None) -> str:
    us = {u for u in units if u}
    if us & FOREIGN_UNITS:
        return "foreign_unit"
    if us & NON_PRICE_UNITS:
        return "non_price_unit"
    return "ok"


def extract_anchors_from_clause(clause: str) -> list[Anchor]:
    text = _strip_non_prices(clause)
    out: list[Anchor] = []
    used = [False] * len(text)

    def mark(s: int, e: int) -> None:
        for i in range(s, e):
            used[i] = True

    for pat in (BRACKET_RE, RANGE_RE):
        for m in pat.finditer(text):
            if any(used[m.start():m.end()]):
                continue
            g = m.groups()
            if pat is RANGE_RE:
                a = _dec(g[0], g[1], g[2]); u1 = g[3]
                b = _dec(g[4], g[5], g[6]); u2 = g[7]
            else:
                a = _dec(g[0], g[1], g[2]); b = _dec(g[3], g[4], g[5]); u1 = u2 = g[6]
            if a is None or b is None:
                continue
            # a bare "万" on the second number applies to the first as well (e.g. 7.5-8万)
            if pat is RANGE_RE and g[6] and g[6].strip() and not (g[2] and g[2].strip()) and a < b / 1000:
                a = a * Decimal(10000)
            ctx = text[max(0, m.start() - 12):m.start()] + text[m.end():m.end() + 6]
            role = _role_of(ctx) or "range"
            status = _unit_status(u1, u2)
            lo, hi = (a, b) if a <= b else (b, a)
            out.append(Anchor(role, lo, hi, u2 or u1, m.group(0).strip(), status if a <= b else
                              (status if status != "ok" else "inverted")))
            mark(m.start(), m.end())

    for m in NUM_RE.finditer(text):
        if any(used[m.start():m.end()]):
            continue
        v = _dec(m.group(1), m.group(2), m.group(3))
        unit = m.group(4)
        if v is None:
            continue
        ctx_before = text[max(0, m.start() - 10):m.start()]
        ctx_after = text[m.end():m.end() + 6]
        role = _role_of(ctx_before) or _role_of(ctx_after)
        if role is None:
            if re.search(r"附近|一线|关口|整数关", ctx_after + ctx_before):
                role = "level"
            else:
                continue                      # bare number without price context: not an anchor
        out.append(Anchor(role, v, v, unit, m.group(0).strip(), _unit_status(unit)))
        mark(m.start(), m.end())
    return out


_CONTRACT_TOKEN = re.compile(r"(?<![A-Za-z])([A-Za-z]{1,2})\s?\d{3,4}")


def parse_view_text(
    text: str,
    target_aliases: Iterable[str],
    other_aliases: Iterable[str],
    structured: dict[str, str | None] | None = None,
    target_symbol: str | None = None,
    known_symbols: Iterable[str] = (),
) -> ParseResult:
    """Parse one view. Aliases are product names/synonyms; contract tokens (e.g. M2609) are mapped
    through `known_symbols` to decide whether a clause names the target or another product."""
    res = ParseResult()
    tgt = [a for a in target_aliases if a]
    oth = [a for a in other_aliases if a and a not in tgt]
    syms = {x.upper() for x in known_symbols}
    tsym = (target_symbol or "").upper()

    def contract_mentions(clause: str) -> tuple[bool, bool]:
        t = o = False
        for m in _CONTRACT_TOKEN.finditer(clause):
            code = m.group(1).upper()
            if code == tsym:
                t = True
            elif code in syms:
                o = True
        return t, o

    res.mag_tier = "strong" if _has_unnegated(MAG_STRONG, text) else ("weak" if _has_unnegated(MAG_WEAK, text) else "none")
    res.rangebound_word = bool(RANGEBOUND.search(text))
    res.width_word = "wide" if WIDE.search(text) else ("narrow" if NARROW.search(text) else "none")

    for clause in CLAUSE_SPLIT.split(_protect_brackets(text)):
        if not re.search(r"\d", clause):
            continue
        ct, co = contract_mentions(clause)
        has_t = ct or any(a in clause for a in tgt)
        has_o = co or any(a in clause for a in oth)
        if has_o and not has_t:
            res.skipped_clauses["other_product"] = res.skipped_clauses.get("other_product", 0) + 1
            continue
        if has_o and has_t:
            res.skipped_clauses["multi_product"] = res.skipped_clauses.get("multi_product", 0) + 1
            continue
        res.anchors.extend(extract_anchors_from_clause(clause))

    for field_name, role in (("target_zone", "target"), ("stop_loss", "stop"), ("entry_zone", "entry")):
        val = (structured or {}).get(field_name)
        if not val:
            continue
        for clause in CLAUSE_SPLIT.split(_protect_brackets(val)):
            has_o = any(a in clause for a in oth) and not any(a in clause for a in tgt)
            if has_o:
                continue
            for a in extract_anchors_from_clause(clause):
                a.role = role if a.role in ("range", "level") else a.role
                a.note = f"structured:{field_name}"
                res.anchors.append(a)
            # structured fields often carry bare numbers without context words
            if not any(x.note == f"structured:{field_name}" for x in res.anchors):
                t = _strip_non_prices(clause)
                for m in NUM_RE.finditer(t):
                    v = _dec(m.group(1), m.group(2), m.group(3))
                    if v is not None:
                        res.anchors.append(Anchor(role, v, v, m.group(4), m.group(0).strip(),
                                                  _unit_status(m.group(4)), f"structured:{field_name}"))
    return res


def check_magnitude(anchors: list[Anchor], ref_price: float, max_log_dev: float = math.log(1.3),
                    max_log_width: float = math.log(1.3)) -> None:
    """Reject anchors not quoted on the product's own price scale (PIT reference price)."""
    if not (ref_price and ref_price > 0 and math.isfinite(ref_price)):
        for a in anchors:
            if a.status == "ok":
                a.status = "no_ref"       # cannot verify the quotation scale -> never counted as ok
        return
    for a in anchors:
        if a.status != "ok":
            continue
        lo, hi = float(a.lo), float(a.hi)
        if lo <= 0 or abs(math.log(lo / ref_price)) > max_log_dev or abs(math.log(hi / ref_price)) > max_log_dev:
            a.status = "magnitude"
        elif math.log(hi / lo) > max_log_width:
            a.status = "wide"


def dedupe(anchors: list[Anchor]) -> list[Anchor]:
    seen, out = set(), []
    for a in anchors:
        k = (a.role, a.lo, a.hi, a.status)
        if k in seen:
            continue
        seen.add(k)
        out.append(a)
    return out
