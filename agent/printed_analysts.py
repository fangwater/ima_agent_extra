"""Bind author views to analysts printed in the source PDF (no model calls).

Two proofs are produced, both requiring a credential code *and* its known owner's name
to be printed in the same PDF:

* ``roster``  - the complete list of signing analysts of a report. Upstream catalogues list at
  most three authors, so a three-name catalogue entry is not evidence of a complete list.
* ``section`` - the signature of the product section that encloses a view's quote.

Anything ambiguous is returned with a reason and no names; nothing is guessed.
"""

import re
from collections import Counter, defaultdict

VERSION = "printed-analysts-v5"
MAX_COAUTHORS = 5

_CODE = re.compile(r"(?<![A-Za-z0-9])(?:Z\d{7}|F\d{7,8})(?!\d)")
_SECTION_START = re.compile(
    r"【(?:相关资讯|重要资讯|外盘情况|市场回顾|行情回顾|市场资讯|银河期货|基本面跟踪)[^】]*】")
_CONTACT_INLINE = re.compile(r"[（(]联系人[）)]")
_TITLE = re.compile(r"^([\u4e00-\u9fffA-Za-z0-9（）()/、&]{1,16})[：:]\s*(\S.*)$")
_ROLE = re.compile(r"(?:^|\n)([\u4e00-\u9fff]{1,6})[：:]([\u4e00-\u9fff]{2,4})(?=\n)")
_NOT_ROLE = {"负责人", "研究员", "分析师", "作者", "联系人", "姓名", "电话", "整理"}


def squeeze(text):
    return re.sub(r"\s+", "", text or "")


def canonical_code(code):
    # Same legacy eight/nine-character F-code equivalence as the exporter's registry.
    return "F0" + code[1:] if re.fullmatch(r"F[23]\d{6}", code) else code


def _misread(name, other):
    """Same surname and length, one other character differs: 韩倞 / 韩惊."""
    return (len(name) == len(other) and name[0] == other[0]
            and sum(a != b for a, b in zip(name, other)) == 1)


def build_directory(rows, *, minimum=3, dominance=0.9, catalogued=None):
    """rows: (code, name, count). Keep codes with one clearly dominant owner.

    ``catalogued`` counts how often upstream catalogues list a name. Of two spellings printed with
    the *same* credential, the one catalogued ten times as often is the name, the other a misreading.
    """
    catalogued = catalogued or {}
    owners = defaultdict(Counter)
    for code, name, count in rows:
        if _CODE.fullmatch(code or "") and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", name or ""):
            owners[canonical_code(code)][name] += int(count)
    result = {}
    for code, names in owners.items():
        for short in sorted(names, key=len):  # a dropped rare glyph leaves a prefix of the real name
            longer = [n for n in names if n != short and n.startswith(short) and names[n] >= minimum]
            if len(longer) == 1:
                names[longer[0]] += names.pop(short)
        for wrong in sorted(names, key=lambda n: catalogued.get(n, 0)):
            right = [n for n in names if _misread(wrong, n)
                     and catalogued.get(n, 0) >= max(3, 10 * catalogued.get(wrong, 0))]
            if len(right) == 1:
                names[right[0]] += names.pop(wrong)
        name, count = names.most_common(1)[0]
        if count >= minimum and count >= dominance * sum(names.values()):
            result[code] = name
    return result


_BLOCK = re.compile(
    r"([\u4e00-\u9fff]{2,4}?)(?:,CFA|，CFA)?(?:[（(½][^）)¾]{0,24}[）)¾])?(?:\d{3,4}-\d{7,8})?"
    r"(?:(?:邮箱[：:])?[A-Za-z0-9._+-]+@[A-Za-z0-9.]+)?(?:期货)?从业(?:资格)?(?:证)?号[：:X]?(F\d{7,8})"
    r"(?:(?:期货)?(?:投资|交易)咨询(?:资格|从业)?(?:证书|证)?号[：:X]?(Z\d{7}))?")
_ONE_LINE = re.compile(
    r"^[ \t]*([\u4e00-\u9fff]{2,4})[ \t\u3000]+(?:期货)?(?:投资|交易)咨询(?:从业)?(?:资格)?(?:证书|证)?号[：:][ \t]*(Z\d{7})(?!\d)")
_BIO = re.compile(
    r"([\u4e00-\u9fff]{2,4})[，,](?:(?!从业资格号).){0,900}?从业资格号[：:](F\d{7,8})"
    r"[,，;；]?(?:期货)?交易咨询资格号[：:](Z\d{7})")


