"""Resolve a single report analyst from bounded PDF signature blocks."""

from __future__ import annotations

import json
import re
from collections import defaultdict

# Bump when signature evidence or selection changes. Unreadable PDFs stay retryable.
PREVIOUS_BYLINE_VERSION = "byline-v2.14"
BYLINE_VERSION = "byline-v2.15"


def native_cache_version(products, *, version=BYLINE_VERSION):
    # The resolver uses the report product set only to distinguish scoped signatures.
    return (
        version
        + "/"
        + json.dumps(
            sorted(set(products or [])), ensure_ascii=False, separators=(",", ":")
        )
    )


CERT = re.compile(r"(?<![A-Za-z0-9])(?:[FZ][0-9]{6,9}|S[0-9]{13})(?![A-Za-z0-9])")
_NAME = r"[\u4e00-\u9fff]{2,4}"
_ROLE = r"(?:首席|资深|高级)?(?:分析师|研究员)"
_SIGNATURE = re.compile(
    rf"(?:^|(?:研究所|研究部|研发中心|咨询部|有限公司)[ ·：:]*)"
    rf"(?:【撰写人】[^（）\n]{{0,16}}?公司\s*)?"
    rf"(?P<name>{_NAME})\s*(?:"
    rf"[（(](?:{_ROLE}|(?:期货)?(?:投资咨询|交易咨询|从业资格|从业编号)|[FZS]\d)"
    rf"|\s*[—–-][\u4e00-\u9fff]{{0,6}}{_ROLE}"
    rf"|\s+(?:(?:期货)?(?:投资咨询|交易咨询|执业编号|从业资格|从业编号)|{_ROLE})"
    rf"|\s*[:：]\s*(?:期货)?(?:从业|执业|投资咨询|交易咨询)"
    rf")"
)
_LABELED = re.compile(
    rf"(?:{_ROLE}|姓名|作者|撰写人)\s*[:：]\s*({_NAME})(?![\u4e00-\u9fff])"
)
_CERT_LINE = re.compile(
    r"^(?:(?:期货|证券)?(?:投资咨询|交易咨询|执业|从业|登记|注册|资格|编号|证书|编码|号码|分析师|证|号|咨询|师|：|:|\s))*[FZS]\d"
)
_CONTACT = re.compile(r"联系人|研究助理|分析师助理|责任编辑|联络人")
_FOLLOWING_PERSON_ROLE = re.compile(r"(?:联系人|研究助理|分析师助理|责任编辑|联络人|审核|复核|审校|校对)")
_NAMED_CONTACT = re.compile(
    rf"(?:{_NAME}\s*[（(][^（）()]*?(?:联系人|研究助理|分析师助理|责任编辑|联络人)[）)]"
    rf"|(?:联系人|研究助理|分析师助理|责任编辑|联络人)\s*[:：]\s*{_NAME})"
)
_DIRECTORY = re.compile(
    r"(?:^|\n)\s*(?:[\u4e00-\u9fff]{0,12}团队介绍|[\u4e00-\u9fff]{0,12}分析师团队[：:]|姓名\s+执业编号\s+投资咨询号)"
)
_SECTION = re.compile(r"^[（(]\s*分析师\s*[:：]")
_TEAM = re.compile(
    r"(?:[\u4e00-\u9fff]{2,8}期货)?"
    r"(?P<team>研究中心\s*[\u4e00-\u9fff]{1,6}团队|[\u4e00-\u9fff]{1,6}研究团队)"
    r"(?:\s*20\d{2}[/.-]\d{1,2}[/.-]\d{1,2})?"
)
_F_LABEL = r"(?:期货\s*)?从业资格\s*(?:证号|号)?"
_Z_LABEL = r"投资咨询\s*(?:从业\s*)?(?:资格|证书号)"
_F_CODE = r"F[0-9]{6,9}"
_Z_CODE = r"Z[0-9]{6,9}"
_BILINGUAL_CREDENTIALS = re.compile(
    rf"(?P<name>{_NAME})\s+[A-Za-z]+(?:[-' ][A-Za-z]+){{1,4}}\s+"
    rf"从业资格号\s*Qualification\s+No\.?\s*[:：]\s*(?P<f>{_F_CODE})\s+"
    rf"投资咨询号\s*Consulting\s+No\.?\s*[:：]\s*(?P<z>{_Z_CODE})"
)
_BILINGUAL_RESEARCH_HEADER = "中信期货国际化研究 | CITIC Futures International Research"
_BILINGUAL_PLATFORM = re.compile(
    r"CITIC Futures International (?:Service Platform|Research English Website)\s*[:：]\s*"
    r"https://internationalservice\.citicsf\.com/?"
)
_QUANT_RESEARCHER = re.compile(rf"量化研究员\s*(?P<name>{_NAME})")
_QUANT_MOTTO = re.compile(r"Integrity\s+Integration\s+Innovation\s+Excellence")
_QUANT_PHONE = re.compile(r"联系电话\s*[:：]\s*\d{3,4}-\d{7,8}")
_QUANT_EMAIL = re.compile(r"邮箱\s*[:：]\s*[\w.+-]+@cindasc\.com", re.IGNORECASE)
_EXACT_CONSULT_CODE = re.compile(rf"交易咨询证号\s*[:：]\s*(?P<z>{_Z_CODE})")
_DUAL_DATE = re.compile(
    rf"(?:20\d{{2}}年\d{{1,2}}月\d{{1,2}}日)\s+(?P<name>{_NAME})\s+"
    rf"{_F_LABEL}\s*[:：]\s*(?P<f>{_F_CODE})\s+"
    rf"{_Z_LABEL}\s*[:：]\s*(?P<z>{_Z_CODE})"
)
_DUAL_ROLE = re.compile(
    rf"(?:研究分析师|分析师|研究员)\s*[:：]\s*(?P<name>{_NAME})\s*[（(]\s*"
    rf"{_F_LABEL}\s*[:：]\s*(?P<f>{_F_CODE})\s*[；;，,]\s*"
    rf"{_Z_LABEL}\s*[:：]\s*(?P<z>{_Z_CODE})\s*[）)]"
)
_DUAL_SHAPED = re.compile(rf"^(?:研究分析师|分析师|研究员)\s*[:：]\s*{_NAME}\s*[（(]")
_PHONE_DUAL = re.compile(
    rf"^(?P<name>{_NAME})\s+\d{{3,4}}-\d{{7,8}}\s+"
    rf"从业编号\s*[:：]\s*(?P<f>{_F_CODE})\s+"
    rf"投资咨询号\s*[:：]\s*(?P<z>{_Z_CODE})$"
)
_JOINED_LABELED_CERT = re.compile(
    rf"^(?:作者|研究员|分析师)\s*[:：]\s*(?P<name>{_NAME})"
    rf"(?:从业资格号|从业编号|执业编号)\s*[:：]\s*(?P<f>{_F_CODE})"
    rf"(?:\s+投资咨询号\s*[:：]\s*(?P<z>{_Z_CODE}))?"
)
_INSTITUTE_PERSON = re.compile(
    rf"^(?:[\u4e00-\u9fff]{{2,8}}期货)?研究所\s*[:：]\s*(?P<name>{_NAME})$"
)
_SPACED_CONSULT_CERT = re.compile(
    r"^(?:交易咨询|投资咨询)[\u4e00-\u9fff]{0,8}号\s*[:：]\s*Z(?:\s*[0-9]){7,9}$"
)
_CENTER_PERSON = re.compile(
    rf"^[\u4e00-\u9fff]{{1,8}}研究中心\s*[:：]\s*(?P<name>{_NAME})$"
)
_CENTER_DUAL_CERT = re.compile(
    rf"^从业资格证号\s*[:：]\s*(?P<f>{_F_CODE})\s+"
    rf"投资咨询证号\s*[:：]\s*(?P<z>{_Z_CODE})$"
)
_JOINED_NAME_F = re.compile(
    rf"^(?P<name>{_NAME})从业资格证号\s*[:：]\s*(?P<f>{_F_CODE})$"
)
_Z_CERT_LINE = re.compile(rf"^投资咨询证号\s*[:：]\s*(?P<z>{_Z_CODE})$")
_DEPARTMENT_SIGNER = re.compile(rf"^[\u4e00-\u9fff]{{2,8}}期货投资咨询部\s+(?P<name>{_NAME})$")
_PRINTED_F = rf"(?:期货\s*)?从业(?:资格(?:证?号)?|资|证号)"
_PRINTED_Z = rf"(?:(?:交易|投资)咨询(?:资格)?(?:证号|证|号)|咨询证号)"
_STANDALONE_F = re.compile(rf"{_PRINTED_F}\s*[:：]\s*(?P<f>{_F_CODE})")
_STANDALONE_Z = re.compile(rf"{_PRINTED_Z}\s*[:：]\s*(?P<z>{_Z_CODE})")
_AUTHOR_ZF = re.compile(
    rf"作者\s*[:：]\s*(?P<name>{_NAME})咨询证号\s*[:：]\s*(?P<z>{_Z_CODE})\s+"
    rf"从业证号\s*[:：]\s*(?P<f>{_F_CODE})"
    rf"(?:\s+邮箱\s*[:：]\s*[\w.+-]+@[\w.-]+)?"
)
_AUTHOR_F = re.compile(rf"作者\s*[:：]\s*(?P<name>{_NAME})从业证号\s*[:：]\s*(?P<f>{_F_CODE})")
_COMMITMENT_SIGNER = re.compile(rf"研究员\s*[:：]\s*(?P<name>{_NAME})")
_UNREADABLE_NAME = r"第{2,4}"
_UNREADABLE_SIGNATURE = re.compile(rf"(?:{_ROLE}|作者|撰写人)\s*[:：]\s*({_UNREADABLE_NAME})$")
_PHONE_FIELD = re.compile(r"电\s*话\s*[:：]\s*(?:(?:\d{3,4}-)?\d{7,11})?")
_EMAIL_FIELD = re.compile(r"邮\s*箱\s*[:：]\s*")
_EMAIL_VALUE = r"[\w.+-]+\s*@[\w.-]+"
_MIDDLE_NAME_CREDENTIALS = re.compile(
    rf"(?m)^姓名\s*[:：]\s*{_NAME}\s*\n"
    rf"(?:[\u4e00-\u9fff]{{2,12}}投资咨询部\s*\n)?"
    rf"从业资格证号\s*[:：]\s*{_F_CODE}\s*\n"
    rf"投资咨询证号\s*[:：]\s*{_Z_CODE}\s*$"
)


