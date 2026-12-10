"""Reproduce closed native research quotations from physical page geometry."""

import re

import pymupdf

from .bound_interval_claim import _literal_span
from .historical_explicit_price_conclusions import _table_contaminated
from .historical_view_fields import _proof, _text
from .native_claim_bylines import _visible
from .native_direction_claims import _continues_previous_page
from .native_driver_projection import painted_binding
from .native_source_scope_v3 import _product
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-family-paragraphs-v3"
_END = "。！？!?"
_NATIVE = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_HEADER = re.compile(r"^(?:【(?:观点及策略|基本面|观点|观点摘要|核心观点|供需分析|市场逻辑|基本逻辑|逻辑分析|供需|策略展望)】|"
                     r"(?:观点及策略|基本面|观点摘要|核心观点|供需分析|市场逻辑|基本逻辑|逻辑分析|供需展望)[:：]?)$")
_TITLE_PREFIX = re.compile(r"^([^：:。；]{1,18})[:：]")
_TITLE_BRACKET = re.compile(r"^【([^】]{1,18})】")
_TITLE_METRIC = re.compile(r"供需|基本面|供应|需求|库存|开工|产量|成本|利润|加工费|投产|累库|去库|检修|排产|消费|订单")
_TITLE_ASSERTION = re.compile(r"增|减|弱|强|累|去|升|降|缓|紧|松|过剩|改善|回落|维持|低迷|不足|复产|停产|好转|持稳")
_DEPENDENT = re.compile(r"^(?:而|但|不过|然而|相反|否则|反之|从而|所以|其中|因此|这(?:将|种|一)|其余|另外|另据|且|以及|同时|叠加)")
_OPEN = re.compile(r"^[，,、；;：:]|[，,、；;：:＋+]$|(?:同时|带动|推动|关注|预计|预期|因此|从而|使得|叠加|尽管|"
                   r"意味着|但仍|此外|另外|维持|保持|呈现|处于|趋于|正在)$")
_FIGURE = re.compile(r"^(?:图(?:表)?|表)\s*\d{1,3}(?:[：:.、．]|\s)")
_TOC = re.compile(r"^目录$|\.{3,}|…{2,}|^(?:第[一二三四五六七八九十]+章|章节目录)")
_CREDIT = re.compile(r"^[（(]?(?:来源|数据来源|资料来源|作者|撰写人|研究员|分析师|监制|免责声明|投资建议|交易策略|操作建议)[:：]")
_CITATION = re.compile(r"据.{1,22}(?:数据|透露|称|统计|报道|表示)|(?:人士|机构|专家|报告|数据显示|统计显示).{0,8}(?:称|指出|表示|预计|显示)")
_LOGIC = {"市场逻辑", "近期市场逻辑", "核心逻辑", "主要逻辑", "主要逻辑及价格区间", "重点逻辑", "核心判断"}
_NAME = {"品种", "商品品种", "期货品种"}
_SIDE = {"关注要点", "关注因素", "核心观点", "风险提示", "短期判断", "短期观点", "策略参考", "观点", "操作建议"}
_MARKER = re.compile(r"^[★☆◆●▪■□▶✓➢]+$")


def _height(line):
    return line["bbox"][3] - line["bbox"][1]


def _line_order(printed, glyphs):
    matched = []
    for glyph in glyphs:
        x0, y0, x1, y1 = glyph["bbox"]
        options = [i for i, line in enumerate(printed) if abs(line["bbox"][1] - y0) <= .004
                   and line["bbox"][0] - .003 <= x0 and x1 <= line["bbox"][2] + .003
                   and glyph["text"] in line["text"]
                   and abs(line["bbox"][3] - y1) <= .006]
        if len(options) != 1:
            return None
        matched.append(options[0])
    if not matched or len(set(matched)) != len(matched):
        return None
    return [printed[i] for i in matched]


def _sufficient(text):
    trimmed = text.rstrip(_END)
    return 5 <= len(trimmed) <= 440 and not (_OPEN.search(trimmed) or _TOC.search(trimmed)
                                            or _FIGURE.search(trimmed) or _CREDIT.search(trimmed))


def _title_product(line):
    label = _TITLE_BRACKET.match(line["text"]) or _TITLE_PREFIX.match(line["text"])
    if not label:
        return None
    return _product(label[1])


def _body_col(left, right):
    a, b = left["bbox"], right["bbox"]
    span = min(a[2] - a[0], b[2] - b[0])
    return abs(a[0] - b[0]) <= .048 and min(a[2], b[2]) - max(a[0], b[0]) >= .65 * span