# Common surnames. A learned name unknown to every catalogue must at least start like a name;
# otherwise headings printed above a credential (简介, 有色, 研究所) become "people".
_SURNAMES = set(
    "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜戚谢邹喻柏窦章云苏潘葛奚范彭郎鲁韦马苗凤花方俞任袁柳"
    "鲍史唐费廉岑薛雷贺倪汤滕殷罗毕郝邬安常乐于傅皮卞齐康伍余元卜顾孟平黄穆萧尹姚邵湛汪祁毛禹狄米贝臧计伏戴谈宋茅庞熊纪舒"
    "屈项祝董梁杜阮蓝闵席季麻强贾路娄危江童颜郭梅盛林刁钟徐邱骆高夏蔡田樊胡凌霍虞万支柯管卢莫房裘缪干解应宗丁宣邓郁单杭洪"
    "包诸左石崔吉龚程邢裴陆荣翁荀甄曲封储靳段焦巴牧车侯全班仰仲伊宁仇栾甘厉祖武符刘景詹束龙叶司黎薄印白怀从索赖卓蔺屠蒙池"
    "乔阴胥闻党翟谭贡劳申冉郦桑桂牛寿边扈燕冀尚农温庄晏柴瞿阎慕连艾鱼容向古易慎戈廖庾居衡步耿满弘匡文寇广东欧沃利蔚越师巩"
    "聂晁勾敖冷辛阚那饶曾沙丰关查荆游竺权逯盖益桓公仝肖付闫涂展苑代覃佟年滑来明隋兰原岳帅初揭晋闾楼阳佘佴牟商海芦迟但苟丛蒯邸雍蒲漆皇邝斯侍候")
_NOT_NAMES = {"简介", "金融", "金属", "农产品", "能源", "原油", "原料", "全球", "易所", "关注", "东部", "广发", "华泰",
              "文华", "连续", "计算", "解读", "应用", "利润", "向上", "向下", "满足", "平均", "强弱", "支撑", "成本", "高级", "首席", "中级", "初级", "资深"}


def plausible_name(name, known=()):
    return name in known or name[:1] in _SURNAMES and name not in _NOT_NAMES


_HEADINGS = {"联系人", "研究员", "分析师", "作者", "姓名", "免责声明", "电话", "邮箱", "负责人", "报告日期"}
_ADJACENT_LABEL = re.compile(
    r"(?:姓名|研究员|分析师)[：:X][\u4e00-\u9fff]{2,4}(?:CFA)?(?:姓名|研究员|分析师)[：:X]$")


_LABELLED_CODE = re.compile(r"^(?:期货)?(?:从业|执业|交易咨询|投资咨询)[^：:FZ]{0,8}[：:]?((?:Z\d{7}|F\d{7,8}))$")
_STAFF_TITLE = re.compile(r"(?:分析师|研究员)$")


def _table_rows(text, authors):
    """``name / [F code] / Z code`` on consecutive lines, or name and Z code on one line."""
    lines = [squeeze(line).replace("|", "") for line in text.splitlines()]
    lines = [line for line in lines if line]
    is_name = lambda s: bool(re.fullmatch(r"[\u4e00-\u9fff]{2,4}", s)) and plausible_name(s, authors)
    # ``从业资格号：F…`` and a bare code are the same cell.
    lines = [m[1] if (m := _LABELLED_CODE.match(line)) else line for line in lines]
    is_code = lambda s: bool(_CODE.fullmatch(s))
    pairs = set()
    for raw in text.splitlines():
        if (m := _ONE_LINE.match(raw)) and plausible_name(m[1], authors):
            pairs.add((m[2], m[1]))
    for i, line in enumerate(lines):
        if not is_name(line) or i and is_name(lines[i - 1]):
            continue
        start = i + 1
        if start < len(lines) and _STAFF_TITLE.search(lines[start]):  # title, then maybe a research area
            start += 1
            if start < len(lines) and not is_code(lines[start]) and not is_name(lines[start]):
                start += 1
        codes = []
        while start + len(codes) < len(lines) and is_code(lines[start + len(codes)]):
            codes.append(lines[start + len(codes)])
        # Exactly one person's credentials: [F, Z] or [Z]. Anything longer is a code column.
        if [c[0] for c in codes] in (["F", "Z"], ["Z"]):
            pairs.update((canonical_code(c), line) for c in codes)
    return pairs


_BRACKETED = re.compile(r"(?:[、由及]|分析师)(?:分析师)?([\u4e00-\u9fff]{2,4})[（(](Z\d{7}|F\d{7,8})[）)]")