def has_middle_signature(text):
    """Qualify a penultimate page with one complete personal signature block."""
    return bool(_MIDDLE_NAME_CREDENTIALS.search(text) and not _DIRECTORY.search(text))


def _competing_signature(line):
    if not _DUAL_SHAPED.match(line):
        return False
    if re.search(rf"(?:{_F_LABEL}\s*[:：]\s*{_Z_CODE}|{_Z_LABEL}\s*[:：]\s*{_F_CODE})", line):
        return True
    if not re.search(_F_LABEL + r"\s*[:：]|" + _Z_LABEL + r"\s*[:：]", line):
        return False
    codes = CERT.findall(line)
    if len({code[0] for code in codes}) != len(set(codes)):
        return True
    if not re.search(r"[；;]", line):
        return False
    # Keep the established unlabelled and ordinary single-credential routes.
    return (
        len(codes) > 1
        or bool(re.search(r"[；;、]\s*[\u4e00-\u9fff]{2,4}(?:\s*[（(]|\s*$)", line))
        or bool(re.search(r"[；;]", line) and re.search(r"[FZ]\d", line))
    )


def parse_explicit_dual_credentials(line):
    """Accept only a complete, single-person F then Z signature line."""
    line = line.strip()
    match = _DUAL_DATE.fullmatch(line) or _DUAL_ROLE.fullmatch(line)
    if not match:
        return None
    return match["name"], [match["f"], match["z"]]