def _graphical_title(physical, printed, lines, quote, target):
    if len(lines) != 1:
        return None
    line, = lines
    text = line["text"]
    match = _TITLE_BRACKET.match(text) or _TITLE_PREFIX.match(text)
    body = text[match.end():] if match else text
    if (not _sufficient(text) or _title_product(line) != target or not _TITLE_METRIC.search(body)
            or not _TITLE_ASSERTION.search(body) or not (quote == text or quote == body)):
        return None
    following = min((p for p in printed if p["bbox"][1] >= line["bbox"][3] - .001 and _body_col(p, line)),
                    key=lambda item: item["bbox"][1], default=None)
    if (following and not text.endswith(tuple(_END)) and not _title_product(following)
            and not (_HEADER.fullmatch(following["text"]) or _FIGURE.match(following["text"]))
            and following["bbox"][1] - line["bbox"][3] < .65 * _height(line)):
        return None
    peers = []
    for other in printed:
        if other is line or not _body_col(other, line):
            continue
        token = _title_product(other)
        if (token and token != target and _sufficient(other["text"]) and
                abs(_height(other) - _height(line)) <= .004
                and .005 < abs(other["bbox"][1] - line["bbox"][1]) <= .09):
            peers.append(other)
    if not peers:
        # An isolated display title needs different typography and a clear
        # body increment, not a sentence clipped from a run-in paragraph.
        if (not following or line["bbox"][1] > .37 or _height(line) < 1.3 * _height(following)
                or following["bbox"][1] - line["bbox"][3] <= .45 * _height(line)):
            return None
        peers = [following]
    anchors = _visible(physical, [line, min(peers, key=lambda p: abs(p["bbox"][1] - line["bbox"][1]))])
    return (text, {"kind": "isolated_product_digest_title", "lines": anchors}) if anchors else None


def _row_grid(physical, printed, glyphs, quote, target):
    lower_y = min(g["bbox"][1] for g in glyphs)
    higher_y = max(g["bbox"][3] for g in glyphs)
    headers = []
    for name in printed:
        if name["text"] not in _NAME or name["bbox"][3] >= lower_y:
            continue
        companions = [line for line in printed if abs(line["bbox"][1] - name["bbox"][1]) <= .005
                      and name["bbox"][2] < line["bbox"][0]]
        logic = [line for line in companions if line["text"] in _LOGIC]
        others = [line for line in companions if line["text"] in _SIDE]
        if len(logic) == 1 and others and name["bbox"][2] < logic[0]["bbox"][0]:
            headers.append((name, logic[0], min(others, key=lambda line: line["bbox"][0])))
    if not headers:
        return None
    name, logic, side = max(headers, key=lambda group: group[0]["bbox"][1])
    width, height = physical.rect.width, physical.rect.height
    vertical, horizontal = [], []
    for drawing in physical.get_drawings():
        if (drawing.get("stroke_opacity") or 0) < .1:
            continue
        for item in drawing["items"]:
            if item[0] != "l":
                continue
            p1, p2 = item[1:3]
            x0, x1 = sorted((p1.x / width, p2.x / width))
            y0, y1 = sorted((p1.y / height, p2.y / height))
            if x1 - x0 <= .0012 and y0 <= lower_y + .002 and y1 >= higher_y - .002:
                vertical.append((x0 + x1) / 2)
            elif y1 - y0 <= .0012 and x0 <= name["bbox"][0] and x1 >= logic["bbox"][2]:
                horizontal.append((y0 + y1) / 2)
    col_left = max((x for x in vertical if name["bbox"][2] < x < logic["bbox"][0]), default=None)
    col_right = min((x for x in vertical if logic["bbox"][2] < x <= side["bbox"][0]), default=None)
    if col_right is None:
        col_right = min((x for x in vertical if logic["bbox"][2] < x <= side["bbox"][0] + .001), default=None)
    if col_left is None or col_right is None:
        return None
    if any(not (col_left + .001 <= g["bbox"][0] <= g["bbox"][2] <= col_right - .001) for g in glyphs):
        return None
    row_top = max((y for y in horizontal if name["bbox"][3] <= y <= lower_y - .001), default=None)
    row_bottom = min((y for y in horizontal if higher_y + .001 <= y), default=None)
    if row_top is None or row_bottom is None or not .014 <= row_bottom - row_top <= .21:
        return None
    label = [line for line in printed if row_top <= line["bbox"][1] and line["bbox"][3] <= row_bottom
             and abs(name["bbox"][0] - line["bbox"][0]) <= .048 and line["bbox"][2] <= col_left
             and not _MARKER.fullmatch(line["text"])]
    if len(label) != 1 or _product(label[0]["text"]) != target:
        return None
    rect = pymupdf.Rect((col_left + .001) * width, (row_top + .001) * height,
                        (col_right - .001) * width, (row_bottom - .001) * height)
    literal = _text(physical.get_textbox(rect))
    if literal != quote or not _sufficient(literal):
        return None
    anchors = _visible(physical, [name, logic, label[0]])
    if not anchors:
        return None
    return literal, {"kind": "complete_ruled_logic_cell", "lines": anchors, "product": target,
                     "cell_bbox": [round(x, 7) for x in (col_left, row_top, col_right, row_bottom)]}