def learn_pairs(text, words, authors):
    """Observe (code, name) pairs whose layout ties the credential to one known author.

    ``authors`` are names the catalogue lists for the same institution. Callers must still
    require the same pair to dominate over many documents (``build_directory``).
    """
    pairs = set()
    flat = squeeze(text).replace("|", "")
    for pattern in (_BLOCK, _BIO):
        for match in pattern.finditer(flat):
            # Two labels in a row, or two F codes in a row, are side-by-side columns read as one.
            if pattern is _BLOCK and (_ADJACENT_LABEL.search(flat[:match.start()][-12:])
                                      or not match[3]
                                      and re.match(r"[^F]{0,10}从业[^F]{0,8}F\d{7}", flat[match.end():])):
                continue
            name = next((match[1][i:] for i in range(len(match[1]) - 1) if match[1][i:] in authors), None)
            if name is None and pattern is _BIO:
                name = next((match[1][-n:] for n in (2, 3, 4) if match[1][-n:] in authors), None)
            if name is None and pattern is _BLOCK and flat[match.start() - 1:match.start()] in ("：", ":", "X"):
                name = re.sub(r"期货$", "", match[1])  # ``label：name`` directly followed by that person's credential
            if name and pattern is _BLOCK:
                before = flat[:match.start() + match[1].index(name)]
                if any(before[-n:] in authors for n in (2, 3, 4)):
                    continue  # two names in a row: the credential may belong to either column
            if name and len(name) > 1:
                pairs.update((canonical_code(c), name) for c in match.groups()[1:] if c)
    for name, code in _BRACKETED.findall(flat):  # ``、name（Z…）、`` binds by punctuation alone
        name = re.sub(r"^(?:助理)?分析师", "", name)
        if len(name) > 1 and plausible_name(name, authors):
            pairs.add((canonical_code(code), name))
    pairs |= _table_rows(text, authors)
    # Fourth and later signers never reach the catalogue, so accept any name-shaped word here;
    # repetition and dominance over many documents reject headings.
    names = [(w, squeeze(w[4])) for w in words
             if squeeze(w[4]) in authors or re.fullmatch(r"[\u4e00-\u9fff]{2,3}", squeeze(w[4]))
             and squeeze(w[4]) not in _HEADINGS and plausible_name(squeeze(w[4]))]
    for w in words:
        for code in _CODE.findall(w[4]):
            above = [(w[1] - n[1], name) for n, name in names
                     if abs(n[0] - w[0]) <= 6 and 0 < w[1] - n[1] <= 45]
            if above:
                pairs.add((canonical_code(code), min(above)[1]))
    return pairs


def merge_directories(signed, layout, known=None):
    """Versioned solo signatures, then page layout. Unversioned legacy rows are never used.

    A code on which the first two disagree is printed inconsistently at source. It belongs to the
    one who has no other credential of that kind (the other copied a colleague's template);
    if that does not decide, use neither.
    Only a ``known`` author can contest a signature; a truncated or misread word cannot.
    """
    disputed = {c for c in signed if c in layout and signed[c] != layout[c]
                and (known is None or layout[c] in known)}
    merged = {**layout, **signed}
    elsewhere = {(n, c[0]) for c, n in merged.items() if c not in disputed}
    for code in sorted(disputed):
        needy = [n for n in (signed[code], layout[code]) if (n, code[0]) not in elsewhere]
        if len(needy) == 1:
            merged[code] = needy[0]
            disputed = disputed - {code}
    return {c: n for c, n in merged.items() if c not in disputed}, disputed


def _contact_names(words):
    """Names printed under a standalone contact heading on the same page."""
    tops = [w[1] for w in words if squeeze(w[4]).rstrip("：:") == "联系人"]
    if not tops:
        return set()
    # A new analyst heading lower down (another department's signers) closes the contact list.
    heads = [w[1] for w in words if squeeze(w[4]).rstrip("：:") in ("分析师", "研究员")]
    found = set()
    for top in tops:
        end = min((h for h in heads if h > top + 2), default=float("inf"))
        found |= {squeeze(w[4]) for w in words if top + 2 < w[1] < end - 2}
    return found


_REVIEWER = re.compile(r"(?:审核|复核|校对|审阅|初审|复审|终审|审校)人?[：:]?([\u4e00-\u9fff]{2,4}?)(?=[：:（(；;，,、】\sFZ从执投交期]|$)")
_BYLINE = r"(?:研究员|分析师|作者|撰写人|制作人|编辑|撰稿|报告人|研究部)"


def reviewers(text):
    """People printed as reviewers; they check a report and do not write it."""
    names = {name for line in text.splitlines() for name in _REVIEWER.findall(squeeze(line).replace("|", " "))}
    # A label and its name may sit on two lines.
    names |= {m[1] for m in _REVIEWER.finditer(squeeze(text)) if m[0][len(m[0]) - len(m[1]) - 1] in "：:"}
    body = squeeze(text)  # someone who also signs as the analyst is an author
    return {n for n in names if not re.search(rf"(?:研究员|分析师|作者|撰写人)[：:]?{n}", body)}


_LOOSE_CODE = re.compile(r"(?<![A-Za-z0-9])[ZF]\d{6,9}(?!\d)")  # source misprints drop or repeat a digit


_REVIEWER_CODE = re.compile(
    r"(?:审核|复核)人(?:期货)?(?:从业|执业|投资咨询|交易咨询|咨询)(?:资格)?(?:证书|证)?(?:编号|号)?[：:]((?:Z\d{7}|F\d{7,8}))(?!\d)")


