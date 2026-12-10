"""Bind anonymous same-report prose to an original, single-product cover."""

from datetime import date
from functools import lru_cache
import re

from .historical_single_fundamental_view import _owner_pattern
from .historical_view_fields import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import detect_page_products
from .native_claim_bylines import _visible
from .native_watermarked_text import native_literal_lines
from .numbered_risk_product_scope import _paper_lines

VERSION = "native-single-report-scope-v2"
_REPORT = r"(?:日报|周报|月报|季报|[一二三四]季报|年报|季度报告|半年度报告|半年度策略|月度报告|周度报告|年度报告|半年报|专题报告|早报|晨报|跟踪报告|策略报告|市场回顾)"
_CALENDAR = r"(?:(?:20\d{2}年(?:度)?|20\d{2})?(?:\d{1,2}月(?:份)?)?)"
_MASTHEAD = r"(?:[\u3400-\u9fff]{2,14}(?:期货|证券)(?:研究所|研究院)?)?"
_DATE = re.compile(r"(?:报告日期[:：]?)?(20\d{2})(?:[-./年]?)(\d{1,2})(?:[-./月]?)(\d{1,2})日?")
_PERIOD = re.compile(r"(20\d{2})(?:[-./年](\d{1,2})[-./月](\d{1,2})日?|(\d{2})(\d{2}))")
_IDENTITY = re.compile(r"(?:作者|研究员|分析师|撰写人|投资咨询证号|投资咨询编号|从业资格证号|报告日期)[:：]\S{2,32}")
_OTHER_OWNER = re.compile(
    r"副产品|替代品|原材料|上游原料|矿端|矿山|精矿|矿石|废铜|铜杆|铜箔|铝棒|铝型材|铝土矿|"
    r"再生铝|轮胎厂|饲料厂|油厂|钢厂|炼厂|代工|电池片|硅片|组件|煤制|油制|"
    r"猪肉(?:消费|需求|库存|供应)|(?:成品油|燃料油|柴油|汽油)(?:消费|需求|库存|供应)|"
    r"外盘|LME|CBOT", re.I
)
_COLLECTION = re.compile(r"合订|合集|合刊|汇编|总览|多品种|跨品种|全品种|综合晨报|多个品种")
_RESTART = re.compile(r"^(?:免责声明|评级说明|分析师声明|法律声明|重要提示)$")
_HEADER_PREFIX = r"(?:[【\[(（]?[一二三四五六七八九十\d]{1,3}[】\])）、.．])?"
_SECTIONS = (r"(?:供给|供应|需求|消费|库存|产量|成本|利润|开工率?|平衡表|供需|策略|观点|"
             r"基本面|行情|产业链|周度数据|核心要点及策略|核心观点|供需平衡表|策略观点)")
_BODY_SECTION = re.compile(
    rf"^{_HEADER_PREFIX}(?:(?:全球|国内|海外|国际|本周|周度|当前|每日|短期)?(?:{_SECTIONS})"
    r"(?:端|方面|分析|跟踪|回顾|展望|预期|推演|趋势|及策略|与展望)?|"
    r"策略观点与展望|出栏量测算|存栏趋势|供需平衡|核心观点|供需展望)"
    r"(?:[:：].{0,32})?$"
)
_DIVIDER = re.compile(
    rf"^{_HEADER_PREFIX}(?:(?:周度|周内|本周|综合)?(?:观点|要点|策略|评估|基本面|行情|数据|供给|供应|需求|库存|成本|利润|产能)"
    r"(?:及策略|及策略推荐|跟踪|梳理|观察|展望|回顾|分析)?|目录|周度观点及策略)(?:[:：].{0,24})?$"
)
_REPORT_CUE = re.compile(_REPORT)


@lru_cache(maxsize=512)
def _patterns(target):
    name = rf"(?:{_owner_pattern(target)})"
    report = re.compile(
        rf"^[-—]*{_MASTHEAD}(?:{_CALENDAR}{name}(?:市场|期货|产业)?{_REPORT}|"
        rf"{_CALENDAR}{_REPORT}[-—:：]{name})(?:{_PERIOD.pattern})?(?:[:：](?P<subtitle>.{{1,42}}))?$",
        re.I,
    )
    chapter = re.compile(rf"^{_HEADER_PREFIX}(?:【{name}】|{name}(?:{_SECTIONS})?(?:端|方面|分析|跟踪|回顾|展望)?)(?:[:：].{{0,30}})?$", re.I)
    return report, chapter


