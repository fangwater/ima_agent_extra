"""Validate a cover's explicit referral to its author's information and declaration."""
import re

from .interior_report_byline import _CODES, _only
from .numbered_risk_product_scope import _paper_lines
from .printed_outlook_logic import _PaintedPage

VERSION = "referred-author-appendix-v2"
_REFERENCE = "请阅读文末作者信息、作者声明、免责条款"


def _paint(page, lines):
    if not lines or any(line is None for line in lines):
        return None
    proof = _PaintedPage(page).lines(lines)
    return [{**line, "page_number": page.number + 1} for line in proof] if proof else None


def prove(doc, signer, cert):
    if len(doc) < 3 or not re.fullmatch(r"F[0-9]{6,9}/Z[0-9]{6,9}", cert or ""):
        return None
    native = [page.get_text() for page in doc]
    texts = ["".join(page.split()) for page in native]
    if ("请阅读文末作者信息、作者声明、免责条款" not in texts[0] or "宝城期货" not in texts[0]
            or texts[-1].count("作者声明") != 1 or "独立、客观地出具本报告" not in texts[-1]
            or "宝城期货" not in texts[-1] or texts[-2].count("姓名："+signer) != 1
            or sum(t.count("姓名：") + t.count("姓名:") for t in texts) != 1
            or set(_CODES.findall("\n".join(native + texts))) != set(cert.split("/"))):
        return None
    # A page-count denominator and sequential folios bind both appendix leaves to this cover.
    if any(not re.search(rf"(?<![0-9]){n}/{len(doc)}(?![0-9])", t) for n,t in enumerate(texts,1)):
        return None
    cover, card, end = (_paper_lines(doc[n]) for n in (0,len(doc)-2,len(doc)-1))
    def line(lines, predicate):
        return _only([v for v in lines if predicate(v["text"])])
    start = line(cover, lambda t: t.startswith("请阅读文末作者信息"))
    if not start:
        return None
    parts = [start]
    if start["text"].rstrip("。") != _REFERENCE:
        same_column = [a for a in cover if abs(a["bbox"][0]-start["bbox"][0]) < .006
                       and start["bbox"][1] < a["bbox"][1] <= start["bbox"][1]+.038]
        if not same_column or (start["text"]+same_column[0]["text"]).rstrip("。") != _REFERENCE:
            return None
        parts.append(same_column[0])
    cover_proof = _paint(doc[0], parts)
    f,z = cert.split("/")
    card_lines=[line(card,lambda t: t=="姓名："+signer),line(card,lambda t: t=="从业资格证号："+f),
                line(card,lambda t: t=="投资咨询证号："+z)]
    if not all(card_lines):
        return None
    boxes=[x["bbox"] for x in card_lines]
    if not (boxes[0][1] < boxes[1][1] < boxes[2][1] < boxes[0][1]+.13):
        return None
    card_proof = _paint(doc[-2],card_lines)
    declaration = _paint(doc[-1], [line(end,lambda t:t=="作者声明"),line(end,lambda t:"独立、客观地出具本报告" in t),
                                   line(end,lambda t:"宝城期货版权所有" in t)])
    if cover_proof and card_proof and declaration:
        return {"rule_version": VERSION, "cover":cover_proof,"signature":card_proof,"declaration":declaration,
                "page_count":len(doc),"name":signer,"cert":cert}