def reviewer_codes(pages):
    """Credentials printed directly after a reviewer's name; they are not the author's."""
    found = set()
    for text, _ in pages:
        body = squeeze(text)
        found |= {canonical_code(c) for c in _REVIEWER_CODE.findall(body)}
        checked = reviewers(text)
        for match in _REVIEWER.finditer(body):
            if match[1] not in checked:
                continue
            at = match.end()
            while (code := _CODE.search(body, at)) and _only_labels(body[at:code.start()]):
                found.add(canonical_code(code[0]))
                at = code.end()
    return found


def _signs(name, body):
    """The name is printed as a byline or next to a credential."""
    if re.search(rf"{_BYLINE}[：:\-—X]{{0,2}}{name}", body):
        return True
    return any(_LOOSE_CODE.search(body[max(0, m.start() - 60):m.end() + 100]) for m in re.finditer(name, body))


def roster(pages, directory, listed=(), own_codes=frozenset()):
    """The signing roster proven by the PDF alone, else confirmed by the catalogue's own list."""
    listed = [n for n in listed if re.fullmatch(r"[\u4e00-\u9fff]{2,4}", n or "")]
    # The catalogue misspells too (韩惊, 黄维高): use the spelling of the credential printed here.
    owners = {directory[c] for text, _ in pages for c in map(canonical_code, _CODE.findall(text)) if c in directory}
    for i, n in enumerate(listed):
        close = [o for o in owners if o not in listed and (_misread(n, o) or len(n) == len(o) + 1 and n.startswith(o))]
        if n not in owners and len(close) == 1:
            listed[i] = close[0]
    result = _printed_roster(pages, directory, listed, own_codes)
    if result["status"] not in ("unknown_code", "complete", "no_signature") or not 0 < len(listed) <= 3:
        return result
    writer = _named_writer(result, listed, pages)
    if writer:
        return writer
    known = {p["name"]: p for p in result["people"]}
    missing = [n for n in listed if n not in known]
    if not missing and len(listed) == len(known) == 1 and result["status"] == "unknown_code":
        # The sole author's other code: 李国洲 F…(known) Z…(not yet).
        person, kinds = known[listed[0]], [c[0] for c in result["unknown"]]
        if len(kinds) == 1 and kinds[0] not in {c[0] for c in person["codes"]}:
            return {"status": "complete", "people": [{**person, "codes": person["codes"] + result["unknown"]}],
                    "unknown": [], "confirmed_by": "catalogue"}
    # Only a three-name list may omit signers that the PDF adds.
    extra = [p for n, p in known.items() if n not in listed]
    if not missing or extra and len(listed) < 3:
        return result
    body = "".join(squeeze(text) for text, _ in pages)
    excluded = set(result.pop("excluded", ())) | {n for t, _ in pages for n in reviewers(t)}
    unknown = result.get("unknown", [])
    advisory = [c for c in unknown if c[0] == "Z"]
    # A three-name catalogue entry may be cut off: extra unrecognised signers refute it.
    if len(listed) == 3 and (len(advisory) > len(missing) or result["status"] == "no_signature"):
        return result
    if any(n in excluded or not _signs(n, body) for n in missing):
        return result
    free = [c for c in unknown if directory.get(c, missing[0]) == missing[0]]  # not a colleague's
    codes = free if len(missing) == 1 and len(advisory) <= 1 and len(unknown) - len(advisory) <= 1 else []
    people = [known.get(n) or {"name": n, "codes": codes, "page": 0} for n in listed] + extra
    if len(people) > MAX_COAUTHORS:
        return result
    return {"status": "complete", "people": people, "unknown": [], "confirmed_by": "catalogue"}


_STAFF_LIST = re.compile(r"(?:研究员|分析师|团队成员|研究团队|团队)介绍")


def _named_writer(result, listed, pages):
    """The catalogue's sole author, where the PDF sets them apart from a printed staff list."""
    people = {p["name"]: p for p in result["people"]}
    if result["status"] != "complete" or len(listed) != 1 or len(people) < 2 or listed[0] not in people:
        return None
    name, body = listed[0], "".join(squeeze(text) for text, _ in pages)
    staff = _STAFF_LIST.search(body)
    first = _CODE.search(body)
    if (re.search(rf"撰写[者人][：:]{name}", body)
            or re.search(rf"(?:研究员|分析师|作者)[：:]{name}[\u4e00-\u9fff]{{2,8}}团队", body)
            or staff and first and staff.start() < first.start()):
        return {"status": "complete", "people": [people[name]], "unknown": [], "confirmed_by": "catalogue"}
    return None


