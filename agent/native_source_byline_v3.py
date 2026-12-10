"""Recover author credentials from the original report or continued section."""

import re

from . import native_claim_bylines as previous
from .native_coverage_byline import prove as prior_coverage_byline
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_SYNONYMS, _clean_person_name
from .luna_digest_v2_router import detect_page_products
from .native_inline_chapter_scope import _heading
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-source-byline-v3"
_PERSON = r"[\u3400-\u9fff]{2,4}"
_ORG = r"[\u3400-\u9fff]{2,18}(?:期货|研究院|研究所|研究部|咨询部|研发部|研究中心|研究|研究团队)"
_DEPARTMENT = r"[\u3400-\u9fff]{2,12}期货(?:投资咨询部|研究咨询部|研究院|研究所)"
_F_LICENSE = r"(?:期货)?(?:从业|执业)(?:资格)?(?:证书|证)?(?:编号|号)?[:：]?F\d{6,9}"
_Z_LICENSE = r"(?:期货)?(?:投资|交易)咨询(?:从业|资格)?(?:证书|证)?(?:编号|号)?[:：]?Z\d{6,9}"
_F = re.compile(_F_LICENSE, re.I)
_Z = re.compile(_Z_LICENSE, re.I)
_ROLE = re.compile(rf"^(?P<role>撰写人|报告作者|作者|研究员|分析师)[:：](?P<name>{_PERSON})(?=(?:期货)?从业|$)")
_DESK = re.compile(rf"^(?P<desk>{_DEPARTMENT})[:：]?(?P<name>{_PERSON})$")
_BARE_AUTHOR = re.compile(rf"^(?:本报告作者|报告作者|作者|撰写人|研究员|分析师)[:：](?P<name>{_PERSON})(?:$|(?:期货)?从业)")
_REPORT_TITLE = re.compile(r"早报|日报|周报|月报|早评|晨报|每日早盘观察|期货研究报告|年度报告|策略报告")
_COLLECTION = re.compile(r"合订|汇编|合集|合刊")
_NOTICE = re.compile(r"联系人|研究助理|助理研究员|分析师助理|审核|校对|数据来源|资料来源")
_END_CREDIT = re.compile(
    rf"^[（(](?:姓名[:：])?(?P<name>{_PERSON})(?:期货)?(?:投资|交易)咨询(?:证号|号)[:：]?(?P<license>Z\d{{6,9}})"
    r"[；;，,]?(?:以上)?观点仅供参考[，,](?:不作为(?:入市|买卖)依据|不构成(?:交易|投资)建议)[）)]"
)
_CONTINUATION = re.compile(r"^(?:【(?:交易策略|策略建议|策略推荐|逻辑分析|交易逻辑)】|"
                           r"[123一二三][．.、](?:单边|套利|期权)[:：])")
_PREPARER = re.compile(rf"^(?:本(?:研究)?报告由(?P<name>{_ORG})(?:独立)?(?:编制|撰写|制作))(?:[。；;，,]|$)")
_ISSUE_DATE = re.compile(r"^20\d{2}(?:年|[-./])\d{1,2}(?:月|[-./])\d{1,2}日?$")
_LETTER = r"[A-Za-z][A-Za-z0-9._+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,8}"
_Z_MASTHEAD_LICENSE = r"(?:期货)?(?:投资|交易)咨询(?:从业)?(?:资格)?(?:证书|证)?(?:编号|号)?[:：]?Z\d{6,9}"
_Z_MASTHEAD = re.compile(_Z_MASTHEAD_LICENSE, re.I)
_Z_INLINE_WRITER = re.compile(rf"^(?P<name>{_PERSON}){_Z_MASTHEAD_LICENSE}(?:{_LETTER})?$", re.I)
_Z_DESK_CONTACT = re.compile(r"^(?:联系人|联络人|通讯联系人|研究助理|助理研究员|分析师助理|客户经理|责任编辑|审核)[:：]?")
_DESK_BODY = re.compile(r"^(?:【(?:基本面跟踪|基本面分析|核心观点)|报告导读[:：])")