def _products(text):
    return set(detect_page_products({"text": text}))


def _printed_date(text):
    match = _DATE.fullmatch(text)
    if not match:
        return None
    try:
        return date(*map(int, match.groups())).isoformat()
    except ValueError:
        return None


def _report_titles(lines, *, top=.65):
    titles = []
    for line in lines:
        text = line["text"]
        if line["bbox"][1] > top or len(text) > 75 or not _REPORT_CUE.search(text):
            continue
        names = _products(text)
        if not names:
            continue
        if len(names) > 1:
            if line["bbox"][1] < .25 and re.search(r"[、与和/／&+]", text):
                titles.append((line, names))
            continue
        product, = names
        if _patterns(product)[0].fullmatch(text):
            titles.append((line, names))
    return titles


def _chapter_names(line):
    text = line["text"]
    if not 2 <= len(text) <= 48:
        return set()
    names = _products(text)
    return {name for name in names if _patterns(name)[1].fullmatch(text)}


def _typed_chapter(line):
    return _BODY_SECTION.fullmatch(line["text"]) or (
        len(line["text"]) <= 52
        and re.match(r"^(?:全球|国内|海外|国际).{1,5}(?:供需|库存|消费|产量|供应|需求)(?:预期|展望|趋势)[:：]", line["text"])
    )


def _cover(document, target):
    physical = document[0]
    if physical.rotation:
        return None
    printed = _paper_lines(physical)
    titles = _report_titles(printed)
    if not titles or any(names != {target} for _, names in titles):
        return None
    if any(_COLLECTION.search(line["text"]) for line in printed if line["bbox"][1] <= .45):
        return None
    target_titles = [line for line, _ in titles if line["bbox"][3] - line["bbox"][1] >= .011]
    if not target_titles:
        return None
    identity = [line for line in printed if _printed_date(line["text"]) or _IDENTITY.fullmatch(line["text"])]
    dates = {_printed_date(line["text"]) for line in identity} - {None}
    if len(dates) > 1 or not identity:
        return None
    # A date plus the masthead distinguishes the edition where available. A
    # printed research credit is an acceptable additional identity anchor.
    identity.sort(key=lambda line: (not bool(_printed_date(line["text"])), line["bbox"][1]))
    anchors = _visible(physical, [*target_titles[:2], identity[0]])
    return (anchors, next(iter(dates), None)) if anchors else None


def _same_column(line, box):
    x0, _, x1, _ = line["bbox"]
    return min(x1, box[2]) - max(x0, box[0]) > .20 * min(x1 - x0, box[2] - box[0])


def _neighborhood(printed, boxes):
    return [line for line in printed if any(
        _same_column(line, box)
        and line["bbox"][1] <= box[3] + .065 and line["bbox"][3] >= box[1] - .065
        for box in boxes)]


def _current_anchor(physical, printed, boxes, target, headers):
    local = _neighborhood(printed, boxes)
    if not local or any(_products(line["text"]) - {target} for line in local):
        return None
    top = min(box[1] for box in boxes)
    options = []
    for line in printed:
        if line["bbox"][3] > top + .001:
            continue
        named_heading = _chapter_names(line) == {target}
        page_heading = named_heading and line["bbox"][1] <= .15 and line["bbox"][3] - line["bbox"][1] >= .018
        in_column = any(_same_column(line, box) for box in boxes)
        if page_heading or in_column and (named_heading or _typed_chapter(line)):
            options.append(line)
    if not options:
        return None
    # Take the closest printed page heading, and require local target context
    # when the heading itself simply names a metric such as 库存 or 供给.
    opening = max(options, key=lambda line: line["bbox"][3])
    has_named_heading = _chapter_names(opening) == {target}
    if top - opening["bbox"][3] > (.84 if has_named_heading or headers else .68):
        return None
    named = [line for line in local if _products(line["text"]) == {target} and not _OTHER_OWNER.search(line["text"])]
    page_products = set().union(*(_products(line["text"]) for line in printed))
    if not has_named_heading and not named and page_products != {target} and not headers:
        return None
    # A generic heading can locally name the right subject but not transfer
    # ownership through a neighboring coproduct or a competing page section.
    if _OTHER_OWNER.search(opening["text"]):
        return None
    if not has_named_heading and not named:
        named = [line for line, _ in headers] or [line for line in printed
                 if _products(line["text"]) == {target} and not _OTHER_OWNER.search(line["text"])
                 and any(_same_column(line, box) for box in boxes)]
    if not has_named_heading and not named:
        return None
    proof = [opening] + (named[:1] if not has_named_heading else [])
    return _visible(physical, proof)


