"""Resolve a single report analyst from bounded PDF signature blocks."""

from __future__ import annotations

import json
import re
from collections import defaultdict

# Bump when signature evidence or selection changes. Unreadable PDFs stay retryable.
BYLINE_VERSION = "byline-v2.2"


def native_cache_version(products):
    # The resolver uses the report product set only to distinguish scoped signatures.
    return (
        BYLINE_VERSION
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
_DIRECTORY = re.compile(
    r"(?:^|\n)\s*(?:[\u4e00-\u9fff]{0,12}团队介绍|[\u4e00-\u9fff]{0,12}分析师团队[：:]|姓名\s+执业编号\s+投资咨询号)"
)
_SECTION = re.compile(r"^[（(]\s*分析师\s*[:：]")
_TEAM = re.compile(r"(?:研究中心[\u4e00-\u9fff]{1,6}团队|[\u4e00-\u9fff]{1,6}研究团队)")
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


def resolve_byline(pages, products, clean_name, *, evidence=None, decision=None):
    """Each input is one text rendition of one page. Never bind across renditions."""
    found = defaultdict(set)
    scopes = defaultdict(set)
    teams = set()
    sectional = False
    for page_index, page in enumerate(pages):
        if _DIRECTORY.search(page):
            sectional = True
            continue
        # Join only split credential labels and values, never adjacent people or columns.
        page = re.sub(
            r"((?:资格|咨询|投资|从业|执业|登记|注册)[证书编号资格执业号]*[：:])[ \t]*\n\s*(?=[FZS][0-9]{6,})",
            r"\1",
            page,
        )
        lines = [s.strip() for s in page.splitlines() if s.strip()]
        for i, line in enumerate(lines):
            if _TEAM.fullmatch(line):
                teams.add(line)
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
                r"[；;]|(?:联系人|研究助理)[:：]|[、，,]\s*[\u4e00-\u9fff]{2,4}\s*[（(]\s*[FZS]\d",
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
            if re.search(r"(?:联系人|研究助理|联络人)", tail):
                tail = re.split(r"(?:联系人|研究助理|联络人)", tail, maxsplit=1)[0]
                # A second person's signature on this line terminates the block.
                next_person = True
            else:
                next_person = False
            codes = CERT.findall(tail)
            if end + 1 < len(lines) and re.fullmatch(
                r"[\u4e00-\u9fff]{2,12}(?:投资咨询部|期货研究所)", lines[end + 1]
            ):
                end += 1
            for following in [] if next_person else lines[end + 1 : end + 6]:
                if re.fullmatch(
                    r"(?:[\w.+-]+@[\w.-]+|(?:\d{3,4}-)?\d{7,11})", following
                ):
                    continue
                if not _CERT_LINE.match(following):
                    break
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
                for previous in reversed(lines[max(0, i - 2) : i]):
                    if not _CERT_LINE.match(previous):
                        break
                    codes.extend(CERT.findall(previous))
            if evidence is not None:
                evidence.append(
                    {"source_index": page_index, "name": name, "codes": codes}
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
    resolved = not sectional and len(names) == 1
    if decision is not None:
        decision["status"] = (
            "resolved"
            if resolved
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
