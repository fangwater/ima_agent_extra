"""Deterministic v2 page/table preprocessing, routing, and verbatim evidence binding."""
from __future__ import annotations

from datetime import date
from difflib import SequenceMatcher
from functools import cache
import hashlib
from itertools import groupby
import re
from typing import Any
import unicodedata

from .layout import box_area, intersection_area, is_header_footer_logo, sort_reading_order
from .luna_digest_initial import _hash
from .luna_digest_v2_labels import COMPOUND_PRODUCT_SPLITS, PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .tables import detect_corrupted_table

VERSION = "luna-digest-v2-router-v6"
REPORT_EDITION_VERSION = "report-edition-routing-v1"


def active_report_edition_pages(pages_by_no, route, version):
    """Exclude routed historical diary pages only for the pinned new edition."""
    if version != REPORT_EDITION_VERSION:
        return dict(pages_by_no)
    excluded = {p["page_number"] for p in route.get("skipped_pages", [])
                if p.get("reason") == "historical_daily_compilation_tail"}
    return {pno: page for pno, page in pages_by_no.items() if pno not in excluded}

# Conservative boilerplate markers; pages with tables, charts, or market views are never skipped.
# Standalone disclaimer/legal section headings or standard legal body phrases (never footer pointers like "请务必阅读文末免责条款").
_BOILERPLATE_HEADING = re.compile(
    r"(?:^|\n)\s*[【\[]?\s*(?:免责声明|免责条款|重要声明|分析师声明|作者声明|分析师承诺|法律声明|投资评级说明|版权声明)\s*[】\]]?\s*(?:[:：]|(?=\s*(?:\n|$)))"
)
_BOILERPLATE_BODY = re.compile(
    r"本报告由.{2,30}撰写|仅供.{1,20}参考|不构成对任何人的投资建议|版权所有并保留一切权利|不构成给予客户个人咨询建议"
)
_MARKET_SIGNAL_GUARD = re.compile(
    r"核心观点|看多|看空|偏多|偏空|弱势|强势|震荡|上涨|下跌|反弹|回落|行情回顾|后市展望|核心逻辑|操作建议|交易建议|策略建议|数据来源|元/吨|美元/桶|\d+(?:\.\d+)?%"
)
_COMPACT_WS = re.compile(r"\s+")
_OCR_PUNCTUATION = str.maketrans("，；：！？（）【】", ",;:!?()[]")
_OCR_SEPARATORS = re.compile(r"(?<!\d)[,;:!?。、](?!\d)")
_BINDING_PUNCT = str.maketrans({
    "—": "-", "–": "-", "－": "-",
    "“": '"', "”": '"', "「": '"', "」": '"', "『": '"', "』": '"', "＂": '"',
    "‘": "'", "’": "'", "＇": "'",
})
_SUBJECTIVE_CUES = re.compile(
    r"观点|展望|策略|建议|逻辑|总结|综述|摘要|小结|判断|预计|偏强|偏弱|看多|看空|操作|风险|关注|震荡"
    r"|试多|试空|做多|做空|止损|止盈|建仓|加仓|减仓|观望|逢高|逢低|正套|反套|多配|空配|套保|轻仓|空单|多单"
)
_SECTION_HINT_LONG = re.compile(
    r"(?:^|[\n\s【\[（(、.．·▪•0-9一二三四五六七八九十])"
    r"(核心观点|策略建议|操作建议|投资建议|后市展望|品种观点|交易策略|风险提示)"
)
_SECTION_HINT_SHORT = re.compile(
    r"(?:(?:^|\n)\s*[【\[]?(单边|套利)(?:策略|建议|观点|操作)?\s*(?:[:：】\]]|$)"
    r"|[【\[](单边|套利)[】\]])"
)
_HEADER_DATE_RANGE = re.compile(
    r"(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}[-/.月]\d{1,2}日?)\s*(?:至|到|[~～—–－−-])\s*"
    r"(?:20\d{2}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}[-/.月]\d{1,2}日?)"
)
_HEADER_DATE_PATTERNS = (
    re.compile(r"(?<!\d)(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})日?(?!\d)"),
    re.compile(r"(?<!\d)(20\d{2})(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])(?!\d)"),
    re.compile(r"(?<![0-9A-Za-z])(2\d)[-/.](0?[1-9]|1[0-2])[-/.](0?[1-9]|[12]\d|3[01])(?!\d)"),
)
_MASTHEAD_STRIP = re.compile(r"[\s\d【】\[\]（）()《》<>:：\-—–－/.,，。·|｜]+")
_DAILY_MASTHEAD_CUE = re.compile(r"早盘|观察|日报|早报|晨报|日评|每日|晚报|收评|午评")
_CHART_OR_SOURCE_LINE = re.compile(r"^(?:图(?:表)?\s*\d+|数据来源|资料来源)")
_CJK = re.compile(r"[\u3400-\u9fff]")
_AXIS_TICK = re.compile(
    r"[+−-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?[%％]?"
    r"|20\d{2}(?:[-/.年]\d{1,2}(?:[-/.月]\d{1,2}日?)?)?"
    r"|\d{1,2}[-/.]\d{1,2}|\d{1,2}月(?:\d{1,2}日)?|第\d+[周月季]|Q[1-4]|W\d+"
)


def compact_text(value: str) -> str:
    """Collapse whitespace for conservative substring matching without changing codepoints."""
    return _COMPACT_WS.sub("", value or "")


_CJK_RADICAL_SUPP_MAP = str.maketrans({
    "\u2ec5": "见",  # ⻅
    "\u2ec9": "贝",  # ⻉
    "\u2ecb": "车",  # ⻋
    "\u2ed1": "长",  # ⻑
    "\u2ed4": "门",  # ⻔
    "\u2ed9": "韦",  # ⻙
    "\u2eda": "页",  # ⻚
    "\u2edb": "风",  # ⻛
    "\u2edc": "飞",  # ⻜
    "\u2edd": "食",  # ⻝
    "\u2ee2": "马",  # ⻢
    "\u2ee5": "鱼",  # ⻥
    "\u2ee6": "鸟",  # ⻦
    "\u2ee8": "麦",  # ⻨
    "\u2ee9": "黄",  # ⻩
    "\u2eec": "齐",  # ⻬
    "\u2eee": "齿",  # ⻮
    "\u2ef0": "龙",  # ⻰
})


def _normalize_kangxi(value: str) -> str:
    """Normalize Kangxi Radicals (U+2F00..U+2FDF) via NFKC and CJK Radicals Supplement to standard CJK."""
    if not value:
        return ""
    if not any(0x2E80 <= ord(ch) <= 0x2FDF for ch in value):
        return value
    mapped = value.translate(_CJK_RADICAL_SUPP_MAP)
    return "".join(
        unicodedata.normalize("NFKC", ch) if 0x2F00 <= ord(ch) <= 0x2FDF else ch
        for ch in mapped
    )


def normalize_binding_text(value: str) -> str:
    """Safely unify dashes, quotes, whitespace, and Kangxi radicals without altering CJK, digits, or +/- signs."""
    return compact_text(_normalize_kangxi(value or "")).translate(_BINDING_PUNCT)


def _page_all_text(page: dict[str, Any]) -> str:
    parts: list[str] = []
    for b in page.get("blocks", []):
        txt = (b.get("text") or "").strip()
        if txt:
            parts.append(txt)
    for line in page.get("ocr", {}).get("lines", []):
        if line.get("is_axis_tick") or line.get("overlaps_native"):
            continue
        txt = (line.get("text") or "").strip()
        if txt:
            parts.append(txt)
    for tbl in page.get("inline_view_tables") or []:
        if isinstance(tbl, list):
            for row in tbl:
                if isinstance(row, dict) and row.get("cells"):
                    parts.append(" ".join(c.get("text") or "" for c in row["cells"] if isinstance(c, dict)))
                elif isinstance(row, list):
                    parts.append(" ".join(c.get("text") or "" for c in row if isinstance(c, dict)))
    if not parts and page.get("text"):
        parts.append(page["text"])
    return "\n".join(parts)


def detect_page_section_hints(page: dict[str, Any]) -> list[str]:
    """Detect high-value conclusion/strategy/risk section headings on a page (zero model calls)."""
    text = _normalize_kangxi(_page_all_text(page))
    if not text:
        return []
    hits: list[tuple[int, str]] = []
    for m in _SECTION_HINT_LONG.finditer(text):
        hits.append((m.start(1), m.group(1)))
    for m in _SECTION_HINT_SHORT.finditer(text):
        label = m.group(1) or m.group(2)
        if label:
            hits.append((m.start(), label))
    hits.sort(key=lambda pair: pair[0])
    ordered: list[str] = []
    seen: set[str] = set()
    for _, label in hits:
        if label not in seen:
            seen.add(label)
            ordered.append(label)
    return ordered[:10]