def _printed_dual_block(lines, i, page_index):
    """Recognize complete printed F/Z blocks before looser byline patterns."""
    line = lines[i]
    following = lines[i + 1:i + 9]
    if signer := _AUTHOR_ZF.fullmatch(line):
        return signer["name"], [signer["f"], signer["z"]], 1, "author_joined_dual"
    if (signer := _AUTHOR_F.fullmatch(line)) and following:
        if z := _STANDALONE_Z.fullmatch(following[0]):
            return signer["name"], [signer["f"], z["z"]], 2, "author_joined_dual"
    if page_index == 0 and i < 15 and len(following) >= 3:
        if signer := _DEPARTMENT_SIGNER.fullmatch(line):
            f = _STANDALONE_F.fullmatch(following[0])
            z = _STANDALONE_Z.fullmatch(following[1])
            if f and z and re.fullmatch(r"联系方式\s*[:：]\s*\d{3,4}-\d{7,8}", following[2]):
                return signer["name"], [f["f"], z["z"]], 4, "department_dual_credentials"
    if (signer := _COMMITMENT_SIGNER.fullmatch(line)) and len(following) >= 5:
        if not _PHONE_FIELD.fullmatch(following[0]):
            return None
        contact = following[1:]
        if re.fullmatch(r"(?:\d{3,4}-)?\d{7,11}", contact[0]):
            contact = contact[1:]
        email = re.match(rf"(?:邮\s*箱\s*[:：]\s*)?{_EMAIL_VALUE}(?P<split>\s+期)?$", contact[0]) if contact else None
        if not email and len(contact) >= 2 and _EMAIL_FIELD.fullmatch(contact[0]):
            contact = contact[1:]
            email = re.fullmatch(rf"{_EMAIL_VALUE}(?P<split>\s+期)?", contact[0])
        if email and len(contact) >= 4 and contact[3] == "作者承诺":
            f_line = ("期" if email["split"] else "") + contact[1]
            f = _STANDALONE_F.fullmatch(f_line)
            z = _STANDALONE_Z.fullmatch(contact[2])
            if f and z:
                return signer["name"], [f["f"], z["z"]], len(following) - len(contact) + 5, "commitment_dual_credentials"
    return None