def _large_images(page):
    area = page.rect.get_area()
    return {info["digest"].hex() for info in page.get_image_info(hashes=True)
            if (info["bbox"][2] - info["bbox"][0]) * (info["bbox"][3] - info["bbox"][1]) >= .50 * area}


def _template_image_hashes(document, index, hashes, cache):
    others = []
    for neighbor in range(max(0, index - 2), min(len(document), index + 3)):
        if neighbor == index:
            continue
        if neighbor not in cache:
            cache[neighbor] = _large_images(document[neighbor])
        others.append(cache[neighbor])
    return {digest for digest in hashes if sum(digest in group for group in others) >= 2}


def cover_product_scope(row, page, physical, products=None):
    """Verify the PDF cover, edition and local chapter before inheriting a product."""
    document = physical.parent
    number = row.get("page_number")
    target = PRODUCT_SYNONYMS.get(row.get("target_product"), row.get("target_product"))
    evidence = row.get("evidence") or {}
    boxes = evidence.get("bboxes")
    quote = _text(row.get("quote"))
    subject = _text(row.get("subject"))
    declared = {PRODUCT_SYNONYMS.get(product, product) for product in products or ()}
    if (not document or not isinstance(number, int) or not 2 <= number <= len(document) <= 60
            or physical.number + 1 != number or page["page_number"] != number or physical.rotation
            or evidence.get("page_number") != number or not boxes or not quote or target not in PRODUCT_CATALOG
            or evidence.get("source_kind") not in {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
            or declared - {target} or _products(quote + "。" + subject) - {target} or _OTHER_OWNER.search(quote)):
        return None
    if not native_literal_lines(physical, evidence, row["quote"]):
        return None
    checked_cover = _cover(document, target)
    if not checked_cover:
        return None
    cover_lines, cover_date = checked_cover
    checked, dividers, backgrounds = [], [], {}
    image_cache = {}
    legal = False
    for index in range(1, len(document)):
        item = document[index]
        if item.rotation:
            return None
        lines = _paper_lines(item)
        if len(lines) < 3 and index + 1 <= number:
            labels = [line for line in lines if _DIVIDER.fullmatch(line["text"]) or _chapter_names(line) == {target}]
            valid = _visible(item, labels) if len(labels) == 1 else None
            if not valid:
                return None
            dividers.extend(valid)
        if any(_COLLECTION.search(line["text"]) for line in lines[:8]):
            return None
        apparent_cover = any(_IDENTITY.fullmatch(line["text"]) for line in lines[:14])
        headers = _report_titles(lines, top=.65 if apparent_cover else .22)
        if any(names != {target} for _, names in headers):
            return None
        date_limit = .75 if apparent_cover else .22
        header_dates = {_printed_date(line["text"]) for line in lines if line["bbox"][1] < date_limit} - {None}
        if headers and ((cover_date and header_dates - {cover_date}) or (apparent_cover and header_dates)):
            return None
        if any(_chapter_names(line) - {target} for line in lines
               if line["bbox"][1] < .34 or re.search(r"[【：:]", line["text"])):
            return None
        if any(_RESTART.fullmatch(line["text"]) for line in lines[:8]):
            legal = True
        if legal and (index + 1 == number or headers):
            return None
        if index + 1 <= number:
            # Image-only inserts can hide another edition or scope. A full-page
            # raster on an intermediate folio does not qualify as native proof.
            if index not in image_cache:
                image_cache[index] = _large_images(item)
            images = image_cache[index]
            if images:
                repeated = _template_image_hashes(document, index, images, image_cache)
                if images != repeated:
                    return None
                backgrounds[str(index + 1)] = sorted(repeated)
            checked.append(index + 1)
        if index + 1 == number:
            current = _current_anchor(physical, lines, boxes, target, headers)
            if not current:
                return None
    return {"version": VERSION, "scope": "original_cover_and_current_single_product_chapter", "product": target,
            "cover_date": cover_date, "checked_folios": checked, "repeated_backgrounds": backgrounds,
            "lines": [*cover_lines, *dividers, *current]}