@cache
def _compiled_product_matcher(
    catalog_size: int, synonym_size: int, split_size: int,
) -> tuple[re.Pattern[str], dict[str, list[str]], dict[str, str]]:
    aliases: dict[str, list[str]] = {}
    for name in PRODUCT_CATALOG:
        legs = COMPOUND_PRODUCT_SPLITS.get(name)
        aliases[name.lower()] = list(legs) if legs else [name]
    for key, val in PRODUCT_SYNONYMS.items():
        legs = COMPOUND_PRODUCT_SPLITS.get(val) or COMPOUND_PRODUCT_SPLITS.get(key)
        if legs:
            aliases[key.lower()] = list(legs)
        else:
            parts = [p for p in val.split("/") if p in PRODUCT_CATALOG]
            aliases[key.lower()] = parts or [val]
    symbols_multi: dict[str, str] = {}
    symbols_single: dict[str, str] = {}
    for name, meta in PRODUCT_CATALOG.items():
        sym = meta.get("symbol", "")
        if re.fullmatch(r"[A-Z]{2,3}", sym):
            symbols_multi[sym.lower()] = name
        elif re.fullmatch(r"[A-Z]", sym):
            symbols_single[sym.lower()] = name
    symbols_all = {**symbols_multi, **symbols_single}

    def _alias_pat(alias: str) -> str:
        esc = re.escape(alias)
        return rf"(?<![a-z0-9]){esc}(?![a-z0-9])" if alias.isascii() else esc

    aliases.setdefault("br9000", ["合成橡胶"])
    aliases.setdefault("铝土矿", [])
    terms: list[str] = []
    if symbols_multi:
        m_codes = "|".join(sorted(symbols_multi, key=lambda s: (-len(s), s)))
        terms.append(rf"(?<![a-z0-9])(?:{m_codes})(?:[0-9]{{1,2}})?(?:0[1-9]|1[0-2])(?![a-z0-9])")
    if symbols_single:
        s_codes = "|".join(sorted(symbols_single))
        terms.append(rf"(?<![a-z0-9])(?:{s_codes})[0-9]{{2}}(?:0[1-9]|1[0-2])(?![a-z0-9])")
    terms.extend(_alias_pat(a) for a in sorted(aliases, key=lambda a: (-len(a), a)))
    return re.compile("|".join(terms), re.I | re.ASCII), aliases, symbols_all


def detect_page_products(page: dict[str, Any]) -> list[str]:
    """List canonical catalog products explicitly named on a page (longest match first, NFKC-safe)."""
    text = _normalize_kangxi(_page_all_text(page))
    if not text:
        return []
    matcher, aliases, symbols = _compiled_product_matcher(
        len(PRODUCT_CATALOG), len(PRODUCT_SYNONYMS), len(COMPOUND_PRODUCT_SPLITS),
    )
    ordered: list[str] = []
    seen: set[str] = set()
    for match in matcher.finditer(text.lower()):
        tok = match.group(0)
        targets = aliases.get(tok)
        if targets is None:
            sym = tok.rstrip("0123456789")
            canon = symbols.get(sym)
            targets = [canon] if canon else []
        for prod in targets:
            if prod in PRODUCT_CATALOG and prod not in seen:
                seen.add(prod)
                ordered.append(prod)
    return ordered


def _extract_header_date_and_masthead(page: dict[str, Any]) -> tuple[date | None, str]:
    """Inspect top-6 non-empty lines for an explicit report masthead date and normalized template."""
    raw = (page.get("text") or "").strip()
    if not raw:
        raw = "\n".join((b.get("text") or "").strip() for b in page.get("blocks", []) if (b.get("text") or "").strip())
    if not raw:
        return None, ""
    top_lines = [_normalize_kangxi(ln.strip()) for ln in raw.splitlines() if ln.strip()][:6]
    for ln in top_lines:
        if _HEADER_DATE_RANGE.search(ln):
            continue
        for idx, pat in enumerate(_HEADER_DATE_PATTERNS):
            m = pat.search(ln)
            if not m:
                continue
            y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if idx == 2:
                y += 2000
            try:
                parsed = date(y, mo, d)
            except ValueError:
                continue
            cleaned = ln[:m.start()] + ln[m.end():]
            template = _MASTHEAD_STRIP.sub("", cleaned)
            return parsed, template
    return None, ""


def _masthead_matches(tpl_first: str, tpl_other: str) -> bool:
    """Confirm page p repeats page 1's rolling-diary masthead template (not an arbitrary body/chart date)."""
    if not tpl_first or not tpl_other:
        return False
    if not (_DAILY_MASTHEAD_CUE.search(tpl_first) and _DAILY_MASTHEAD_CUE.search(tpl_other)):
        return False
    if tpl_first in tpl_other or tpl_other in tpl_first:
        return len(min(tpl_first, tpl_other, key=len)) >= 2
    common = SequenceMatcher(None, tpl_first, tpl_other).find_longest_match(0, len(tpl_first), 0, len(tpl_other))
    if common.size >= 4:
        return True
    return SequenceMatcher(None, tpl_first, tpl_other).ratio() >= 0.55


def _detect_historical_daily_rolloff(pages: list[dict[str, Any]]) -> int | None:
    """Detect rolling daily compilation PDFs where p>=2 repeat P1's masthead with strictly earlier dates."""
    if len(pages) < 2:
        return None
    d1, tpl1 = _extract_header_date_and_masthead(pages[0])
    if d1 is None or not tpl1 or not _DAILY_MASTHEAD_CUE.search(tpl1):
        return None
    p1_products = set(detect_page_products(pages[0]))
    for page in pages[1:]:
        dp, tplp = _extract_header_date_and_masthead(page)
        if dp is None or dp >= d1:
            continue
        if not _masthead_matches(tpl1, tplp):
            continue
        p_products = set(detect_page_products(page))
        # Guard against multi-commodity morning briefs switching to a different commodity page.
        if p1_products and p_products and not (p1_products & p_products):
            continue
        return page["page_number"]
    return None


def has_subjective_cue(text: str) -> bool:
    return bool(_SUBJECTIVE_CUES.search(compact_text(text)))


def filter_text_mode_blocks(blocks: list[dict[str, Any]], *, is_chart_page: bool) -> list[dict[str, Any]]:
    """Remove standalone native axis ticks from the model payload of a chart-dense page."""
    if not is_chart_page or len(blocks) < 16:
        return blocks

    kept = []
    for block in blocks:
        text = (block.get("text") or "").strip()
        # Match the entire single label. Titles, source notes, metric/commodity
        # labels and whitespace-separated legends cannot match either pattern.
        if len(compact_text(text)) <= 14 and _AXIS_TICK.fullmatch(text):
            continue
        kept.append(block)
    return kept


def page_has_subjective_signal(page_task: dict[str, Any], *, page_count: int) -> tuple[bool, str]:
    """Keep high-recall view pages and suppress short chart/data fragments in report interiors."""
    if page_count <= 6:
        return True, "short_report"
    pno = page_task["page_number"]
    if pno <= 3:
        return True, "front_summary"
    if pno >= page_count - 1:
        return True, "tail_conclusion"
    if any(unit.get("row_product") for key in ("blocks", "ocr_lines") for unit in page_task.get(key, ())):
        return True, "position_table_rows"
    if page_task.get("inline_view_tables"):
        return True, "inline_view_tables"

    blocks = page_task.get("all_blocks") or page_task.get("blocks") or []
    lines = [line for line in page_task.get("ocr_lines", []) if not line.get("is_axis_tick")]
    texts = [block.get("text") or "" for block in blocks]
    texts.extend("\n".join(line.get("text") or "" for line in region)
                 for _, region in groupby(lines, key=lambda line: line.get("roi_id")))
    if not texts and page_task.get("text"):
        texts = [page_task["text"]]
    if any(has_subjective_cue(text) for text in texts):
        return True, "subjective_cue"
    for text in texts:
        for paragraph in re.split(r"\n\s*\n", text):
            prose = "\n".join(line for line in paragraph.splitlines() if not _CHART_OR_SOURCE_LINE.match(line.strip()))
            if len(_CJK.findall(prose)) >= 45 and ("。" in prose or "；" in prose):
                return True, "narrative_prose"
            if any(len(_CJK.findall(line)) >= 45 for line in prose.splitlines()):
                return True, "substantive_text"
    return False, "chart_or_data_fragments"