def _proof(rule, name, pages_and_lines):
    anchors = []
    for page, lines in pages_and_lines:
        painted = previous._visible(page, lines)
        if not painted:
            return None
        anchors.extend(painted)
    return {"version": VERSION, "rule": rule, "name": name,
            "support_pages": sorted({line["page_number"] for line in anchors}), "lines": anchors}


def _valid_name(name):
    return re.fullmatch(_PERSON, name) and _clean_person_name(name) == name


def _local_title(lines):
    return [line for line in lines if line["bbox"][1] < .49 and len(line["text"]) < 76
            and _REPORT_TITLE.search(line["text"]) and not _NOTICE.search(line["text"])]


def _title_product(line, target):
    return target in detect_page_products({"text": line["text"]})


def _folio_signature(physical, lines, name, target):
    authors = [(line, match) for line in lines if not _NOTICE.search(line["text"])
               and (match := _ROLE.match(line["text"])) and _F.search(line["text"]) and _Z.search(line["text"])]
    if not authors or {match["name"] for _, match in authors} != {name}:
        return None
    if any((match := _BARE_AUTHOR.match(line["text"])) and match["name"] != name
           for line in lines if not _NOTICE.search(line["text"])):
        return None
    titles = _local_title(lines)
    if not titles:
        return None
    heading = min(titles, key=lambda line: line["bbox"][1])
    chosen = min(authors, key=lambda entry: entry[0]["bbox"][1])
    if chosen[1]["role"] not in {"撰写人", "报告作者", "作者"} and not _title_product(heading, target):
        return None
    if len({_Z.search(line["text"])[0] for line, _ in authors}) != 1:
        return None
    return _proof("original_folio_credentialed_writer", name, [(physical, [heading, chosen[0]])])


def _chapter(line):
    heading = _heading(line)
    if heading:
        return heading[0]
    text = line["text"]
    if re.fullmatch(r"【[^】]{2,14}】[^：。]{1,22}(?:早报|日报|早评)[（(][^）)]{5,16}[）)]", text):
        products = set(detect_page_products({"text": text}))
        if len(products) == 1:
            product, = products
            return product
    return None


def _section_title(line, main_left):
    heading = _heading(line)
    if not heading:
        return _chapter(line)
    product, kind, prefix = heading
    if kind == "bracket" and line["text"][prefix:]:
        if line["bbox"][0] <= main_left + .06 and line["bbox"][3] - line["bbox"][1] < .022:
            return None
    return product


def _display_product(line):
    left, top, right, bottom = line["bbox"]
    heading = _heading(line)
    if (heading and heading[1] == "colon" and len(line["text"]) > heading[2]
            and .12 <= top <= .39 and bottom - top >= .020 and .37 <= (left + right) / 2 <= .65):
        return heading[0]
    return None