def sole_pairs(pages, listed):
    """One listed author and one printed credential set in the whole sample: they belong together."""
    if len(listed) != 1 or not re.fullmatch(r"[\u4e00-\u9fff]{2,4}", listed[0]):
        return set()
    codes = {canonical_code(c) for text, _ in pages for c in _CODE.findall(text)} - reviewer_codes(pages)
    kinds = [c[0] for c in codes]
    if not codes or kinds.count("Z") > 1 or kinds.count("F") > 1:
        return set()
    body = "".join(squeeze(text) for text, _ in pages)
    if any(listed[0] in reviewers(text) for text, _ in pages) or not _signs(listed[0], body):
        return set()
    raw = "\n".join(text for text, _ in pages)
    printed = list(_CODE.finditer(raw))
    if len(codes) == 2:  # 李四 Z… 王五（联系人）F…: two people, one code each
        if not any(a[0][0] != b[0][0] and _only_labels(raw[a.end():b.start()]) for a, b in zip(printed, printed[1:])):
            codes = {c for c in codes if c[0] == "Z"}
    elif kinds == ["F"]:  # without an advisory code the signature may be an assistant's or contact's
        if not any((at := (before := squeeze(raw[:m.start()])).rfind(listed[0])) >= 0
                   and _only_labels(before[at + len(listed[0]):]) for m in printed):
            return set()
    return {(c, listed[0]) for c in codes}


_HAN = re.compile(r"[\u4e00-\u9fff]")
_CODE_LABEL = re.compile(r"审核人|复核人|期货|从业|执业|投资|交易|咨询|资格|证书|证|编号|号码|号为|号|人员|高级|资深|首席|分析师|研究员")


def _only_labels(text):
    return not _HAN.search(_CODE_LABEL.sub("", squeeze(text)))


def _printed_roster(pages, directory, listed=(), own_codes=frozenset()):
    """pages: [(text, words)]. Return the complete signing roster or a refusal reason."""
    body = "".join(squeeze(text) for text, _ in pages)
    if len(body) < 200:
        return {"status": "no_text", "people": []}
    people, unknown, contacts, together = {}, set(), set(), []
    checked = reviewer_codes(pages)
    for number, (text, words) in enumerate(pages, 1):
        contacts |= reviewers(text)
        codes = [c for c in map(canonical_code, _CODE.findall(text)) if c not in checked]
        if not codes:
            continue
        below = _contact_names(words)
        inline = {directory.get(canonical_code(c)) for line in text.splitlines()
                  if _CONTACT_INLINE.search(line) for c in _CODE.findall(line)}
        together.append((bool(_STAFF_LIST.search(squeeze(text))), {directory.get(code) for code in codes}))
        for code in codes:
            name = directory.get(code)
            # OCR drops names: a clean code still identifies a listed author, or a colleague
            # whose credential is proven at the same institution.
            borrowed = name and 0 < len(listed) < 3 and name not in listed and any(n in body for n in listed)
            if not name or not (owner_printed(name, body) or name in listed or code in own_codes and not borrowed):
                unknown.add(code)
            elif name in below or name in inline or name in contacts:
                contacts.add(name)
            else:
                people.setdefault(name, {"name": name, "codes": [], "page": number})
                if code not in people[name]["codes"]:
                    people[name]["codes"].append(code)
    # Where advisory (Z) credentials are printed, someone with only an F code is usually an
    # assistant. Keep them only if labelled as an analyst or listed as an author upstream.
    if any(c[0] == "Z" for p in people.values() for c in p["codes"]):
        people = {n: p for n, p in people.items() if any(c[0] == "Z" for c in p["codes"])
                  or n in listed or re.search(rf"(?:研究员|分析师)[：:X]{n}", body)}
        unknown = {c for c in unknown if c[0] == "Z"}
    people = [p for n, p in people.items() if n not in contacts]
    lead = _lead_signers(pages, directory)
    if len(people) + len(unknown) > MAX_COAUTHORS and lead:
        return {"status": "complete", "people": lead, "unknown": []}
    if len(people) + len(unknown) > MAX_COAUTHORS:
        status = "team"
    elif unknown:
        status = "unknown_code"
    else:
        status = "complete" if people else "no_signature"
        signed = [names for staff, names in together if not staff]
        if not {p["name"] for p in people} <= set().union(*signed):  # some appear only in the staff list
            signed = [names for _, names in together]
        if len(people) > 1 and not any({p["name"] for p in people} <= names for names in signed):
            status = "sections"  # each signs their own part; nobody co-wrote the whole
    return {"status": status, "people": people, "unknown": sorted(unknown), "excluded": sorted(contacts)}