_NOT_NAMES = {
    "姓名",
    "日报",
    "周报",
    "月报",
    "年报",
    "行业",
    "晨会纪要",
    "主要观点",
    "期货日报",
    "维持评级",
    "成员介绍",
    "简介",
    "观点荟萃",
    "日期",
    "品种",
    "职务",
    "职责",
    "行情",
    "金融",
    "金融工程",
    "投资评级",
    "执业编号",
    "分析师",
    "研究员",
    "联系人",
    "资格证号",
    "投资要点",
    "核心观点",
    "金属",
    "有色金属",
    "基础化工",
    "免责声明",
    "证券分析",
    "证券分析师",
    "撰写人",
}


def is_person_candidate(name):
    return bool(
        name
        and not re.fullmatch(_UNREADABLE_NAME, name)
        and name not in _NOT_NAMES
        and not name.endswith(
            (
                "日报",
                "早报",
                "周报",
                "月报",
                "年报",
                "季报",
                "分析师",
                "研究员",
                "评级",
                "团队",
                "期评",
                "介绍",
                "国债",
                "有色组",
                "黑色组",
                "金属组",
            )
        )
    )


def _cover_research_signatures(lines):
    """Identify the rows in two source layouts with a dedicated cover byline block."""
    signatures = {}
    if _BILINGUAL_RESEARCH_HEADER in lines:
        for end, line in enumerate(lines):
            if not _BILINGUAL_PLATFORM.fullmatch(line):
                continue
            start = end
            while start and _BILINGUAL_CREDENTIALS.fullmatch(lines[start - 1]):
                start -= 1
            if start and re.search(r"Qualification\s+No|Consulting\s+No|联系人", lines[start - 1]):
                continue
            for i in range(start, end):
                match = _BILINGUAL_CREDENTIALS.fullmatch(lines[i])
                signatures[i] = (match["name"], [match["f"], match["z"]], "bilingual_research_cover", start, end + 1)
    for i in range(1, len(lines) - 3):
        signer = _QUANT_RESEARCHER.fullmatch(lines[i])
        if not signer or not _QUANT_MOTTO.fullmatch(lines[i - 1]):
            continue
        code = _EXACT_CONSULT_CODE.fullmatch(lines[i + 1])
        if code and _QUANT_PHONE.fullmatch(lines[i + 2]) and _QUANT_EMAIL.fullmatch(lines[i + 3]):
            signatures[i] = (signer["name"], [code["z"]], "quant_research_cover", i - 1, i + 4)
    return signatures