def is_boilerplate_page(page: dict[str, Any]) -> tuple[bool, str | None]:
    """Return (True, reason) only for pure disclaimer/contact boilerplate pages."""
    if page.get("tables"):
        return False, None
    substantive_visuals = [
        r for r in page.get("regions", [])
        if r.get("kind") in {"table", "image_or_chart", "chart_panel", "text_callout"}
        and not is_header_footer_logo(r.get("bbox"))
    ]
    text = (page.get("text") or "").strip()
    if not text and page.get("ocr_status") in {"not_needed", "complete"} and not page.get("ocr", {}).get("lines"):
        return True, "empty_page"
    if substantive_visuals:
        return False, None
    heading_match = _BOILERPLATE_HEADING.search(text)
    body_match = _BOILERPLATE_BODY.search(text)
    if (heading_match or body_match) and not _MARKET_SIGNAL_GUARD.search(text):
        # Never skip if substantial non-header/non-contact prose precedes the disclaimer (e.g. tail conclusions).
        cut = min(
            [m.start() for m in (heading_match, body_match) if m is not None]
        )
        prefix_lines = [
            ln.strip() for ln in text[:cut].splitlines()
            if ln.strip()
            and not re.search(r"^(?:每日报告|期货研究报告|.{0,12}(?:研究发展部|研究所)|.*@.*|\d{3,4}-\d{7,8}|.*[|｜].*)$", ln.strip())
            and not re.search(r"团队\s*\d{3,4}-\d{7,8}|咨询热线|公司地址|从业资格|投资咨询", ln)
        ]
        if len("".join(prefix_lines)) >= 30:
            return False, None
        return True, "disclaimer_or_legal_boilerplate"
    return False, None


def page_needs_image(page: dict[str, Any]) -> tuple[bool, str]:
    """Send page PNG only when OCR, charts/images, or complex multi-column layout require visual context."""
    if page.get("status") == "ocr_required":
        return True, "ocr_required"
    substantive_visuals = [
        r for r in page.get("regions", [])
        if r.get("kind") in {"image_or_chart", "visual_candidate", "chart_panel"}
        and not is_header_footer_logo(r.get("bbox"))
    ]
    if (any(r.get("kind") in {"image_or_chart", "chart_panel"} for r in substantive_visuals)
            or (page.get("ocr_status") == "skipped_views_fast" and bool(substantive_visuals))
            or any(line.get("roi_kind") == "chart_panel" for line in page.get("ocr", {}).get("lines", []))):
        return True, "contains_chart_or_visual"
    if page.get("drawing_count", 0) >= 20 and page.get("image_object_count", 0) > 0:
        return True, "dense_drawings_and_images"
    blocks = page.get("blocks", [])
    if len(blocks) >= 2:
        # Heuristic: detect multi-column native pages by horizontal overlap of distinct left edges.
        lefts = sorted({round(b["bbox"][0], 2) for b in blocks if len((b.get("text") or "").strip()) > 15})
        if any(b["bbox"][0] > 0.45 and b["bbox"][2] < 0.98 and len((b.get("text") or "").strip()) > 30 for b in blocks):
            if any(b["bbox"][2] < 0.55 and len((b.get("text") or "").strip()) > 30 for b in blocks):
                return True, "multi_column_layout"
        if len(lefts) > 12:
            return True, "complex_block_alignment"
    return False, "clean_native_text"


def build_table_payload(page: dict[str, Any], table: dict[str, Any]) -> dict[str, Any]:
    """Serialize a structured native/OCR table with compact cell coordinates and page context."""
    rows = []
    for r_idx, row in enumerate(table.get("rows", [])):
        cells = []
        for c_idx, cell in enumerate(row):
            txt = (cell.get("text") or "").strip() if isinstance(cell, dict) else ""
            cells.append({"col": c_idx, "text": txt})
        if any(c["text"] for c in cells):
            rows.append({"row": r_idx, "cells": cells})

    t_bbox = table.get("bbox") or [0, 0, 1, 1]
    context_blocks = []
    for b in page.get("blocks", []):
        txt = (b.get("text") or "").strip()
        if not txt:
            continue
        bx = b["bbox"]
        # Include blocks near above or below the table (titles, units, footnotes).
        near_vertical = (bx[3] >= t_bbox[1] - 0.14 and bx[1] <= t_bbox[3] + 0.10)
        outside_table = bx[3] <= t_bbox[1] + 0.01 or bx[1] >= t_bbox[3] - 0.01
        if near_vertical and outside_table:
            context_blocks.append({"block_id": b["id"], "text": txt, "bbox": bx})

    return {
        "table_id": table["id"],
        "page_number": page["page_number"],
        "method": table.get("method"),
        "header_rows_hint": table.get("header_rows", []),
        "unit_evidence_hint": table.get("unit_evidence") or [],
        "context_blocks": context_blocks,
        "rows": rows,
    }


_NUMERIC_DATA_CELL = re.compile(
    r"^[+\-−~～约<>≤≥￥$€£]?\s*\d{1,3}(?:[,，]\d{3})*(?:\.\d+)?"
    r"(?:\s*[-−—–~～]\s*[+\-−]?\d{1,3}(?:[,，]\d{3})*(?:\.\d+)?)?\s*"
    r"(?:[%％]|bp|bps|pct|万吨|吨|手|万手|元(?:/[吨千克克公斤方湿吨干吨桶斤])?|美元(?:/[吨桶盎司干吨])?|点|天|个?百分点|个?基点)?$",
    re.I,
)
_CONTRACT_OR_MONTH_LABEL = re.compile(
    r"^(?:\d{1,2}月|\d{2,4}合约|[A-Za-z]{1,3}\d{2,4})$",
    re.I,
)
_VIEW_TABLE_HEADER_CUE = re.compile(
    r"短期判断|中期判断|短期观点|中期观点|核心观点|核心逻辑|近期市场逻辑|市场逻辑|关注要点|板块及观点"
    r"|操作建议|交易策略|品种观点|观点摘要|策略建议|投资建议|多空方向|方向判断|晨会汇总"
)
_VIEW_HEADER_CELL = re.compile(
    r"^(?:板块(?:及观点)?|品种|合约|标的|大类|分类|类别|行业|资产"
    r"|近期市场逻辑|市场逻辑|核心逻辑(?:概要)?|驱动逻辑|逻辑|核心观点|主要观点|观点(?:概要|摘要)?|走势判断|方向(?:判断)?"
    r"|关注要点|关注点|风险提示|风险点|影响因素|驱动因素"
    r"|短期(?:判断|观点|展望|方向|趋势)?|中期(?:判断|观点|展望|方向|趋势)?|长期(?:判断|观点|展望|方向|趋势)?"
    r"|操作建议|交易策略|策略建议|策略|建议|评级|结论|备注|说明)$"
)


def _is_numeric_data_cell(txt: str) -> bool:
    s = compact_text(txt)
    if not s or not re.search(r"\d", s):
        return False
    if _CONTRACT_OR_MONTH_LABEL.fullmatch(s):
        return False
    if _NUMERIC_DATA_CELL.fullmatch(s):
        return True
    # Short formatted figures (e.g. "较前日+10", "2026-11-02") count; long prose mentioning "12月" does not.
    return len(_CJK.findall(s)) <= 4 and len(s) <= 16


def is_numeric_fact_table(table: dict[str, Any]) -> bool:
    """Return True only when a table contains numeric data cells; qualitative viewpoint tables stay inline."""
    rows = table.get("rows", [])
    if len(rows) < 2 or not rows[0]:
        return False
    header_text = " ".join(
        (cell.get("text") or "").strip()
        for row in rows[:2]
        for cell in row
        if isinstance(cell, dict)
    )
    has_view_header = bool(_VIEW_TABLE_HEADER_CUE.search(compact_text(header_text)))
    data_rows = rows[1:]
    numeric_cells = 0
    long_prose_cells = 0
    for row in data_rows:
        for cell in row:
            txt = (cell.get("text") or "").strip() if isinstance(cell, dict) else ""
            if not txt:
                continue
            if _is_numeric_data_cell(txt):
                numeric_cells += 1
            elif len(_CJK.findall(txt)) >= 10:
                long_prose_cells += 1
    if has_view_header and numeric_cells < 4 and long_prose_cells >= max(2, numeric_cells * 2):
        return False
    return numeric_cells >= 2


def _header_match_count(cells: list[dict[str, Any]]) -> tuple[int, int]:
    nonempty = [compact_text(_normalize_kangxi(c.get("text") or "")) for c in cells if isinstance(c, dict)]
    nonempty = [t for t in nonempty if t]
    hits = sum(1 for t in nonempty if _VIEW_HEADER_CELL.fullmatch(t))
    return hits, len(nonempty)