def _lead_signers(pages, directory):
    """Labelled signers of page one when every other credential sits in a closing staff list."""
    first = squeeze(pages[0][0])
    codes = list(dict.fromkeys(canonical_code(c) for c in _CODE.findall(first)))
    names = list(dict.fromkeys(directory.get(c) for c in codes))
    if not codes or None in names or len(names) > MAX_COAUTHORS or _CONTACT_INLINE.search(first) or "联系人" in first:
        return None
    if any(not re.search(rf"(?:研究员|分析师|作者)[：:]{n}", first) for n in names):
        return None
    later = [{directory.get(canonical_code(c)) for c in _CODE.findall(text)} for text, _ in pages[1:]]
    later = [found for found in later if found]
    if len(later) != 1 or len(later[0]) <= MAX_COAUTHORS or not set(names) <= later[0]:
        return None
    return [{"name": n, "codes": [c for c in codes if directory[c] == n], "page": 1} for n in names]


def owner_printed(name, body):
    """The owner's name is printed, allowing one misread character for names of three or more."""
    if name in body:
        return True
    return len(name) >= 3 and any(
        re.search(re.escape(name[:i]) + r"[\u4e00-\u9fff]" + re.escape(name[i + 1:]), body) for i in range(len(name)))


def ocr_page(lines):
    """(text, words) for cached OCR lines; tightly set F/Z codes are separated first."""
    words = [(*line["bbox"], re.sub(r"(?<=\d)(?=[FZ]\d)", " ", line["text"])) for line in lines
             if line.get("text") and (line.get("confidence") or 0) >= 0.95]
    words.sort(key=lambda w: (round(w[1], 2), w[0]))
    return "\n".join(w[4] for w in words), words


def bind_page(pages, view, directory, own_codes=frozenset()):
    """Scanned dailies that print their signer(s) in the header of every product page.

    OCR often drops the printed name while reading the code cleanly. ``own_codes`` are codes
    proven elsewhere at the same institution; one of those may stand alone, but never beside
    the name of somebody else.
    """
    if not 0 < view["page"] <= len(pages):
        return None, "no_page"
    header = "\n".join(w[4] for w in pages[view["page"] - 1][1] if w[1] < 0.2)
    codes = list(dict.fromkeys(c for c in _CODE.findall(header) if c[0] == "Z"))
    if not codes:
        return None, "no_signature"
    if any(c not in directory for c in codes):
        return None, "unknown_signer"
    flat = squeeze(header)
    unnamed = [c for c in codes if not owner_printed(directory[c], flat)]
    owners = {directory[c] for c in codes}
    lines = {squeeze(line) for line in header.splitlines()}
    others = {directory[c] for c in own_codes if c in directory} - owners
    if unnamed and (not set(unnamed) <= set(own_codes) or lines & others):
        return None, "unknown_signer"
    return _people([{"name": directory[c], "codes": [c]} for c in codes])


_GROUP = re.compile(r"以上评论由(.{2,400}?)提供")


def bind_group(texts, view, directory):
    """``以上评论由分析师A（Z…）、B（Z…）及助理分析师C（F…）提供`` closes a sector block."""
    quote = squeeze(view["quote"])
    page = view["page"]
    if len(quote) < 8 or not 0 < page <= len(texts):
        return None, "quote_not_on_page"
    here = squeeze(texts[page - 1])
    if here.count(quote) != 1:
        return None, "quote_not_unique_on_page"
    rest = here[here.index(quote) + len(quote):] + "".join(squeeze(t) for t in texts[page:page + 9])
    match = _GROUP.search(rest)
    if not match:
        return None, "no_following_signature"
    signers = re.findall(r"([\u4e00-\u9fff]{2,4})[（(](Z\d{7})[）)]", match[1].split("助理分析师")[0].replace("分析师", ""))
    signers = [(re.sub(r"^及", "", n), c) for n, c in signers]
    if not signers or any(directory.get(c) != n for n, c in signers):
        return None, "unknown_signer"
    return _people([{"name": n, "codes": [c]} for n, c in signers])


def _signers(text, directory):
    """Signing analysts in text, or None when any advisory credential is unrecognised."""
    result = []
    flat = squeeze(text)
    for line in text.splitlines():
        if _CONTACT_INLINE.search(line):
            continue
        for code in _CODE.findall(line):
            if code[0] != "Z":
                continue
            name = directory.get(code)
            if not name or name not in flat:
                return None
            if name not in [p["name"] for p in result]:
                result.append({"name": name, "codes": [code]})
    return result


def head_sections(texts, directory):
    """Sections that start on a new page with ``product: headline`` followed by signatures."""
    sections = []
    for number, text in enumerate(texts, 1):
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        first = next((i for i, line in enumerate(lines) if "投资咨询从业资格号" in line), None)
        if first is None:
            if sections:
                sections[-1]["pages"].append(number)
            continue
        titles = [m for line in lines[:first] if (m := _TITLE.match(line))]
        sections.append({
            "titles": {squeeze(m[0]) for m in titles}, "products": {squeeze(m[1]) for m in titles},
            "pages": [number], "signers": _signers(text, directory),
        })
    return sections