def _window(lines, printed, quote, physical):
    first, last = lines[0], lines[-1]
    if any(not _body_col(a,b) or not -.003 <= b["bbox"][1] - a["bbox"][3] <= max(.026, 1.6 * _height(a))
           for a,b in zip(lines, lines[1:])):
        return None
    selected = "".join(line["text"] for line in lines)
    if selected.count(quote) != 1:
        return None
    before, _, after = selected.partition(quote)
    previous = max((p for p in printed if p["bbox"][3] <= first["bbox"][1] + .001 and _body_col(p, first)),
                   key=lambda p:p["bbox"][3], default=None)
    following = min((p for p in printed if p["bbox"][1] >= last["bbox"][3] - .001 and _body_col(p, last)),
                    key=lambda p:p["bbox"][1], default=None)
    caption = min((p for p in printed if _FIGURE.match(p["text"])
                   and last["bbox"][3] < p["bbox"][1] <= last["bbox"][3] + .075
                   and min(p["bbox"][2], last["bbox"][2]) - max(p["bbox"][0], last["bbox"][0]) > .036),
                  key=lambda p:p["bbox"][1], default=None)
    if caption and (not following or caption["bbox"][1] < following["bbox"][1]):
        following = caption
    if not before and not previous and first["bbox"][1] <= .16 and _continues_previous_page(physical):
        return None
    if before and _CITATION.search(re.split(r"[。！？!?]", before.rstrip(_END))[-1]):
        return None
    start = bool(before.endswith(tuple(_END)) or _HEADER.fullmatch(before))
    if not before and previous:
        start = (previous["text"].endswith(tuple(_END)) or bool(_HEADER.fullmatch(previous["text"])))
    if not before and not previous and physical.number == 0 and .065 <= first["bbox"][1] <= .35:
        start = True
    if not start:
        return None
    supports = [previous] if not before and previous else []
    if quote.endswith(tuple(_END)):
        if _DEPENDENT.match(after or (following["text"] if following else "")):
            return None
        anchors = _visible(physical, supports) if supports else []
        return (quote, {"kind": "closed_same_column_sentence", "lines": anchors}) if anchors is not None else None
    if after:
        match = re.match(r"[^。！？!?]{0,150}[。！？!?]", after)
        if match and not _DEPENDENT.match(after) and not _DEPENDENT.match(after[match.end():]) and _sufficient(quote + match[0]):
            anchors = _visible(physical, supports) if supports else []
            if anchors is not None:
                return quote + match[0], {"kind": "restored_same_line_punctuation", "lines": anchors}
        return None
    if (not following or _DEPENDENT.match(following["text"])
            or not (_FIGURE.match(following["text"]) or _HEADER.fullmatch(following["text"]))):
        return None
    if following["bbox"][1] - last["bbox"][3] < .55 * _height(last):
        return None
    anchors = _visible(physical, [*supports, following])
    return (quote, {"kind": "closed_body_before_caption_or_section", "lines": anchors}) if anchors else None


def quoted_paragraph(row, page, physical, target):
    """Return (literal, exact binding, archived binding, page proof), or None."""
    number = row.get("page_number")
    evidence = row.get("evidence") or {}
    quote = _text(row.get("quote"))
    if (physical.rotation or number != physical.number + 1 or number != page.get("page_number")
            or evidence.get("source_kind") not in _NATIVE or not _sufficient(quote) or _DEPENDENT.match(quote)):
        return None
    archived = _proof(row, page, evidence)
    if not archived:
        return None
    ink = painted_binding(physical, archived, quote)
    if not ink:
        return None
    glyphs, printed = ink["literal_lines"], _paper_lines(physical)
    selected = _line_order(printed, glyphs)
    cell = _row_grid(physical, printed, glyphs, quote, target)
    if cell:
        text, geometry = cell
    elif selected and not _table_contaminated(archived, page):
        boundary = _graphical_title(physical, printed, selected, quote, target) or _window(selected, printed, quote, physical)
        if not boundary:
            return None
        text, geometry = boundary
    else:
        return None
    raw = row["quote"] if text == quote else _literal_span(text, page)
    if not raw:
        return None
    bound = archived if text == quote else _proof({**row, "quote": raw}, page)
    if not bound or not set(bound["block_ids"]) & set(archived["block_ids"]):
        return None
    proven = ink if text == quote else painted_binding(physical, bound, raw)
    if not proven:
        return None
    return raw, bound, archived, {"version": VERSION, "page_number": number, **geometry,
                                   "quote_lines": proven["literal_lines"]}