def _dated_product_masthead(row, physical, lines, name, target):
    """Bind the only credentialed author within the claim's printed issue masthead."""
    evidence = row.get("evidence") or {}
    boxes = evidence.get("bboxes")
    if not boxes:
        return None
    start, end = min(b[1] for b in boxes), max(b[3] for b in boxes)
    titles = [(line, product) for line in lines if (product := _display_product(line))]
    if len(titles) != 1 or titles[0][1] != target:
        return None
    title = titles[0][0]
    dates = [line for line in lines if line["bbox"][3] < title["bbox"][1] and _ISSUE_DATE.fullmatch(line["text"])]
    if len(dates) != 1:
        return None
    band = [line for line in lines if .022 <= line["bbox"][1] - title["bbox"][3] <= .155]
    signatures = []
    for line in band:
        if _Z_DESK_CONTACT.search(line["text"]):
            return None
        inline = _Z_INLINE_WRITER.fullmatch(line["text"])
        if inline and _valid_name(inline["name"]):
            signatures.append((inline["name"], [line]))
        elif _Z_MASTHEAD.fullmatch(line["text"]):
            left, top, _, _ = line["bbox"]
            adjacent = [other for other in band if abs(other["bbox"][1] - top) <= .006
                        and .004 <= left - other["bbox"][2] <= .135 and _valid_name(other["text"])]
            if len(adjacent) != 1:
                return None
            signatures.append((adjacent[0]["text"], [adjacent[0], line]))
    if len(signatures) != 1 or signatures[0][0] != name:
        return None
    _, credits = signatures[0]
    bottom = max(line["bbox"][3] for line in credits)
    bodies = [line for line in lines if bottom < line["bbox"][1] <= bottom + .11 and _DESK_BODY.match(line["text"])]
    if len(bodies) != 1:
        return None
    in_title = (all(title["bbox"][0] - .003 <= box[0] <= box[2] <= title["bbox"][2] + .003
                    and title["bbox"][1] - .003 <= box[1] <= box[3] <= title["bbox"][3] + .003 for box in boxes)
                and _text(row.get("quote")) in title["text"])
    if not in_title and (start < bodies[0]["bbox"][3] - .003 or end <= bottom):
        return None
    if not in_title and any(
        bodies[0]["bbox"][3] < line["bbox"][1] < end
        and (other := _chapter(line)) not in (None, target)
        for line in lines
    ):
        return None
    return _proof("dated_product_section_with_adjacent_consulting_credential", name,
                  [(physical, [dates[0], title, *credits, bodies[0]])])


def _overflow_footer(row, physical, lines, name, target, active):
    number = physical.number + 1
    boxes = (row.get("evidence") or {}).get("bboxes")
    if not boxes or number + 1 not in active or number >= len(physical.parent):
        return None
    top, bottom = min(b[1] for b in boxes), max(b[3] for b in boxes)
    if bottom < .67:
        return None
    main_left = min(b[0] for b in boxes)
    anchors = [(line, product) for line in lines if line["bbox"][3] <= top + .002
               and (product := _section_title(line, main_left))]
    if not anchors:
        return None
    title, owner = max(anchors, key=lambda pair: pair[0]["bbox"][1])
    if owner != target or top - title["bbox"][3] > .50:
        return None
    if any(title["bbox"][1] < line["bbox"][1] and (
            _END_CREDIT.match(line["text"]) or (_chapter(line) not in (None, target))
    ) for line in lines):
        return None
    following = physical.parent[number]
    if following.rotation:
        return None
    next_lines = _paper_lines(following)
    signatures = [(line, signature) for line in next_lines if line["bbox"][1] <= .43
                  and (signature := _END_CREDIT.match(line["text"]))]
    if not signatures:
        return None
    footer, signature = signatures[0]
    if signature["name"] != name or not all(abs(box[0] - footer["bbox"][0]) <= .064 for box in boxes):
        return None
    lead = [line for line in next_lines if line["bbox"][3] <= footer["bbox"][1] + .001]
    if any(_chapter(line) or _REPORT_TITLE.search(line["text"]) for line in lead):
        return None
    continuity = [line for line in lead if _CONTINUATION.search(line["text"])
                  and abs(line["bbox"][0] - footer["bbox"][0]) <= .032]
    if not continuity:
        return None
    return _proof("continued_section_signed_on_next_folio", name, [(physical, [title]), (following, [continuity[-1], footer])])