def bind_head(texts, view, sections):
    quote = squeeze(view["quote"])
    page = view["page"]
    if len(quote) < 4 or not 0 < page <= len(texts) or quote not in squeeze(texts[page - 1]):
        return None, "quote_not_on_page"
    matches = [s for s in sections if page in s["pages"]]
    if not matches:  # table of contents: the identical headline opens exactly one section
        headline = re.sub(r"\d{1,2}$", "", quote)
        matches = [s for s in sections if quote in s["titles"] or headline in s["titles"]]
    if len(matches) != 1:
        return None, "no_unique_section"
    section = matches[0]
    if not section["products"]:
        return None, "untitled_section"
    if not product_matches(view["product"], section["products"]):
        return None, "product_differs"
    return _people(section["signers"])


def bind_tail(texts, view, directory):
    """The first signature after the quote signs it, unless another section starts in between."""
    quote = squeeze(view["quote"])
    page = view["page"]
    if len(quote) < 8 or not 0 < page <= len(texts):
        return None, "quote_not_on_page"
    here = squeeze(texts[page - 1])
    if here.count(quote) != 1:
        return None, "quote_not_unique_on_page"
    rest = here[here.index(quote) + len(quote):] + "".join(squeeze(t) for t in texts[page:page + 3])
    match = re.search(r"[（(]?(?:姓名[：:])?([\u4e00-\u9fff]{2,4})投资咨询证号[：:](Z\d{7})", rest)
    if not match:
        return None, "no_following_signature"
    between = rest[:match.start()]
    if _SECTION_START.search(between) or re.search(r"研究员[：:]|期货从业证号", between):
        return None, "another_section_starts"
    if directory.get(match[2]) != match[1]:
        return None, "unknown_signer"
    return [{"name": match[1], "codes": [match[2]]}], "ok"


_NOTE = re.compile(r"[（(]分析师[：:]([^（()）]{2,90})[）)]")


def bind_note(texts, view, directory):
    """``（分析师：A，交易咨询号：Z…；B，从业资格号：F…）`` closes a product section."""
    quote = squeeze(view["quote"])
    page = view["page"]
    if len(quote) < 8 or not 0 < page <= len(texts):
        return None, "quote_not_on_page"
    here = squeeze(texts[page - 1])
    if here.count(quote) != 1:
        return None, "quote_not_unique_on_page"
    rest = here[here.index(quote) + len(quote):] + "".join(squeeze(t) for t in texts[page:page + 3])
    match = _NOTE.search(rest)
    if not match:
        return None, "no_following_signature"
    if "【行情资讯】" in rest[:match.start()]:
        return None, "another_section_starts"
    signers = re.findall(r"([\u4e00-\u9fff]{2,4})[，,]交易咨询号[：:](Z\d{7})", match[1])
    if not signers or any(directory.get(c) != n for n, c in signers):
        return None, "unknown_signer"
    return _people([{"name": n, "codes": [c]} for n, c in signers])


def printed_roles(text, directory):
    """``role: name`` lines (including letter-spaced ones) next to that person's credential."""
    flat = re.sub(r"(?<=[\u4e00-\u9fff])[ \t\u3000]*\n[ \t\u3000]*(?=[\u4e00-\u9fff]{1,2}[：:\n])", "", text)
    flat = re.sub(r"[ \t\u3000]+", "", flat)
    result = defaultdict(list)
    for match in _ROLE.finditer(flat):
        role, name = match.groups()
        codes = _CODE.findall(flat[match.end():match.end() + 60])
        if role in _NOT_ROLE or name not in [directory.get(canonical_code(c)) for c in codes[:2]]:
            continue
        result[role].append({"name": name, "codes": [c for c in codes[:2]
                                                    if directory.get(canonical_code(c)) == name]})
    return dict(result)


_DUTY = re.compile(
    r"研究员[：:X]([\u4e00-\u9fff]{2,4})(?:,CFA|，CFA)?[（(½]([^）)¾：:]{1,24})[）)¾]")
_CATEGORIES = {"板块", "品种", "分析师", "从业资格号", "交易咨询从业证书号", "宏观金融", "软商品", "油脂油料",
               "生鲜品", "黑色", "有色", "能源化工"}
# Role words that name a group of products rather than one product.
_GROUPS = {
    "成材": {"螺纹钢", "热轧卷板", "热卷", "钢材", "线材", "不锈钢", "成材"},
    "原材料": {"铁矿石", "焦煤", "焦炭", "煤焦", "锰硅", "硅铁", "铁合金", "废钢"},
    "有色金属": {"铜", "铝", "锌", "铅", "镍", "锡", "氧化铝", "铝合金"},
    "油脂油料": {"豆粕", "菜粕", "豆油", "棕榈油", "菜油", "菜籽油", "大豆", "油脂", "蛋白粕", "花生"},
    "生鲜品": {"鸡蛋", "生猪", "苹果", "红枣"},
    "螺矿": {"螺纹钢", "热轧卷板", "热卷", "铁矿石", "钢材"},
}