def resolve_byline(pages, products, clean_name, *, evidence=None, decision=None, native=True,
                   version=BYLINE_VERSION):
    """Each input is one text rendition of one page. Never bind across renditions."""
    found = defaultdict(set)
    scopes = defaultdict(set)
    teams = set()
    sectional = False
    unreadable_signature = False
    for page_index, page in enumerate(pages):
        if _DIRECTORY.search(page):
            sectional = True
            continue
        # Join only split credential labels and values, never adjacent people or columns.
        raw_lines = page.splitlines()
        page = re.sub(
            r"((?:资格|咨询|投资|从业|执业|登记|注册)[证书编号资格执业号]*[：:])[ \t]*\n\s*(?=[FZS][0-9]{6,})",
            r"\1",
            page,
        )
        nonempty_lines = [(n, s.strip()) for n, s in enumerate(page.splitlines(), 1) if s.strip()]
        lines = [s for _, s in nonempty_lines]
        cover_signatures = _cover_research_signatures(lines) if (
            native and page_index == 0 and version == BYLINE_VERSION
        ) else {}
        for i, line in enumerate(lines):
            if team_match := _TEAM.fullmatch(line):
                team_name = re.sub(r"\s+", "", team_match["team"])
                teams.add(team_name)
                if evidence is not None:
                    evidence.append({
                        "source_index": page_index, "line_number": nonempty_lines[i][0],
                        "signature_text": line, "team": team_name, "rule": "team_signature",
                    })
            if _SECTION.match(line):
                sectional = True
                continue
            if i and re.fullmatch(
                r"(?:初审|复审|审核|审校|联系人|研究助理)[:：]?", lines[i - 1]
            ):
                continue
            if _CONTACT.search(line.split("；")[0]) and not re.search(
                r"[FZS]\d.*联系人", line
            ):
                continue
            if cover := cover_signatures.get(i):
                printed_name, codes, rule, start, end = cover
                name = clean_name(printed_name)
                if is_person_candidate(name):
                    if evidence is not None:
                        evidence.append({
                            "source_index": page_index, "line_number": nonempty_lines[i][0],
                            "name": name, "codes": codes, "signature_text": line,
                            "credential_lines": lines[start:end], "rule": rule,
                        })
                    found[name].update(codes)
                continue
            if native and _UNREADABLE_SIGNATURE.fullmatch(line):
                unreadable_signature = True
                if evidence is not None:
                    occurrences = [n for n, source in enumerate(raw_lines, 1) if source.strip() == line]
                    evidence.append({
                        "source_index": page_index, "signature_text": line,
                        **({"line_number": occurrences[0]} if len(occurrences) == 1 else {}),
                        "rule": "unreadable_signature",
                    })
                continue
            if printed := (_printed_dual_block(lines, i, page_index) if native else None):
                printed_name, codes, extent, rule = printed
                name = clean_name(printed_name)
                if is_person_candidate(name):
                    if evidence is not None:
                        evidence.append({
                            "source_index": page_index, "line_number": nonempty_lines[i][0],
                            "name": name, "codes": codes, "signature_text": line,
                            "credential_lines": lines[i:i + extent], "rule": rule,
                        })
                    found[name].update(codes)
                continue
            if institute_person := _INSTITUTE_PERSON.fullmatch(line):
                following = lines[i + 1] if i + 1 < len(lines) else ""
                if _SPACED_CONSULT_CERT.fullmatch(following):
                    name = clean_name(institute_person["name"])
                    code = CERT.search(re.sub(r"\s+", "", following))
                    if is_person_candidate(name) and code:
                        if evidence is not None:
                            evidence.append({
                                "source_index": page_index, "line_number": nonempty_lines[i][0],
                                "name": name, "codes": [code.group()],
                                "signature_text": line,
                                "following_credential_line": following,
                                "rule": "institute_consultant",
                            })
                        found[name].add(code.group())
                continue
            if center_person := _CENTER_PERSON.fullmatch(line):
                following = lines[i + 1] if i + 1 < len(lines) else ""
                if center_cert := _CENTER_DUAL_CERT.fullmatch(following):
                    name = clean_name(center_person["name"])
                    if is_person_candidate(name):
                        codes = [center_cert["f"], center_cert["z"]]
                        if evidence is not None:
                            evidence.append({
                                "source_index": page_index, "line_number": nonempty_lines[i][0],
                                "name": name, "codes": codes,
                                "signature_text": line, "following_credential_line": following,
                                "rule": "center_dual_credentials",
                            })
                        found[name].update(codes)
                continue
            if joined_name := _JOINED_NAME_F.fullmatch(line):
                following = lines[i + 1] if i + 1 < len(lines) else ""
                if z_cert := _Z_CERT_LINE.fullmatch(following):
                    name = clean_name(joined_name["name"])
                    if is_person_candidate(name):
                        codes = [joined_name["f"], z_cert["z"]]
                        if evidence is not None:
                            evidence.append({
                                "source_index": page_index, "line_number": nonempty_lines[i][0],
                                "name": name, "codes": codes,
                                "signature_text": line, "following_credential_line": following,
                                "rule": "joined_name_dual_credentials",
                            })
                        found[name].update(codes)
                continue
            if phone_dual := _PHONE_DUAL.fullmatch(line):
                name = clean_name(phone_dual["name"])
                if is_person_candidate(name):
                    codes = [phone_dual["f"], phone_dual["z"]]
                    if evidence is not None:
                        evidence.append({
                            "source_index": page_index, "line_number": nonempty_lines[i][0],
                            "name": name, "codes": codes, "signature_text": line,
                            "rule": "phone_dual_credentials",
                        })
                    found[name].update(codes)
                continue
            if joined_cert := _JOINED_LABELED_CERT.match(line):
                if re.search(r"[；;、，,]\s*[\u4e00-\u9fff]{2,4}(?:\s|$)", line[joined_cert.end():]):
                    sectional = True
                    continue
                name = clean_name(joined_cert["name"])
                if is_person_candidate(name):
                    codes = [joined_cert["f"]] + ([joined_cert["z"]] if joined_cert["z"] else [])
                    following = lines[i + 1] if i + 1 < len(lines) else ""
                    if _CERT_LINE.match(following):
                        codes.extend(c for c in CERT.findall(following)
                                     if c[0] not in {prior[0] for prior in codes})
                    if evidence is not None:
                        evidence.append({
                            "source_index": page_index, "line_number": nonempty_lines[i][0],
                            "name": name, "codes": codes, "signature_text": line,
                            **({"following_credential_line": following} if _CERT_LINE.match(following) else {}),
                            "rule": "joined_labeled_credential",
                        })
                    found[name].update(codes)
                continue
            explicit = parse_explicit_dual_credentials(line)
            if explicit and _DUAL_DATE.fullmatch(line) and (
                page_index != 0
                or i >= 20
                or any(_CONTACT.search(s) for s in lines[max(0, i - 3):i])
            ):
                continue
            # A malformed two-credential line must not fall through to the
            # older single-credential patterns and acquire partial authority.
            if not explicit and _competing_signature(line):
                sectional = True
                continue
            if explicit:
                name = clean_name(explicit[0])
                if not is_person_candidate(name):
                    continue
                codes = explicit[1]
                if evidence is not None:
                    evidence.append({
                        "source_index": page_index, "name": name, "codes": codes,
                        "signature_text": line, "rule": "explicit_dual_credentials",
                    })
                found[name].update(codes)
                continue
            # Split-character names occur on futures covers printed with tracking.
            byline = re.sub(
                r"^([\u4e00-\u9fff])\s+([\u4e00-\u9fff])(?=\s+(?:期货)?(?:投资咨询|交易咨询|执业编号))",
                r"\1\2",
                line,
            )
            # Some securities covers print the label on its own line.
            end = i
            if re.fullmatch(rf"(?:{_ROLE}|作者|姓名)\s*[：:]", line) and i + 1 < len(
                lines
            ):
                byline += lines[i + 1]
                end += 1
            match = _LABELED.search(byline) or _SIGNATURE.search(byline)
            if not match:
                # Single name with its own labelled certificate, including a group suffix.
                match = re.fullmatch(
                    rf"(?:[\u4e00-\u9fff]{{2,8}}期货)?({_NAME})(?:[（(][\u4e00-\u9fff]{{1,8}}组[）)])?",
                    line,
                )
                follows_cert = i + 1 < len(lines) and _CERT_LINE.match(lines[i + 1])
                after_group = "组" in line and i and _CERT_LINE.match(lines[i - 1])
                followed_by_role = i + 1 < len(lines) and re.fullmatch(
                    rf"{_ROLE}(?:[（(].{{1,24}}[）)])?", lines[i + 1]
                )
                followed_by_role = (
                    followed_by_role
                    and i + 2 < len(lines)
                    and _CERT_LINE.match(lines[i + 2])
                )
                if followed_by_role:
                    end += 1
                if not match or not (follows_cert or after_group or followed_by_role):
                    continue
            name = clean_name(match.group(1))
            if not is_person_candidate(name):
                continue
            # Stop at the next person/role, even when printed on the same line.
            tail = re.split(
                r"[；;]|(?:联系人|研究助理|分析师助理|责任编辑|联络人|审核|复核|审校|校对)[:：]"
                r"|[、，,]\s*[\u4e00-\u9fff]{2,4}\s*[（(]\s*[FZS]\d",
                byline[match.start(1) :],
                maxsplit=1,
            )[0]
            # Multi-person signatures cannot be represented by a single report name.
            if re.search(
                r"[、，,；;]\s*[\u4e00-\u9fff]{2,4}(?:\s*[,，]\s*(?:交易咨询|从业)|\s*[（(](?:[SFZ]\d|投资咨询|从业|交易咨询|分析师)|\s*$)",
                byline[match.end(1) :],
            ):
                sectional = True
            # A personal certificate has to be in this byline or uninterrupted
            # credential lines. The page-layout rendition can contain other columns.
            if _FOLLOWING_PERSON_ROLE.search(tail):
                tail = _FOLLOWING_PERSON_ROLE.split(tail, maxsplit=1)[0]
                # A second person's signature on this line terminates the block.
                next_person = True
            else:
                next_person = False
            codes = CERT.findall(tail)
            proof_lines = [line]
            if end + 1 < len(lines) and re.fullmatch(
                r"[\u4e00-\u9fff]{2,12}(?:投资咨询部|期货研究所)", lines[end + 1]
            ):
                end += 1
            for offset, following in enumerate([] if next_person else lines[end + 1 : end + 6], end + 1):
                if re.fullmatch(
                    r"(?:[\w.+-]+@[\w.-]+|(?:\d{3,4}-)?\d{7,11})", following
                ):
                    continue
                if not _CERT_LINE.match(following):
                    break
                new_codes = CERT.findall(following)
                if (any(code[0] in {prior[0] for prior in codes} and code not in codes
                        for code in new_codes)
                        and any(_NAMED_CONTACT.search(s) for s in lines[offset + 1 : offset + 5])):
                    # A credential immediately preceding the next named contact
                    # belongs to that contact, not to the current author.
                    break
                proof_lines.append(following)
                codes.extend(
                    CERT.findall(
                        re.split(
                            r"[；;]|\s{2,}[\u4e00-\u9fff]{2,4}[（(]",
                            following,
                            maxsplit=1,
                        )[0]
                    )
                )
            if "组）" in line or "组)" in line:
                prior_codes = []
                start = i
                for previous in reversed(lines[max(0, i - 2) : i]):
                    if not _CERT_LINE.match(previous):
                        break
                    prior_codes.extend(CERT.findall(previous))
                    start -= 1
                if not any(_NAMED_CONTACT.search(s) for s in lines[max(0, start - 5) : start]):
                    codes.extend(prior_codes)
                    proof_lines.extend(lines[start:i])
            if evidence is not None:
                evidence.append(
                    {"source_index": page_index, "line_number": nonempty_lines[i][0],
                     "name": name, "codes": codes,
                     "signature_text": line, "credential_lines": proof_lines}
                )
            found[name].update(codes)
            scopes[name].update(
                p
                for p in products
                if p
                and re.search(
                    r"[（(][^（）()]*" + re.escape(p) + r"[^（）()]*[）)]", tail
                )
            )
    team = next(iter(teams)) if len(teams) == 1 else None
    names = set(found)
    if len(names) > 1:
        names = {n for n in names if scopes[n] and scopes[n] == set(products)}
    resolved = not sectional and not unreadable_signature and len(names) == 1
    if decision is not None:
        decision["status"] = (
            "resolved"
            if resolved
            else "unreadable_signature"
            if unreadable_signature
            else "section_or_roster"
            if sectional
            else "multiple"
            if len(found) > 1
            else "team"
            if team
            else "unresolved"
        )
    if not resolved:
        return None, None, team
    name = names.pop()
    codes = sorted(found[name])
    if len({c[0] for c in codes}) != len(codes):
        codes = []
    return name, "/".join(codes) or None, team