def _extract_view_table_headers(rows: list[dict[str, Any]]) -> tuple[list[str], list[str]] | None:
    """Extract (raw_headers, compact_headers) from a viewpoint table's header row (or inherited header)."""
    if not rows:
        return None
    first = rows[0]
    if isinstance(first, dict) and first.get("inherited_headers"):
        raw = [c.get("text", "").strip() for c in first.get("cells", [])]
        return raw, [h for h in raw if h]
    for row in rows[:3]:
        cells = row.get("cells") or []
        hits, nonempty = _header_match_count(cells)
        if nonempty >= 2 and hits >= 2 and hits * 2 >= nonempty:
            raw = [_normalize_kangxi((c.get("text") or "").strip()) for c in cells]
            return raw, [h for h in raw if h]
    return None


def _table_first_row_looks_like_header(rows: list[dict[str, Any]]) -> bool:
    checked = 0
    for row in rows[:3]:
        cells = row.get("cells") or []
        hits, nonempty = _header_match_count(cells)
        if nonempty <= 1:
            continue
        checked += 1
        if hits >= 2 and hits * 2 >= nonempty:
            return True
        if checked >= 2:
            break
    return False


def _attach_inherited_headers(
    rows: list[dict[str, Any]],
    prev_headers: tuple[list[str], list[str]] | None,
) -> tuple[list[dict[str, Any]], tuple[list[str], list[str]] | None]:
    """Prepend inherited column headers onto a headerless continuation viewpoint table."""
    if not rows or not prev_headers:
        return rows, None
    if _table_first_row_looks_like_header(rows):
        return rows, None
    cur_ncols = len(rows[0].get("cells") or [])
    if cur_ncols < 2:
        return rows, None
    raw_headers, compact_headers = prev_headers
    chosen: list[str] | None = None
    if cur_ncols == len(raw_headers):
        chosen = list(raw_headers)
    elif cur_ncols == len(compact_headers):
        chosen = list(compact_headers)
    if chosen is None:
        return rows, None
    header_row = {
        "row": -1,
        "inherited_headers": [h for h in chosen if h],
        "cells": [{"col": idx, "text": txt} for idx, txt in enumerate(chosen)],
    }
    return [header_row, *rows], prev_headers


def is_narrative_prose_block(text: str) -> bool:
    """Return True if a text block is narrative commentary (preserved even if inside an outer page table border)."""
    s = (text or "").strip()
    if not s:
        return False
    cjk_count = len(re.findall(r"[\u4e00-\u9fff]", s))
    if cjk_count < 16:
        return False
    if re.search(r"【[^】]{2,16}】", s) and (cjk_count >= 18 or "。" in s or "：" in s):
        return True
    if ("。" in s or "；" in s) and cjk_count >= 20:
        return True
    digits = len(re.findall(r"\d", s))
    if cjk_count >= 45 and digits / max(1, len(s)) < 0.25:
        return True
    return False


def _page_ocr_lines(page, *, include_confidence=False):
    ocr = page.get("ocr", {})
    lines = [
        {"ocr_id": line.get("ocr_id") or line.get("id") or f"p{page['page_number']}-ocr{i}",
         "bbox": line["bbox"], "text": line["text"].strip(),
         **({"confidence": line["confidence"]} if include_confidence and
            type(line.get("confidence")) in (int, float) and 0 <= line["confidence"] <= 1 else {}),
         **{key: line[key] for key in ("roi_kind", "is_axis_tick", "roi_id") if key in line}}
        for i, line in enumerate(ocr.get("lines", []))
        if not line.get("overlaps_native") and (line.get("text") or "").strip()
    ]
    return lines if ocr.get("reading_order") == "xy_cut" else sort_reading_order(lines)


def _compact_ocr_quote(value):
    # Preserve decimal points, signs and punctuation adjacent to numbers.
    return _OCR_SEPARATORS.sub("", compact_text(value).translate(_OCR_PUNCTUATION))


def _nfkc_ocr_quote(value):
    """NFKC + binding-punctuation + OCR-separator normalization (matching only; never alters stored text)."""
    return _compact_ocr_quote(normalize_binding_text(unicodedata.normalize("NFKC", value or "")))


def _ocr_box_geom(box) -> tuple[float, float, float, float, float, float]:
    x0, y0, x1, y1 = (float(v) for v in box[:4])
    return x0, y0, x1, y1, max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)


def _ocr_vertical_wrap_ok(a_geom, b_geom) -> tuple[bool, float]:
    """True when line ``b`` can wrap directly below line ``a`` in the same column."""
    ax0, ay0, ax1, ay1, aw, ah = a_geom
    bx0, by0, bx1, by1, bw, bh = b_geom
    if by0 <= ay0 + ah * .4:
        return False, 0.0
    h = max(ah, bh)
    gap = by0 - ay1
    if gap > min(2.5 * h, .08) or gap < -.5 * min(ah, bh):
        return False, 0.0
    overlap = min(ax1, bx1) - max(ax0, bx0)
    if overlap <= 0:
        return False, 0.0
    max_indent = max(6.0 * h, .065)
    left_aligned = abs(ax0 - bx0) <= max_indent and (
        overlap >= .4 * min(aw, bw) or abs(ax1 - bx1) <= 3.0 * h or bx0 <= ax0
    )
    right_fragment_wrap = ax0 >= bx0 - 2.0 * h and abs(ax1 - bx1) <= 3.0 * h and overlap >= .8 * aw
    centered_wrap = overlap >= .8 * min(aw, bw) and abs((ax0 + ax1) - (bx0 + bx1)) <= 6.0 * h
    if not (left_aligned or right_fragment_wrap or centered_wrap):
        return False, 0.0
    return True, overlap


_INLINE_NUMERIC_CELL = re.compile(r"^[+−-]?\d[\d,，.]*[%％]?(?:\s+[+−-]?\d[\d,，.]*[%％]?)*$")
_INLINE_SINGLE_DECIMAL_CELL = re.compile(r"^[+−-]?\d+(?:,\d{3})*(?:\.\d+)?[%％]?$")
_INLINE_UNIT_CELL = re.compile(
    r"^(?:(?:[美港日欧英澳加]?元|[万亿千百]?[吨手桶克盎司盘司股点枚包箱只头]|[%％]|bp|BP|USD|RMB|CNY)"
    r"(?:[/／·][A-Za-z\u4e00-\u9fff]+)?"
    r"|\d{4}(?:/\d{1,2})?=\d+)$"
)


