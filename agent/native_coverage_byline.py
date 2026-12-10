"""Resolve printed author cells split horizontally on a research report cover."""

import re

from . import native_claim_bylines as prior
from .historical_view_fields import _text
from .luna_digest_v2_labels import _clean_person_name
from .numbered_risk_product_scope import _paper_lines

_AUTHOR = re.compile(r"(?:作者|报告作者|执笔人|撰稿人|研究员)[：:]")
_TITLE = re.compile(r"日报|早报|周报|月报|策略报告|专题报告|早盘提示|期货研究报告")
_LICENSE = re.compile(r"(?:从业资格(?:证书|证)?(?:编号|号码|号)?|(?:投资|交易)咨询(?:从业)?(?:资格(?:证书|证)?|证书|证)(?:编号|号码|号)?)[：:]?")
_CERT = re.compile(r"[FZ]\d{7,9}", re.I)
_CONTACT = re.compile(r"联系人|联系方式|研究助理|分析师助理")
_OTHER_AUTHOR = re.compile(r"(?:作者|报告作者|执笔人|撰稿人|研究员)[：:]([\u3400-\u9fff]{2,4})(?:$|[（(])")


def _same_line(a, b):
    return abs((a["bbox"][1] + a["bbox"][3]) - (b["bbox"][1] + b["bbox"][3])) <= .013


def _split_signers(lines):
    result = []
    for label in lines:
        if not _AUTHOR.fullmatch(label["text"]):
            continue
        right = sorted((p for p in lines if p is not label and _same_line(p, label)
                        and -.003 <= p["bbox"][0] - label["bbox"][2] <= .15), key=lambda p: p["bbox"][0])
        if right and _clean_person_name(right[0]["text"]) == right[0]["text"] and right[0]["text"]:
            result.append((right[0]["text"], label, right[0]))
    return result


def _credential(lines, role, signer):
    nearby = [p for p in lines if role["bbox"][1] - .004 <= p["bbox"][1] <= role["bbox"][3] + .105]
    found = {}
    for label in nearby:
        if not _LICENSE.match(label["text"]):
            continue
        if _same_line(label, role):
            if label["bbox"][0] < signer["bbox"][2] - .003:
                continue
        elif abs(label["bbox"][0] - role["bbox"][0]) > .025:
            continue
        alongside = [p for p in nearby if p is not label and _same_line(p, label)
                     and -.003 <= p["bbox"][0] - label["bbox"][2] < .16]
        codes = _CERT.findall(label["text"])
        support = [label]
        if not codes and _LICENSE.fullmatch(label["text"]):
            text = min(alongside, key=lambda p: p["bbox"][0], default=None)
            if (text and _CERT.fullmatch(text["text"]) and
                    (_same_line(role, label) or abs(text["bbox"][0] - signer["bbox"][0]) <= .025)):
                codes, support = [text["text"]], [label, text]
        if not codes:
            continue
        if len(codes) != 1 or codes[0][0] in found:
            return None
        found[codes[0][0]] = support
    if set(found) != {"F", "Z"} or any(_CONTACT.search(p["text"]) for p in nearby if _same_line(p, signer)):
        return None
    return found["F"] + found["Z"]


def prove(row, physical, active):
    name = _text(row.get("attribution_name"))
    old = prior.prove(row, physical, active_pages=active)
    if old or row.get("attribution_kind") != "author" or not name or physical.rotation:
        return old
    page = physical.parent[0]
    if 1 not in active or page.rotation or _clean_person_name(name) != name or not 2 <= len(name) <= 4:
        return None
    lines = _paper_lines(page)
    titles = [line for line in lines if line["bbox"][1] <= .33 and len(re.sub(r"[A-Za-z]+", "", line["text"])) < 45
              and _TITLE.search(line["text"]) and not _CONTACT.search(line["text"])]
    entries = _split_signers(lines)
    if not titles or len(entries) != 1 or entries[0][0] != name:
        return None
    _, role, signer = entries[0]
    if any(_AUTHOR.fullmatch(line["text"]) and line != role or (
        (m := _OTHER_AUTHOR.search(line["text"])) and m[1] != name
    ) for line in lines):
        return None
    # Reject a second named signer even when the PDF contains only one role label.
    if any(line != signer and line != role and _same_line(line, signer)
           and _clean_person_name(line["text"]) == line["text"]
           for line in lines if line["bbox"][0] >= signer["bbox"][2] - .003):
        return None
    credentials = _credential(lines, role, signer)
    if not credentials:
        return None
    # A dossier of independent reports can also have a single author on its
    # first cover. Stop if any intervening page identifies another writer.
    for n in range(2, physical.number + 2):
        other = physical.parent[n-1]
        other_lines = _paper_lines(other)
        _, state, signatures = prior._resolver(other, [])
        if (state in {"multiple", "section_or_roster"} or
                any(e.get("codes") and e.get("name") not in (None, name) for e in signatures) or
                any(_AUTHOR.fullmatch(line["text"]) or _OTHER_AUTHOR.search(line["text"]) for line in other_lines)):
            return None
    return prior._proof("credentialed_split_cover_author", name, [page], [[titles[0], role, signer, *credentials]])
