"""Bind a named claim author to a visibly printed signature in the same PDF."""

import re

from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_SYNONYMS, _clean_person_name
from .luna_digest_v2_router import detect_page_products
from .native_line_visibility import native_line_visibility
from .numbered_risk_product_scope import _paper_lines
from .printed_outlook_logic import _PaintedPage
from .report_byline import BYLINE_VERSION, CERT, resolve_byline

VERSION = "native-claim-bylines-v1"
_PERSON = r"[\u3400-\u9fff]{2,4}"
_ROLE = r"(?:本报告作者|研报作者|报告作者|作者|撰写人|报告执笔|(?:资深|首席|高级)?(?:研究员|分析师))"
_REPORT_ROLE = re.compile(r"^(?:本报告作者|研报作者|报告作者|作者|撰写人|报告执笔)[:：]")
_PERSON_ROLE = re.compile(rf"^{_ROLE}[:：](?P<name>{_PERSON})(?=[:：FZS(（]|(?:期货)?(?:从业|执业|投资咨询|交易咨询)|$)")
_PERSON_CERT = re.compile(rf"^(?P<name>{_PERSON})[（(](?:交易咨询号[:：]?)?Z\d{{6,9}}[）)]$")
_CREDIT = re.compile(r"联系人|研究助理|分析师助理|审校|复核|审核|校对|团队介绍|免责声明|信息来源|数据来源")
_FOOTER = re.compile(
    rf"^[（(](?:姓名[:：])?(?P<name>{_PERSON})(?:期货)?(?:投资|交易)咨询(?:证号|号)[:：]?Z\d{{6,9}}"
    r"[；;，,]?(?:以上)?观点仅供参考[，,](?:不作为(?:入市|买卖)依据|不构成(?:交易|投资)建议)[）)]$"
)
_TITLE = re.compile(r"日报|早报|周报|周度报告|日报观点|月报|早评|晨评|日报观察|早盘观察|策略展望|投资策略|专题报告|季报")
_HEADING = re.compile(r"^【[^】]{2,12}】[^。]*$|^(?:[^。；，：:]{2,13})(?:早评|日报|周报)$")
_ISSUE = r"20\d{2}(?:[-./]|年)\d{1,2}(?:[-./]|月)\d{1,2}日?"
_INSTITUTE = re.compile(r"^[\u3400-\u9fff]{3,24}(?:期货|研究院|研究所|研究部|咨询部|中心|研究)$")
_AUTHORED_ORG = r"(?:报告编制[:：]|研究报告编制[:：]|报告撰写[:：]|编制单位[:：]|撰写机构[:：])"
_COMPOUND = re.compile(
    rf"^(?P<publisher>[\u3400-\u9fff]{{2,10}}期货)"
    rf"(?P<department>研究咨询部|投资咨询部|研究所|研究院)(?P<person>{_PERSON})$"
)
_COMMITMENT = "独立、客观地出具本报告。本报告清晰准确地反映了本人的研究观点。"
_DESK_PERSON = re.compile(
    rf"^[\u3400-\u9fff]{{2,16}}(?:期货研究所|期货研究院|研究咨询部)(?P<name>{_PERSON})"
    r"[（(](?:从业编号|从业资格号|执业编号)[:：]F\d{6,9}[；;，,]"
    r"(?:投资咨询号|交易咨询号|投资咨询证号)[:：]Z\d{6,9}[）)]$"
)



def _visible(page, lines):
    if not lines:
        return None
    painted = lines if all(native_line_visibility(page, lines)) else _PaintedPage(page).lines(lines)
    return [{**line, "page_number": page.number + 1} for line in painted] if painted else None


def _proof(rule, name, pages, lines):
    checked = []
    for page, anchors in zip(pages, lines, strict=True):
        visible = _visible(page, anchors)
        if not visible:
            return None
        checked.extend(visible)
    return {"version": VERSION, "resolver_version": BYLINE_VERSION, "rule": rule,
            "name": name, "support_pages": sorted({line["page_number"] for line in checked}), "lines": checked}


def _resolver(page, products):
    evidence, decision = [], {}
    name, _, _ = resolve_byline([page.get_text()], products, _clean_person_name, evidence=evidence, decision=decision)
    return name, decision.get("status"), evidence


def _locate(lines, text):
    exact = [line for line in lines if line["text"] == _text(text)]
    return exact[0] if len(exact) == 1 else None


def _signature_anchors(signature, lines):
    labels = [signature["signature_text"]]
    labels.extend(label for label in (signature.get("credential_lines") or ()) if CERT.search(label))
    if signature.get("following_credential_line"):
        labels.append(signature["following_credential_line"])
    unique = list(dict.fromkeys(_text(label) for label in labels))
    anchors = [_locate(lines, label) for label in unique]
    return anchors if anchors and all(anchors) else None