_DUTY_LINE = re.compile(
    r"(?:^|\n)[ \t]*([\u4e00-\u9fff]{2,4})[ \t]*\n[ \t]*(?:组长、)?([\u4e00-\u9fff、/A-Za-z]{1,20}?)研究员[ \t]*\n"
    r"[^\n]{0,8}从业资格号[：:]\s*(F\d{7,8})")


def duties(text, directory):
    """[(products, people)] for ``研究员：name(products)`` and ``role: name`` covers."""
    flat = squeeze(text)
    result = []
    for name, products in _DUTY.findall(flat):
        codes = [c for c in _CODE.findall(flat) if directory.get(canonical_code(c)) == name]
        if codes:
            result.append(({p for p in re.split(r"[/、,，·]", products) if p},
                           [{"name": name, "codes": sorted(set(codes))}]))
    for name, products, code in _DUTY_LINE.findall(text):
        if directory.get(canonical_code(code)) == name:
            result.append(({p for p in re.split(r"[/、]", products) if p}, [{"name": name, "codes": [code]}]))
    result += [({role}, people) for role, people in printed_roles(text, directory).items() if role in _GROUPS]
    return result


def duty_table(text, directory):
    """Rows of a printed ``product / analyst / F code / Z code`` table, grouped by product cell."""
    lines = [squeeze(line) for line in text.splitlines()]
    lines = [line for line in lines if line]
    try:
        lines = lines[lines.index("交易咨询从业证书号") + 1:]
    except ValueError:
        return []
    groups, products, people, i = [], [], [], 0
    while i < len(lines):
        if (i + 2 < len(lines) and re.fullmatch(r"F\d{7,8}", lines[i + 1])
                and re.fullmatch(r"Z\d{7}", lines[i + 2])):
            person = {"name": lines[i], "codes": [lines[i + 2]]}
            # A row whose owner is unrecognised makes its whole product group unusable.
            people.append(person if directory.get(lines[i + 2]) == lines[i] else None)
            i += 3
            continue
        if "免责声明" in lines[i]:
            break
        if people:
            groups.append((products, people))
            products, people = [], []
        if lines[i] not in _CATEGORIES:
            products.append(lines[i])
        i += 1
    if people:
        groups.append((products, people))
    return [({p for p in re.split(r"[、,，]", "、".join(names)) if p}, None if None in persons else persons)
            for names, persons in groups]


def bind_duty(view, rows):
    product = squeeze(view["product"])
    if "/" in product:
        parts = [bind_duty({"product": part}, rows) for part in product.split("/")]
        same = len({tuple(p["name"] for p in people or ()) for people, _ in parts}) == 1
        return parts[0] if same else (None, "products_differ")
    hits = [people for products, people in rows if product and (
        product in products or any(product in _GROUPS.get(p, ()) for p in products))]
    if not hits:
        hits = [people for products, people in rows if product_matches(product, products)]
    if not hits:
        return None, "no_duty"
    if any(h is None for h in hits):
        return None, "unknown_signer"
    people = list({p["name"]: p for h in hits for p in h}.values())
    return _people(people)


_FAMILY = (
    {"豆粕", "菜粕", "菜籽粕", "大豆", "豆一", "豆二", "粕类"}, {"螺纹钢", "热轧卷板", "热卷", "螺纹", "钢材"},
    {"PTA", "对二甲苯", "PX", "MEG", "乙二醇"}, {"集运指数（欧线）", "集运指数", "集运欧线", "集运指数(欧线)"},
    {"LLDPE", "塑料", "聚乙烯", "PE", "L"}, {"PP", "聚丙烯"}, {"LPG", "液化石油气", "液化气"},
    {"合成橡胶", "丁二烯橡胶"}, {"原木"}, {"短纤", "瓶片"}, {"橡胶", "天然橡胶", "20号胶"},
    {"硅铁", "锰硅", "铁合金"}, {"焦煤", "焦炭", "煤焦"}, {"棕榈油", "豆油", "菜油", "油脂"},
    {"PVC", "聚氯乙烯"}, {"丁二烯", "合成橡胶"}, {"燃料油", "低硫燃料油"}, {"铅"}, {"白银", "黄金", "贵金属"},
)


def product_matches(product, printed):
    if not product:
        return False
    product = squeeze(product)
    printed = {re.sub(r"期货$", "", p) for p in printed}
    if product in printed or any(len(product) > 1 and (product in p or p in product and len(p) > 1) for p in printed):
        return True
    return any(product in family and family & printed for family in _FAMILY)


def _people(people):
    if people is None:
        return None, "unknown_signer"
    if not people:
        return None, "no_signer"
    if len(people) > MAX_COAUTHORS:
        return None, "team"
    return people, "ok"