def _ocr_pair_adjacent(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Geometric guard for adjacent OCR lines: touching inline fragment, raster data row, or vertical wrap."""
    ag, bg = _ocr_box_geom(a["bbox"]), _ocr_box_geom(b["bbox"])
    ax0, ay0, ax1, ay1, _, ah = ag
    bx0, by0, bx1, by1, _, bh = bg
    h = min(ah, bh)
    same_row = (
        max(ah, bh) <= 1.35 * h
        and min(ay1, by1) - max(ay0, by0) >= .45 * h
        and abs((ay0 + ay1) - (by0 + by1)) <= .65 * h
    )
    if same_row and -.005 <= bx0 - ax1 <= min(1.5 * h, .025):
        return True
    b_txt = (b.get("text") or "").strip()
    a_txt = (a.get("text") or "").strip()
    if (
        same_row
        and 0 <= bx0 - ax1 <= .08
        and _INLINE_UNIT_CELL.fullmatch(b_txt)
        and _CJK.search(a_txt)
    ):
        return True
    if (
        same_row
        and 0 <= bx0 - ax1 <= .11
        and _INLINE_NUMERIC_CELL.fullmatch(b_txt)
        and (_CJK.search(a_txt) or _INLINE_NUMERIC_CELL.fullmatch(a_txt) or _INLINE_UNIT_CELL.fullmatch(a_txt))
    ):
        return True
    if (
        same_row
        and 0 <= bx0 - ax1 <= .24
        and bx1 <= .48
        and _INLINE_SINGLE_DECIMAL_CELL.fullmatch(b_txt)
        and len(_CJK.findall(a_txt)) >= 2
    ):
        return True
    return _ocr_vertical_wrap_ok(ag, bg)[0]


def _merge_inline_ocr_rows(lines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Coalesce same-line horizontal OCR fragments into logical column lines (keeping raw sub-lines)."""
    merged: list[dict[str, Any]] = []
    for line in sorted(lines, key=lambda ln: (round(float(ln["bbox"][1]), 3), float(ln["bbox"][0]))):
        if merged:
            prev = merged[-1]
            ax0, ay0, ax1, ay1, _, ah = _ocr_box_geom(prev["bbox"])
            bx0, by0, bx1, by1, _, bh = _ocr_box_geom(line["bbox"])
            if (
                max(ah, bh) <= 1.25 * min(ah, bh)
                and abs((ay0 + ay1) - (by0 + by1)) <= .5 * min(ah, bh)
                and -.005 <= bx0 - ax1 <= .8 * min(ah, bh)
            ):
                subs = [*prev["_sublines"], line]
                merged[-1] = {
                    "bbox": _bbox_union([s["bbox"] for s in subs]),
                    "text": "".join(s["text"] for s in subs),
                    "_sublines": subs,
                }
                continue
        merged.append({"bbox": line["bbox"], "text": line["text"], "_sublines": [line]})
    return merged


def _ocr_column_successors(lines: list[dict[str, Any]]) -> dict[int, int]:
    """Map line index -> next line index in the same text column (geometry only, no text guessing).

    A successor must sit directly below, overlap horizontally (never across a column gutter),
    share left/right column alignment within bounded first-line indent, and leave a vertical
    gap <= 1.6 line heights. Nearest line wins and the link must be mutual, so side labels,
    neighbouring columns, and regions separated by charts/tables are never spliced in.
    """
    boxes = [_ocr_box_geom(line["bbox"]) for line in lines]
    best_next: dict[int, int] = {}
    for i, ag in enumerate(boxes):
        best = None
        for j, bg in enumerate(boxes):
            if j == i:
                continue
            ok, overlap = _ocr_vertical_wrap_ok(ag, bg)
            if not ok:
                continue
            key = (bg[1], -overlap)
            if best is None or key < best[0]:
                best = (key, j)
        if best is not None:
            best_next[i] = best[1]
    best_prev: dict[int, int] = {}
    for j in range(len(boxes)):
        cands = [i for i, nxt in best_next.items() if nxt == j]
        if cands:
            best_prev[j] = max(cands, key=lambda i: boxes[i][3])
    return {i: j for i, j in best_next.items() if best_prev.get(j) == i}


def _ocr_column_flows(lines: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    rows = _merge_inline_ocr_rows(lines)
    nxt = _ocr_column_successors(rows)
    has_prev = set(nxt.values())
    flows = []
    limit = len(rows)
    for head in range(limit):
        if head in has_prev:
            continue
        flow: list[dict[str, Any]] = []
        cur, seen = head, set()
        while cur is not None and cur not in seen and len(seen) < limit:
            seen.add(cur)
            flow.extend(rows[cur]["_sublines"])
            cur = nxt.get(cur)
        if len(flow) >= 2:
            flows.append(flow)
    return flows


def _bbox_union(boxes: list[list[float]]) -> list[float]:
    xs0, ys0, xs1, ys1 = zip(*(b[:4] for b in boxes))
    return [min(xs0), min(ys0), max(xs1), max(ys1)]


def _bind_ocr_column_flow(quote, lines, page_number):
    """Bind a quote that wraps across consecutive OCR lines of one geometric column."""
    if not lines:
        return None
    groups: dict[Any, list[dict[str, Any]]] = {}
    for line in lines:
        groups.setdefault((line.get("roi_id"), line.get("roi_kind")), []).append(line)
    flows = [flow for group in groups.values() if len(group) >= 2 for flow in _ocr_column_flows(group)]
    flows += [[line] for line in lines]  # single lines, for the NFKC-normalized pass
    for normalize in (compact_text, _compact_ocr_quote, _nfkc_ocr_quote):
        needle = normalize(quote)
        if len(needle) < 4:
            continue
        for flow in flows:
            spans, parts, cursor = [], [], 0
            for line in flow:
                t = normalize(line["text"])
                spans.append((cursor, cursor + len(t), line))
                parts.append(t)
                cursor += len(t)
            pos = "".join(parts).find(needle)
            if pos == -1:
                continue
            end = pos + len(needle)
            hit = [line for s, e, line in spans if e > pos and s < end]
            bboxes = [line["bbox"] for line in hit]
            return {
                "source_kind": "ocr_column_lines" if len(hit) > 1 else "ocr_line",
                "page_number": page_number,
                "block_ids": [line["ocr_id"] for line in hit],
                "bboxes": bboxes,
                "bbox_union": _bbox_union(bboxes),
                "matched_text": "\n".join(line["text"] for line in hit),
            }
    return None


def _bind_ocr_quote(quote, page):
    lines = [line for line in _page_ocr_lines(page) if not line.get("is_axis_tick")]
    groups = {}
    for line in lines:
        groups.setdefault((line.get("roi_id"), line.get("roi_kind")), []).append(line)

    def evidence(hit):
        bboxes = [line["bbox"] for line in hit]
        return {
            "source_kind": "ocr_line" if len(hit) == 1 else "ocr_adjacent_lines",
            "page_number": page["page_number"],
            "block_ids": [line["ocr_id"] for line in hit],
            "bboxes": bboxes,
            **({"bbox_union": _bbox_union(bboxes)} if len(hit) > 1 else {}),
            "matched_text": "\n".join(line["text"] for line in hit),
        }

    for normalize in (compact_text, _compact_ocr_quote):
        needle = normalize(quote)
        if len(needle) < 2:
            continue
        for line in lines:
            if needle in normalize(line["text"]):
                return evidence([line])
        for group in groups.values():
            for i in range(len(group)-1):
                combined = normalize(group[i]["text"])
                if not combined:
                    continue
                first_length = len(combined)
                for j in range(i+1, min(i+6, len(group))):
                    if not _ocr_pair_adjacent(group[j-1], group[j]):
                        break
                    last = normalize(group[j]["text"])
                    combined += last
                    position = combined.find(needle)
                    if last and 0 <= position < first_length and position + len(needle) > len(combined)-len(last):
                        return evidence(group[i:j+1])
    return _bind_ocr_column_flow(quote, lines, page["page_number"])


def route_document(prepared: dict[str, Any], *, max_pages: int = 80, include_ocr_confidence=False) -> dict[str, Any]:
    """Split a prepared PDF into bounded deterministic page and table tasks (zero model calls)."""
    pages = prepared.get("pages", [])
    if not pages or len(pages) > max_pages:
        raise ValueError(f"Prepared document page count {len(pages)} outside 1..{max_pages}")

    skipped_pages = []
    page_tasks = []
    table_tasks = []
    rolloff_pno = _detect_historical_daily_rolloff(pages)
    prev_inline_pno: int | None = None
    prev_inline_headers: tuple[list[str], list[str]] | None = None

    for page in pages:
        pno = page["page_number"]
        if rolloff_pno is not None and pno >= rolloff_pno:
            skipped_pages.append({"page_number": pno, "reason": "historical_daily_compilation_tail"})
            continue
        skip, reason = is_boilerplate_page(page)
        if skip:
            skipped_pages.append({"page_number": pno, "reason": reason})
            continue

        send_img, img_reason = page_needs_image(page)
        blocks = [
            {"block_id": b["id"], "bbox": b["bbox"], "text": b["text"].strip()}
            for b in page.get("blocks", [])
            if (b.get("text") or "").strip()
        ]
        ocr_lines = _page_ocr_lines(page, include_confidence=include_ocr_confidence)

        # Track numeric data tables separately so Luna doesn't burn tokens emitting cell-by-cell JSON.
        # Qualitative viewpoint summary tables (e.g. 品种|短期|中期|核心逻辑概要) remain inline for page view extraction.
        valid_tables = [t for t in page.get("tables", []) if len(t.get("rows", [])) >= 2 and len(t["rows"][0]) >= 2]
        numeric_tables = [t for t in valid_tables if is_numeric_fact_table(t)]
        native_fallbacks = [t["bbox"] for t in numeric_tables if t.get("bbox")
                            and t.get("roi_kind") != "raster_table" and detect_corrupted_table(t)]
        unreadable_raster = [t for t in page.get("tables", []) if t.get("roi_kind") == "raster_table" and t.get("error")]
        # OCR over a corrupted native table can recover a few cells in the
        # same grid. Its native visual fallback already covers that image.
        shadowed = {t["id"] for t in unreadable_raster if t.get("bbox")
                    and any(intersection_area(t["bbox"], b) >= .85 * max(box_area(t["bbox"]), box_area(b))
                            for b in native_fallbacks)}
        numeric_ids = {t["id"] for t in numeric_tables}
        inline_view_tables = [build_table_payload(page, t)["rows"] for t in valid_tables
                              if t["id"] not in numeric_ids and not t.get("error")]
        inherited_from_prev: tuple[list[str], list[str]] | None = None
        if inline_view_tables and prev_inline_pno == pno - 1 and prev_inline_headers is not None:
            patched_top, inherited_from_prev = _attach_inherited_headers(inline_view_tables[0], prev_inline_headers)
            inline_view_tables[0] = patched_top
        if inline_view_tables:
            trailing = inline_view_tables[-1]
            trailing_headers = _extract_view_table_headers(trailing)
            if trailing_headers is None and len(inline_view_tables) == 1 and inherited_from_prev is not None:
                trailing_headers = inherited_from_prev
            elif len(inline_view_tables) == 1 and inherited_from_prev is not None:
                # Preserve both raw and compact forms from the originating header row for multi-page continuations (e.g. P2->P3->P4).
                trailing_headers = inherited_from_prev
            prev_inline_pno = pno if trailing_headers is not None else None
            prev_inline_headers = trailing_headers
        else:
            prev_inline_pno = None
            prev_inline_headers = None
        table_bboxes = [t["bbox"] for t in numeric_tables if t.get("bbox")]
        non_table_blocks = []
        for b in blocks:
            bx = b["bbox"]
            cx, cy = (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2
            inside_table = any(tb[0] <= cx <= tb[2] and tb[1] <= cy <= tb[3] for tb in table_bboxes)
            if (not inside_table or is_narrative_prose_block(b["text"])
                    or has_subjective_cue(b["text"])):
                non_table_blocks.append(b)

        for tbl in numeric_tables + [t for t in unreadable_raster if t["id"] not in numeric_ids]:
            if tbl["id"] in shadowed:
                continue
            corrupt_reason = tbl.get("error") or detect_corrupted_table(tbl)
            mode = "visual_table" if corrupt_reason else "grid_map"
            table_tasks.append({
                "task_id": f"p{pno}-{tbl['id']}",
                "page_number": pno,
                "table_id": tbl["id"],
                "mode": mode,
                "corrupt_reason": corrupt_reason,
                "image_path": (tbl.get("crop_image_path") or page.get("image_path")) if mode == "visual_table"
                              else (page.get("image_path") if send_img else None),
                "payload": build_table_payload(page, tbl),
            })

        if non_table_blocks or ocr_lines or inline_view_tables or send_img:
            hint_page = {
                "blocks": non_table_blocks,
                "ocr": {"lines": ocr_lines},
                "inline_view_tables": inline_view_tables,
                "text": page.get("text") if not (non_table_blocks or ocr_lines or inline_view_tables) else "",
            }
            section_hints = detect_page_section_hints(hint_page)
            page_products = detect_page_products(hint_page)
            page_tasks.append({
                "task_id": f"p{pno}-text",
                "page_number": pno,
                "send_image": send_img,
                "image_reason": img_reason,
                "image_path": page.get("image_path") if send_img else None,
                "blocks": non_table_blocks,
                "all_blocks": blocks,
                "ocr_lines": ocr_lines,
                "has_tables": bool(numeric_tables),
                "inline_view_tables": inline_view_tables,
                **({"section_hints": section_hints} if section_hints else {}),
                **({"page_products": page_products} if page_products else {}),
            })

    return {
        "version": VERSION,
        "pdf_sha256": prepared["sha256"],
        "page_count": prepared["page_count"],
        "skipped_pages": skipped_pages,
        "page_tasks": page_tasks,
        "table_tasks": table_tasks,
    }


_TRAILING_SENTENCE_PUNCT = "。．.；;，,！!？?、"
_ELLIPSIS = re.compile(r"…+|\.{3,}|。{3,}|·{3,}")
_ELISION_MIN_SEGMENT = 4
_ELISION_MAX_SEGMENTS = 4
_ELISION_MAX_UNIT_GAP = 8


def bind_quote_to_page(
    quote: str,
    page: dict[str, Any],
    *,
    allow_elision: bool = False,
) -> dict[str, Any] | None:
    """Bind a model-returned quote to exact native block(s) or OCR line(s) on the physical page.

    Fallbacks (all still verbatim on the same physical page, never fuzzy):
    - a trailing sentence mark the source line does not carry (``…震荡。`` vs ``…震荡``);
    - with ``allow_elision`` (views only): a quote the model shortened with an ellipsis binds
      only if every segment (>= 4 chars) binds, all segments come from the same source kind,
      in reading order, within a bounded unit gap. Quantitative facts stay strict.
    """
    evidence = _bind_quote_verbatim(quote, page)
    if evidence is not None:
        return evidence
    trimmed = (quote or "").strip().rstrip(_TRAILING_SENTENCE_PUNCT + " \t\r\n")
    if trimmed != (quote or "").strip() and len(compact_text(trimmed)) >= 4:
        evidence = _bind_quote_verbatim(trimmed, page)
        if evidence is not None:
            return {**evidence, "quote_normalization": "trailing_punctuation_dropped", "bound_quote": trimmed}
    if allow_elision and _ELLIPSIS.search(quote or ""):
        return _bind_elided_quote(quote, page)
    return None


_STRIPPED_NEGATION_PREFIX = re.compile(
    r"(?:切勿|不宜|不建议|不主张|不推荐|不看好|不支持|未见|并非|并未|难以|难言|难有|缺乏|缺少"
    r"|不要|不可|不得|不能|不会|不再|尚未|未曾|不|非|未|莫|勿|难|无|没|别)"
    r"(?:盲目|轻易|过分|过度|继续|急于|追高|追涨|杀跌|做多|做空|看多|看空|乐观|悲观|言底|言顶|有|见|能|可|宜|应|敢|再)?$"
)
_ELISION_CLAUSE_BREAK = re.compile(r"[。！？；;，,：:、]")


def _normalized_chain_map(
    chain: list[dict[str, Any]], mode: str,
) -> tuple[str, list[tuple[int, int]], str]:
    """Build ``(joined_norm, [(unit_idx, raw_chain_idx), ...], raw_chain)`` for exact offset tracking."""
    raw_parts: list[str] = []
    raw_units: list[int] = []
    for u_idx, unit in enumerate(chain):
        if u_idx:
            raw_parts.append("\n")
            raw_units.append(-1)
        txt = (unit.get("text") or "").strip()
        raw_parts.append(txt)
        raw_units.extend([u_idx] * len(txt))
    raw_chain = "".join(raw_parts)
    step_chars: list[str] = []
    step_meta: list[tuple[int, int]] = []
    for r_idx, ch in enumerate(raw_chain):
        u_idx = raw_units[r_idx]
        if u_idx < 0 or ch.isspace():
            continue
        if mode == "compact":
            mapped = ch
        elif mode == "binding":
            mapped = _normalize_kangxi(ch).translate(_BINDING_PUNCT)
        elif mode == "ocr_compact":
            mapped = ch.translate(_OCR_PUNCTUATION)
        else:  # "ocr_nfkc"
            mapped = normalize_binding_text(unicodedata.normalize("NFKC", ch)).translate(_OCR_PUNCTUATION)
        for out_ch in mapped:
            if not out_ch.isspace():
                step_chars.append(out_ch)
                step_meta.append((u_idx, r_idx))
    step_str = "".join(step_chars)
    if mode in ("ocr_compact", "ocr_nfkc"):
        dropped = {m.start() for m in _OCR_SEPARATORS.finditer(step_str)}
        if dropped:
            step_str = "".join(ch for i, ch in enumerate(step_chars) if i not in dropped)
            step_meta = [m for i, m in enumerate(step_meta) if i not in dropped]
    return step_str, step_meta, raw_chain


def _normalize_for_mode(text: str, mode: str) -> str:
    if mode == "compact":
        return compact_text(text)
    if mode == "binding":
        return normalize_binding_text(text)
    if mode == "ocr_compact":
        return _compact_ocr_quote(text)
    return _nfkc_ocr_quote(text)


def _clause_prefix_has_stripped_negation(raw_chain: str, prev_r_end: int, rk_start: int) -> bool:
    omitted = raw_chain[prev_r_end + 1 : rk_start]
    clause_omitted = compact_text(_ELISION_CLAUSE_BREAK.split(omitted)[-1])
    if clause_omitted:
        return bool(_STRIPPED_NEGATION_PREFIX.search(clause_omitted))
    clause_full = compact_text(_ELISION_CLAUSE_BREAK.split(raw_chain[:rk_start])[-1])
    return bool(_STRIPPED_NEGATION_PREFIX.search(clause_full))


def _native_elision_span_compatible(sub: list[dict[str, Any]]) -> bool:
    """Ensure all native blocks in an elided span stay in one column and reading order."""
    if not _native_blocks_compatible(sub):
        return False
    rows_geom: list[list[float]] = []
    for b in sub:
        bb = b.get("bbox")
        if not (isinstance(bb, (list, tuple)) and len(bb) >= 4):
            continue
        bx0, by0, bx1, by1, _, bh = _ocr_box_geom(bb)
        if rows_geom:
            px0, py0, px1, py1 = rows_geom[-1]
            ph = max(py1 - py0, 1e-6)
            if min(py1, by1) - max(py0, by0) >= .35 * min(ph, bh):
                rows_geom[-1] = [min(px0, bx0), min(py0, by0), max(px1, bx1), max(py1, by1)]
                continue
        rows_geom.append([bx0, by0, bx1, by1])
    for ra, rb in zip(rows_geom, rows_geom[1:]):
        ah, bh = max(ra[3] - ra[1], 1e-6), max(rb[3] - rb[1], 1e-6)
        if min(ra[2], rb[2]) - max(ra[0], rb[0]) <= 0:
            return False
        if rb[1] < ra[1] - .5 * min(ah, bh) or rb[1] - ra[3] > .15:
            return False
    return True


def _match_elided_on_chain(
    chain: list[dict[str, Any]],
    segments: list[str],
    *,
    modes: tuple[str, ...],
    id_key: str,
    is_native: bool,
    page_number: int,
) -> dict[str, Any] | None:
    for mode in modes:
        seg_norms = [_normalize_for_mode(s, mode) for s in segments]
        if any(len(sn) < _ELISION_MIN_SEGMENT for sn in seg_norms):
            continue
        joined, meta, raw_chain = _normalized_chain_map(chain, mode)
        if not joined:
            continue

        def _search(k: int, search_from: int, prev_u_end: int, prev_r_end: int, acc: list[tuple[int, int]]):
            needle = seg_norms[k]
            pos = joined.find(needle, search_from)
            while pos != -1:
                end = pos + len(needle) - 1
                u_start, r_start = meta[pos]
                u_end, r_end = meta[end]
                ok = True
                if is_native and not _native_elision_span_compatible(chain[u_start : u_end + 1]):
                    ok = False
                if ok and k > 0:
                    if u_start - prev_u_end > _ELISION_MAX_UNIT_GAP:
                        ok = False
                    elif _clause_prefix_has_stripped_negation(raw_chain, prev_r_end, r_start):
                        ok = False
                if ok:
                    next_acc = [*acc, (u_start, u_end)]
                    if k + 1 == len(seg_norms):
                        u_first, u_last = next_acc[0][0], next_acc[-1][1]
                        if u_last - u_first <= _ELISION_MAX_UNIT_GAP and (
                            not is_native or _native_elision_span_compatible(chain[u_first : u_last + 1])
                        ):
                            return next_acc
                    else:
                        res = _search(k + 1, end + 1, u_end, r_end, next_acc)
                        if res is not None:
                            return res
                pos = joined.find(needle, pos + 1)
            return None

        matched_spans = _search(0, 0, 0, -1, [])
        if matched_spans is not None:
            u_first, u_last = matched_spans[0][0], matched_spans[-1][1]
            hit_units = chain[u_first : u_last + 1]
            block_ids = [u[id_key] for u in hit_units]
            bboxes = [u["bbox"] for u in hit_units if u.get("bbox")]
            seg_meta = []
            for us, ue in matched_spans:
                span_ids = [chain[u][id_key] for u in range(us, ue + 1)]
                if is_native:
                    sk = "native_block" if len(span_ids) == 1 else "native_adjacent_blocks"
                else:
                    sk = "ocr_line" if len(span_ids) == 1 else "ocr_column_lines"
                seg_meta.append({"block_ids": span_ids, "source_kind": sk})
            return {
                "source_kind": "elided_quote_segments",
                "page_number": page_number,
                "block_ids": block_ids,
                "bboxes": bboxes,
                **({"bbox_union": _bbox_union(bboxes)} if bboxes else {}),
                "matched_text": "\n".join((u.get("text") or "").strip() for u in hit_units),
                "segments": seg_meta,
            }
    return None


def _non_watermark_native_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter repeated tall overlay watermarks (e.g. tiled broker logos) without touching unique blocks."""
    counts: dict[str, int] = {}
    for b in blocks:
        t = compact_text(b.get("text") or "")
        if 2 <= len(t) <= 12:
            counts[t] = counts.get(t, 0) + 1
    out: list[dict[str, Any]] = []
    for b in blocks:
        t = compact_text(b.get("text") or "")
        bb = b.get("bbox")
        if (
            counts.get(t, 0) >= 3
            and isinstance(bb, (list, tuple))
            and len(bb) >= 4
            and float(bb[3]) - float(bb[1]) >= .07
        ):
            continue
        out.append(b)
    return out


def _native_column_flows(blocks: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    clean = [
        b for b in _non_watermark_native_blocks(blocks)
        if isinstance(b.get("bbox"), (list, tuple)) and len(b["bbox"]) >= 4
    ]
    return _ocr_column_flows(clean) if len(clean) >= 2 else []


def _bind_native_column_flow(
    quote: str, blocks: list[dict[str, Any]], page_number: int, *, normalize_fn=compact_text,
) -> dict[str, Any] | None:
    needle = normalize_fn(quote)
    if len(needle) < 4:
        return None
    for flow in _native_column_flows(blocks):
        spans, parts, cursor = [], [], 0
        for b in flow:
            t = normalize_fn(b["text"])
            if t:
                spans.append((cursor, cursor + len(t), b))
                parts.append(t)
                cursor += len(t)
        pos = "".join(parts).find(needle)
        if pos == -1:
            continue
        end = pos + len(needle)
        hit = [b for s, e, b in spans if e > pos and s < end]
        if hit:
            bboxes = [b["bbox"] for b in hit]
            return {
                "source_kind": "native_multi_blocks" if len(hit) > 1 else "native_block",
                "page_number": page_number,
                "block_ids": [b["id"] for b in hit],
                "bboxes": bboxes,
                **({"bbox_union": _bbox_union(bboxes)} if len(hit) > 1 and all(bboxes) else {}),
                "matched_text": "\n".join(b["text"].strip() for b in hit),
            }
    return None


def _bind_elided_quote(quote: str, page: dict[str, Any]) -> dict[str, Any] | None:
    segments = [s.strip().strip(_TRAILING_SENTENCE_PUNCT + " \t\r\n") for s in _ELLIPSIS.split(quote)]
    segments = [s for s in segments if s]
    if not 2 <= len(segments) <= _ELISION_MAX_SEGMENTS:
        return None
    if any(len(compact_text(s)) < _ELISION_MIN_SEGMENT for s in segments):
        return None
    pno = page["page_number"]
    blocks = [b for b in page.get("blocks", []) if (b.get("text") or "").strip()]
    if blocks:
        for chain in ([blocks, *_native_column_flows(blocks)]):
            ev = _match_elided_on_chain(
                chain, segments, modes=("compact", "binding"), id_key="id", is_native=True, page_number=pno,
            )
            if ev is not None:
                return ev
    ocr_lines = [line for line in _page_ocr_lines(page) if not line.get("is_axis_tick")]
    if ocr_lines:
        groups: dict[Any, list[dict[str, Any]]] = {}
        for line in ocr_lines:
            groups.setdefault((line.get("roi_id"), line.get("roi_kind")), []).append(line)
        ocr_chains = [flow for group in groups.values() if len(group) >= 2 for flow in _ocr_column_flows(group)]
        ocr_chains += [[line] for line in ocr_lines]
        for chain in ocr_chains:
            ev = _match_elided_on_chain(
                chain, segments, modes=("compact", "ocr_compact", "ocr_nfkc"),
                id_key="ocr_id", is_native=False, page_number=pno,
            )
            if ev is not None:
                return ev
    return None


def _inline_view_table_blob(page: dict[str, Any]) -> str:
    parts: list[str] = []
    for tbl in page.get("inline_view_tables") or []:
        if not isinstance(tbl, list):
            continue
        for row in tbl:
            cells = row.get("cells") if isinstance(row, dict) else (row if isinstance(row, list) else [])
            for c in cells or []:
                if isinstance(c, dict) and c.get("text"):
                    parts.append(compact_text(c["text"]))
    return "".join(parts)


def _native_blocks_compatible(hit: list[dict[str, Any]], *, inline_table_blob: str = "") -> bool:
    """Reject splicing side-by-side blocks across a column or margin gutter on the same row."""
    for a, b in zip(hit, hit[1:]):
        ab, bb = a.get("bbox"), b.get("bbox")
        if not (isinstance(ab, (list, tuple)) and isinstance(bb, (list, tuple)) and len(ab) >= 4 and len(bb) >= 4):
            continue
        ax0, ay0, ax1, ay1, _, ah = _ocr_box_geom(ab)
        bx0, by0, bx1, by1, _, bh = _ocr_box_geom(bb)
        if min(ay1, by1) - max(ay0, by0) >= .35 * min(ah, bh):
            max_gap = .03
            if (
                inline_table_blob
                and min(ay1, by1) - max(ay0, by0) >= .5 * min(ah, bh)
                and compact_text(a.get("text") or "") in inline_table_blob
                and compact_text(b.get("text") or "") in inline_table_blob
            ):
                max_gap = .08
            if bx0 - ax1 > max_gap or ax0 - bx1 > .01:
                return False
        elif min(ax1, bx1) - max(ax0, bx0) <= 0:
            h_min = min(ah, bh)
            unindented_tail = (
                max(ah, bh) <= 1.25 * h_min
                and 0 < (ax0 - bx0) <= 3.5 * h_min
                and abs(ax0 - bx1) <= .5 * h_min
                and 0 <= (by0 - ay1) <= 2.2 * h_min
            )
            if not unindented_tail:
                return False
    return True


def _find_native_span(
    spans: list[tuple[int, int, dict[str, Any]]], joined: str, needle: str, *, inline_table_blob: str = "",
) -> list[dict[str, Any]] | None:
    pos = joined.find(needle)
    while pos != -1:
        end = pos + len(needle)
        hit = [b for s, e, b in spans if e > pos and s < end]
        if hit and _native_blocks_compatible(hit, inline_table_blob=inline_table_blob):
            return hit
        pos = joined.find(needle, pos + 1)
    return None


def _bind_quote_verbatim(
    quote: str,
    page: dict[str, Any],
) -> dict[str, Any] | None:
    """Bind a model-returned quote to exact native block(s) or OCR line(s) on the physical page."""
    q_clean = compact_text(quote)
    if len(q_clean) < 2:
        return None

    blocks = [b for b in page.get("blocks", []) if (b.get("text") or "").strip()]
    inline_blob = _inline_view_table_blob(page) if blocks else ""
    rejected_by_native_geom = False
    # 1) Single native block exact/whitespace-normalized match
    for b in blocks:
        b_clean = compact_text(b["text"])
        if q_clean in b_clean:
            return {
                "source_kind": "native_block",
                "page_number": page["page_number"],
                "block_ids": [b["id"]],
                "bboxes": [b["bbox"]],
                "matched_text": b["text"].strip(),
            }

    # 2) Adjacent native blocks on same page (e.g., wrapped paragraph or title+sentence)
    for i in range(len(blocks) - 1):
        pair = [blocks[i], blocks[i + 1]]
        combined = compact_text(blocks[i]["text"]) + compact_text(blocks[i + 1]["text"])
        if q_clean in combined:
            if not _native_blocks_compatible(pair, inline_table_blob=inline_blob):
                rejected_by_native_geom = True
                continue
            bboxes = [blocks[i]["bbox"], blocks[i + 1]["bbox"]]
            return {
                "source_kind": "native_adjacent_blocks",
                "page_number": page["page_number"],
                "block_ids": [blocks[i]["id"], blocks[i + 1]["id"]],
                "bboxes": bboxes,
                **({"bbox_union": _bbox_union(bboxes)} if all(bboxes) else {}),
                "matched_text": blocks[i]["text"].strip() + "\n" + blocks[i + 1]["text"].strip(),
            }

    # 3) OCR lines in reading order, preserving source geometry across wraps.
    ocr_evidence = _bind_ocr_quote(quote, page)
    if ocr_evidence:
        return ocr_evidence

    # 4) Table cells fallback
    for tbl in page.get("tables", []):
        for row in tbl.get("rows", []):
            row_txt = "".join(compact_text(c.get("text", "")) for c in row if isinstance(c, dict))
            if q_clean in row_txt:
                bboxes = [c["bbox"] for c in row if isinstance(c, dict) and c.get("bbox")]
                return {
                    "source_kind": "table_row",
                    "page_number": page["page_number"],
                    "block_ids": [tbl["id"]],
                    "bboxes": bboxes,
                    "matched_text": " | ".join((c.get("text") or "").strip() for c in row if isinstance(c, dict)),
                }

    # 5) Multi-block native reading-order span fallback (handles >2 blocks or multi-column PPT pages where sort=True interleaves)
    if blocks:
        spans: list[tuple[int, int, dict[str, Any]]] = []
        parts: list[str] = []
        cursor = 0
        for b in blocks:
            bc = compact_text(b["text"])
            if bc:
                spans.append((cursor, cursor + len(bc), b))
                parts.append(bc)
                cursor += len(bc)
        joined_clean = "".join(parts)
        hit = _find_native_span(spans, joined_clean, q_clean, inline_table_blob=inline_blob)
        if hit:
            bboxes = [b["bbox"] for b in hit]
            return {
                "source_kind": "native_multi_blocks",
                "page_number": page["page_number"],
                "block_ids": [b["id"] for b in hit],
                "bboxes": bboxes,
                **({"bbox_union": _bbox_union(bboxes)} if all(bboxes) else {}),
                "matched_text": "\n".join(b["text"].strip() for b in hit),
            }
        flow_ev = _bind_native_column_flow(quote, blocks, page["page_number"], normalize_fn=compact_text)
        if flow_ev is not None:
            return flow_ev
        if q_clean in joined_clean:
            rejected_by_native_geom = True

    # 5b) Safe punctuation- & Kangxi-radical-normalized verbatim fallback (preserves CJK, digits, +/- signs & native bboxes)
    q_norm = normalize_binding_text(quote)
    if len(q_norm) >= 2:
        for b in blocks:
            if q_norm in normalize_binding_text(b["text"]):
                return {
                    "source_kind": "native_block",
                    "page_number": page["page_number"],
                    "block_ids": [b["id"]],
                    "bboxes": [b["bbox"]],
                    "matched_text": b["text"].strip(),
                }
        for i in range(len(blocks) - 1):
            pair = [blocks[i], blocks[i + 1]]
            combined_norm = normalize_binding_text(blocks[i]["text"]) + normalize_binding_text(blocks[i + 1]["text"])
            if q_norm in combined_norm:
                if not _native_blocks_compatible(pair, inline_table_blob=inline_blob):
                    rejected_by_native_geom = True
                    continue
                bboxes = [blocks[i]["bbox"], blocks[i + 1]["bbox"]]
                return {
                    "source_kind": "native_adjacent_blocks",
                    "page_number": page["page_number"],
                    "block_ids": [blocks[i]["id"], blocks[i + 1]["id"]],
                    "bboxes": bboxes,
                    **({"bbox_union": _bbox_union(bboxes)} if all(bboxes) else {}),
                    "matched_text": blocks[i]["text"].strip() + "\n" + blocks[i + 1]["text"].strip(),
                }
        for tbl in page.get("tables", []):
            for row in tbl.get("rows", []):
                row_norm = "".join(normalize_binding_text(c.get("text", "")) for c in row if isinstance(c, dict))
                if q_norm in row_norm:
                    bboxes = [c["bbox"] for c in row if isinstance(c, dict) and c.get("bbox")]
                    return {
                        "source_kind": "table_row",
                        "page_number": page["page_number"],
                        "block_ids": [tbl["id"]],
                        "bboxes": bboxes,
                        "matched_text": " | ".join((c.get("text") or "").strip() for c in row if isinstance(c, dict)),
                    }
        if blocks:
            spans_n: list[tuple[int, int, dict[str, Any]]] = []
            parts_n: list[str] = []
            cursor_n = 0
            for b in blocks:
                bn = normalize_binding_text(b["text"])
                if bn:
                    spans_n.append((cursor_n, cursor_n + len(bn), b))
                    parts_n.append(bn)
                    cursor_n += len(bn)
            joined_norm = "".join(parts_n)
            hit_n = _find_native_span(spans_n, joined_norm, q_norm, inline_table_blob=inline_blob)
            if hit_n:
                bboxes = [b["bbox"] for b in hit_n]
                return {
                    "source_kind": "native_multi_blocks",
                    "page_number": page["page_number"],
                    "block_ids": [b["id"] for b in hit_n],
                    "bboxes": bboxes,
                    **({"bbox_union": _bbox_union(bboxes)} if all(bboxes) else {}),
                    "matched_text": "\n".join(b["text"].strip() for b in hit_n),
                }
            flow_ev_n = _bind_native_column_flow(quote, blocks, page["page_number"], normalize_fn=normalize_binding_text)
            if flow_ev_n is not None:
                return flow_ev_n
            if q_norm in joined_norm:
                rejected_by_native_geom = True

    # 6) Sorted full-page text fallback (never overrides an explicit cross-column block rejection)
    if not rejected_by_native_geom:
        page_clean = compact_text(page.get("text") or "")
        if q_clean in page_clean or (len(q_norm) >= 2 and q_norm in normalize_binding_text(page.get("text") or "")):
            return {
                "source_kind": "page_text_match",
                "page_number": page["page_number"],
                "block_ids": [],
                "bboxes": [],
                "matched_text": quote.strip(),
            }

    return None


def stable_item_id(prefix: str, pdf_sha256: str, page_number: int, payload: dict[str, Any]) -> str:
    """Deterministic content-addressed identifier owned by host code."""
    digest = hashlib.sha256(
        _hash({"pdf": pdf_sha256, "page": page_number, "payload": payload}).encode("utf-8")
    ).hexdigest()[:16]
    return f"{prefix}-{page_number}-{digest}"