def _cover_desk(physical, name, target, active):
    if 1 not in active:
        return None
    cover = physical.parent[0]
    if cover.rotation:
        return None
    lines = _paper_lines(cover)
    titles = [line for line in _local_title(lines) if not _COLLECTION.search(line["text"])]
    if not titles or any(_COLLECTION.search(line["text"]) for line in lines[:10]):
        return None
    signers = [(line, match) for line in lines if (match := _DESK.fullmatch(line["text"]))]
    if len(signers) != 1:
        return None
    signer, match = signers[0]
    credited = match["name"]
    if name not in {credited, signer["text"]} or not _valid_name(credited):
        return None
    near = [line for line in lines if line["bbox"][1] >= signer["bbox"][3] - .003
            and line["bbox"][1] <= signer["bbox"][3] + .17
            and abs(line["bbox"][0] - signer["bbox"][0]) <= .08]
    f = [line for line in near if _F.fullmatch(line["text"])]
    z = [line for line in near if _Z.fullmatch(line["text"])]
    if len(f) != 1 or len(z) != 1:
        return None
    for n in range(1, physical.number + 1):
        if n + 1 not in active:
            return None
        body = _paper_lines(physical.parent[n])
        if any(_COLLECTION.search(line["text"]) for line in body[:8]):
            return None
        if any(
            _END_CREDIT.match(line["text"])
            or ((m := _DESK.fullmatch(line["text"]) or _BARE_AUTHOR.match(line["text"])) and m["name"] != credited)
            for line in body
        ):
            return None
    heading = min(titles, key=lambda line: line["bbox"][1])
    if not _title_product(heading, target):
        own = [line for line in _paper_lines(physical) if _chapter(line) == target]
        if not own:
            return None
        return _proof("single_credentialed_desk_with_separate_product_heading", name,
                      [(cover, [heading, signer, f[0], z[0]]), (physical, [own[0]])])
    return _proof("single_credentialed_desk_report_signer", name, [(cover, [heading, signer, f[0], z[0]])])


def _institution(physical, name, active):
    number = physical.number + 1
    pages = range(max(number, len(physical.parent) - 3), len(physical.parent) + 1)
    pattern = re.compile(rf"^(?:本(?:研究)?报告由{re.escape(name)}(?:独立)?(?:编制|撰写|制作)|(?:编制单位|报告编制|报告撰写)[:：]{re.escape(name)})(?:[。；;，,]|$)")
    found = []
    for n in pages:
        if n not in active:
            continue
        page = physical.parent[n-1]
        lines = _paper_lines(page)
        for line in lines:
            if pattern.match(line["text"]) and not page.rotation:
                found.append((page, [line]))
    if len(found) != 1 or any(n not in active for n in range(number, found[0][0].number + 2)):
        return None
    if any(_COLLECTION.search(line["text"]) for line in _paper_lines(physical.parent[0])[:12]):
        return None
    for n in range(number + 1, found[0][0].number + 2):
        next_lines = _paper_lines(physical.parent[n - 1])
        if _local_title(next_lines) and any(_BARE_AUTHOR.match(line["text"]) for line in next_lines[:16]):
            return None
        if any((match := _PREPARER.match(line["text"])) and match["name"] != name for line in next_lines):
            return None
    return _proof("explicit_original_report_institutional_preparer", name, found)


def prove_extended_byline(row, physical, active):
    """V3-only fallback returning visible original lines and all support folios."""
    name = _text(row.get("attribution_name"))
    number = physical.number + 1
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    if row.get("attribution_kind") != "author" or not name or physical.rotation or row.get("page_number") != number or number not in active:
        return None
    if re.fullmatch(_ORG, name):
        return _institution(physical, name, active)
    if _valid_name(name):
        lines = _paper_lines(physical)
        signed = _folio_signature(physical, lines, name, target) or _overflow_footer(row, physical, lines, name, target, active)
        if signed:
            return signed
    if _valid_name(name) or _DESK.fullmatch(name):
        cover = _cover_desk(physical, name, target, active)
        if cover:
            return cover
    if _valid_name(name):
        return _dated_product_masthead(row, physical, lines, name, target)
    return None


def prove(row, physical, active):
    """V3 dispatch keeps every previously supported author proof."""
    return prior_coverage_byline(row, physical, active) or prove_extended_byline(row, physical, active)