def _title_lines(lines, target=None):
    headings = [line for line in lines if line["bbox"][1] <= .48 and len(line["text"]) <= 95
                and _TITLE.search(line["text"]) and not _CREDIT.search(line["text"])]
    if target:
        headings = [line for line in headings if set(detect_page_products({"text": line["text"]})) == {target}]
    return headings


def _personal_inline(lines):
    for line in lines:
        text = line["text"]
        if not _CREDIT.search(text):
            match = _FOOTER.fullmatch(text) or _PERSON_CERT.fullmatch(text) or _PERSON_ROLE.match(text)
            if match:
                yield match["name"], line


def _scoped_person(row, page, lines, name):
    boxes = (row.get("evidence") or {}).get("bboxes")
    if not boxes:
        return None
    top = min(box[1] for box in boxes)
    bottom = max(box[3] for box in boxes)
    signed = [(candidate, line) for candidate, line in _personal_inline(lines) if _FOOTER.fullmatch(line["text"])]
    following = [(candidate, line) for candidate, line in signed if bottom <= line["bbox"][1] <= bottom + .46]
    if following:
        candidate, footer = following[0]
        intervening = [
            line for line in lines if bottom + .01 < line["bbox"][1] < footer["bbox"][1]
            and _HEADING.fullmatch(line["text"]) and _TITLE.search(line["text"])
            and detect_page_products({"text": line["text"]})
        ]
        if candidate == name and not intervening and all(abs(box[0] - footer["bbox"][0]) < .055 for box in boxes):
            return _proof("captioned_section_signature", name, [page], [[footer]])
        return None
    resolved, status, signatures = _resolver(page, [row.get("target_product")])
    ordinary = list(_personal_inline(lines))
    explicit = [line for candidate, line in ordinary if candidate == name and _REPORT_ROLE.match(line["text"])]
    if (len(explicit) == 1 and {candidate for candidate, _ in ordinary} == {name}
            and resolved == name and status == "resolved" and explicit[0]["bbox"][1] <= .30):
        return _proof("explicit_report_author_on_claim_page", name, [page], [explicit])
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    headings = [line for line in _title_lines(lines, target) if line["bbox"][1] < top]
    if not headings or {candidate for candidate, _ in ordinary} - {name} or status != "resolved" or resolved != name:
        return None
    matched = [signature for signature in signatures if signature.get("name") == name and signature.get("codes")]
    if len(matched) != 1:
        return None
    anchors = _signature_anchors(matched[0], lines)
    if not anchors:
        return None
    return _proof("product_heading_and_unique_page_signature", name, [page], [[headings[0], *anchors]])


def _cover_person(row, page, cover, cover_lines, name):
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    target_titles = _title_lines(cover_lines, target)
    report_titles = _title_lines(cover_lines)
    resolved, status, signatures = _resolver(cover, [target])
    inline = [(candidate, line) for candidate, line in _personal_inline(cover_lines)
              if _PERSON_ROLE.match(line["text"])]
    competitors = {entry.get("name") for entry in signatures if entry.get("name")} | {n for n, _ in inline}
    if competitors - {name} or status in {"multiple", "section_or_roster", "unreadable_signature"}:
        return None
    anchors = None
    tied = [signature for signature in signatures if signature.get("name") == name and signature.get("codes")]
    if resolved == name and len(tied) == 1:
        anchors = _signature_anchors(tied[0], cover_lines)
    if not anchors:
        singles = [line for candidate, line in inline if candidate == name and CERT.search(line["text"])]
        if len(singles) == 1:
            anchors = singles
    if not anchors or min(line["bbox"][1] for line in anchors) > .90:
        return None
    credited_report = any(_REPORT_ROLE.match(line["text"]) for line in anchors)
    if not credited_report:
        # A dated publication header and its adjacent two-code desk signature
        # explicitly credit the report, including a market-sector daily.
        for line in anchors:
            desk = _DESK_PERSON.fullmatch(line["text"])
            if desk and desk["name"] == name and any(
                re.search(_ISSUE, title["text"]) and 0 < line["bbox"][1] - title["bbox"][3] <= .08
                for title in report_titles
            ):
                credited_report = True
                break
    titles = (target_titles or report_titles) if credited_report else target_titles
    if not titles:
        return None
    if page.number != cover.number:
        doc = page.parent
        for other in doc:
            if other.number == cover.number:
                continue
            other_name, state, entries = _resolver(other, [])
            authors = {entry["name"] for entry in entries if entry.get("name") and entry.get("codes")}
            # A cover signature does not disambiguate a specific report in a collection.
            if (other_name and other_name != name) or authors - {name} or state == "section_or_roster":
                return None
    return _proof("unique_report_cover_author" if credited_report else "single_product_cover_signature",
                  name, [cover], [[titles[0], *anchors]])


