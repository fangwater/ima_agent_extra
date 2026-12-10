"""Bind explicit writer credits to the original folio they enclose."""

import re

from .native_claim_bylines import _proof, _visible
from .native_coverage_byline import _credential, _split_signers
from .native_original_context_v4 import native_literal_lines
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-author-layouts-v4.1"
_STRATEGY = re.compile(r"[\u3400-\u9fff]{2,12}产业链日度策略[A-Za-z]*")
_TITLE = re.compile(r"[\u3400-\u9fff]{2,12}产业日报")
_CREDIT = re.compile(r"^(?:撰写人|作者|研报作者|报告作者|撰稿人|编写人|执笔人|研究员|分析师)[:：]")
_NAME = r"([\u3400-\u9fff]{2,4})"
_LICENSES = r"(F\d{7,8})"
_CONSULTING = r"(Z\d{7,8})"
_WRITER = re.compile(
    rf"撰写人[:：]{_NAME}从业资格证号[:：]{_LICENSES}投资咨询从业证书号[:：]{_CONSULTING}"
)
_RESEARCHER = re.compile(
    rf"研究员[:：]{_NAME}期货从业资格号[:：]?{_LICENSES}期货投资咨询从业证书号[:：]?{_CONSULTING}"
)


def _repeated_credit(physical, lines, name, literal):
    """Require matching licenses above and below the quoted analysis."""
    titles = [line for line in lines if _TITLE.fullmatch(line["text"])]
    credits = [line for line in lines if _CREDIT.match(line["text"])]
    if len(titles) != 1 or len(credits) != 2:
        return None
    title = titles[0]
    header, footer = sorted(credits, key=lambda line: line["bbox"][1])
    writer = _WRITER.fullmatch(header["text"])
    researcher = _RESEARCHER.fullmatch(footer["text"])
    if not writer or not researcher or writer[1] != name or writer.groups() != researcher.groups():
        return None
    if not (
        title["bbox"][3] < header["bbox"][1] <= .18
        and footer["bbox"][1] >= .45
        and abs(footer["bbox"][0] - header["bbox"][0]) <= .02
    ):
        return None

    if any(
        line["bbox"][1] <= header["bbox"][3] or line["bbox"][3] >= footer["bbox"][1]
        for line in literal
    ):
        return None
    anchors = _visible(physical, [title, header, footer])
    if not anchors:
        return None
    return {"version": VERSION, "rule": "matching_writer_and_researcher_credits",
            "name": name, "support_pages": [physical.number + 1], "lines": anchors}


def _continued_summary(physical, lines, name, literal):
    cover = physical.parent[0]
    if cover.rotation:
        return None
    cover_lines = _paper_lines(cover)
    titles, repeated = [
        [line for line in pool if line["bbox"][1] <= .08 and _STRATEGY.fullmatch(line["text"])]
        for pool in (cover_lines, lines)
    ]
    if len(titles) != 1 or titles != repeated:
        return None
    column = [line for line in cover_lines if abs(line["bbox"][0] - literal[0]["bbox"][0]) <= .01]
    summary = [line for line in column if .08 <= line["bbox"][1] <= .12 and line["text"] == "摘要"]
    if len(summary) != 1 or any(line["bbox"][0] < .40 for line in literal):
        return None
    body = [line for line in lines if abs(line["bbox"][0] - summary[0]["bbox"][0]) <= .01]
    if (
        column[-1]["bbox"][1] < .85
        or column[-1]["text"].endswith(tuple("。！？；"))
        or not body
        or body[0]["bbox"][1] > .12
        or not body[0]["text"].startswith(("，", "、"))
    ):
        return None
    entries = _split_signers(cover_lines)
    if len(entries) != 1 or entries[0][0] != name:
        return None
    _, role, signer = entries[0]
    if role["text"] not in {"作者：", "作者:"} or any(
        line != role and _CREDIT.match(line["text"]) for line in (*cover_lines, *lines)
    ):
        return None
    if any(
        line != signer and line["bbox"][0] >= signer["bbox"][2] - .003
        and abs(line["bbox"][1] - signer["bbox"][1]) <= .006
        and re.fullmatch(_NAME, line["text"])
        for line in cover_lines
    ):
        return None
    credentials = _credential(cover_lines, role, signer)
    if not credentials:
        return None
    proof = _proof("credentialed_author_on_continued_strategy_summary", name, [cover, physical],
                   [[titles[0], summary[0], role, signer, *credentials, column[-1]], [*repeated, body[0]]])
    return {**proof, "version": VERSION} if proof else None


def prove(row, physical, active):
    """Resolve bounded original-page credits without changing the attribution."""
    number = physical.number + 1
    name = row.get("attribution_name")
    quote = row.get("quote")
    single = number == 1 and physical.parent.page_count == 1
    continued = number == 2 and 1 in active
    if (
        row.get("attribution_kind") != "author"
        or row.get("page_number") != number
        or number not in active
        or physical.rotation
        or not (single or continued)
        or not isinstance(name, str)
        or not re.fullmatch(_NAME, name)
        or not isinstance(quote, str)
        or not quote.strip()
    ):
        return None
    lines = _paper_lines(physical)
    if not any(_TITLE.fullmatch(line["text"]) if single else _STRATEGY.fullmatch(line["text"])
               for line in lines):
        return None
    literal = native_literal_lines(physical, row.get("evidence") or {}, quote)
    if not literal:
        return None
    if single:
        return _repeated_credit(physical, lines, name, literal)
    return _continued_summary(physical, lines, name, literal)