def _institution(row, page, lines, name):
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    names = re.escape(name)
    authored = re.compile(
        rf"^(?:{_AUTHORED_ORG}{names}|本报告(?:由|系){names}(?:独立)?(?:编制|撰写|制作))[。]?$"
    )
    explicit = [line for line in lines if authored.fullmatch(line["text"]) and not _CREDIT.search(line["text"])]
    if len(explicit) == 1:
        return _proof("explicit_institutional_author", name, [page], [explicit])
    dated = [
        line for line in lines if line["bbox"][1] <= .25
        and re.fullmatch(rf"(?:{_ISSUE}[|｜·丨/]{names}|{names}[|｜·丨/]{_ISSUE})", line["text"])
    ]
    titles = _title_lines(lines, target)
    person, state, signatures = _resolver(page, [])
    if len(dated) == len(titles) == 1 and not person and state == "unresolved" and not signatures:
        return _proof("dated_institutional_masthead_and_product_report", name, [page], [[dated[0], titles[0]]])
    return None


def _compound_cover(row, cover, lines, match):
    publisher, department, person = match["publisher"], match["department"], match["person"]
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    titles = _title_lines(lines, target)
    masthead = _locate(lines, publisher + "研究报告")
    signer = _locate(lines, department + person)
    if not signer or not masthead or len(titles) != 1:
        return None
    credential = [
        line for line in lines if line["text"].startswith(("执业资格证号", "执业资格证书编号"))
        and CERT.search(line["text"]) and signer["bbox"][3] < line["bbox"][1] <= signer["bbox"][3] + .085
        and abs(line["bbox"][0] - signer["bbox"][0]) < .09
    ]
    if len(credential) != 1:
        return None
    if any(candidate != person for candidate, _ in _personal_inline(lines)):
        return None
    return _proof("department_and_credentialed_cover_signer", match[0], [cover],
                  [[masthead, titles[0], signer, credential[0]]])


def _endmatter_person(physical, name, active_pages):
    doc = physical.parent
    signatures = []
    for number in range(max(physical.number + 1, len(doc) - 4), len(doc)):
        page = doc[number]
        if active_pages is not None and number + 1 not in active_pages:
            continue
        if _COMMITMENT not in _text(page.get_text()):
            continue
        lines = _paper_lines(page)
        declaration = [line for line in lines if _COMMITMENT in line["text"]]
        credited = [(person, line) for person, line in _personal_inline(lines)
                    if _REPORT_ROLE.match(line["text"])]
        person, state, resolved = _resolver(page, [])
        if not credited or len(credited) != 1 or credited[0][0] != name or state != "resolved" or person != name:
            continue
        matches = [entry for entry in resolved if entry.get("name") == name and len(entry.get("codes") or ()) >= 2]
        if len(matches) == 1 and len(declaration) == 1:
            anchors = _signature_anchors(matches[0], lines)
            if anchors and credited[0][1]["bbox"][3] <= declaration[0]["bbox"][1]:
                signatures.append((page, [*anchors, declaration[0]]))
    if len(signatures) != 1:
        return None
    for page in doc:
        if page.number == signatures[0][0].number:
            continue
        _, _, entries = _resolver(page, [])
        if any(entry.get("name") and entry["name"] != name and entry.get("codes") for entry in entries):
            return None
    signed, anchors = signatures[0]
    return _proof("report_author_commitment_and_credentials", name, [signed], [anchors])


def prove(row, physical, active_pages=None):
    """Return one-based support pages and painted lines for a named author."""
    name = _text(row.get("attribution_name"))
    if row.get("attribution_kind") != "author" or not name or physical.rotation:
        return None
    number = physical.number + 1
    if row.get("page_number") != number or active_pages is not None and number not in active_pages:
        return None
    lines = _paper_lines(physical)
    if _INSTITUTE.fullmatch(name):
        return _institution(row, physical, lines, name)
    cover_allowed = active_pages is None or 1 in active_pages
    if match := _COMPOUND.fullmatch(name):
        if not cover_allowed:
            return None
        cover = physical if number == 1 else physical.parent[0]
        return _compound_cover(row, cover, lines if number == 1 else _paper_lines(cover), match)
    if not re.fullmatch(_PERSON, name) or name in {"作者", "研究员", "分析师", "撰写人"}:
        return None
    scoped = _scoped_person(row, physical, lines, name)
    if scoped:
        return scoped
    if cover_allowed:
        cover = physical if number == 1 else physical.parent[0]
        credited = _cover_person(row, physical, cover, lines if number == 1 else _paper_lines(cover), name)
        if credited:
            return credited
    return _endmatter_person(physical, name, active_pages)
