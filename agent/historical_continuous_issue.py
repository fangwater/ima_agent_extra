"""Restore archived pages proved by a complete native single-issue pagination sequence."""

from collections import Counter
from datetime import date
import re

import pymupdf

from .historical_edition_identity_preflight import BODY, DATE, ISSUE, clean, native_lines, title_strings
from .historical_same_issue_pages import _dated_titles, _digest, _restore_tasks, _skip_rows
from .paths import sha256
from .prepare import PYMUPDF_LOCK

ADAPTER = "historical-archived-edition-v2"
VERSION = "historical-continuous-issue-v1"
_UNPROVED = "historical_edition_unproved"
_TAIL = "historical_daily_compilation_tail"
_FOLIO = re.compile(r"(?:第)?(?P<page>[1-9]\d{0,2})(?P<separator>/|of|页共)(?P<total>[1-9]\d{0,2})(?:页)?", re.I)
_COMPILATION = re.compile(r"汇编|合订|同类报告合集|多期合集|历史报告合集")
_RESEARCH = re.compile(r"[\u4e00-\u9fff]{0,18}(?:研究所|研究院|研究部|研究中心|研发中心|投资咨询部)")
_GENRE = re.compile(r"(?P<scope>[\u4e00-\u9fff]{2,14})(?:研发报告|研究报告)")
_GENERIC = {"期货", "市场", "每日", "行业", "证券", "投资", "商品", "期权"}


def _folio(page, number, count):
    marks = []
    for line in page:
        if line["box"][1] < .90:
            continue
        if parsed := _FOLIO.fullmatch(clean(line["text"])):
            marks.append((parsed, line))
    if len(marks) != 1:
        return None
    parsed, line = marks[0]
    if (int(parsed["page"]), int(parsed["total"])) != (number, count):
        return None
    return parsed["separator"].lower(), line


def _mastheads(page):
    research, genre = [], []
    for line in page:
        if line["box"][3] > .083:
            continue
        text = clean(line["text"])
        if _RESEARCH.fullmatch(text):
            research.append(line)
        if (parsed := _GENRE.fullmatch(text)) and parsed["scope"] not in _GENERIC:
            genre.append(line)
    if len(research) != 1 or len(genre) != 1:
        return None
    a, b = research[0]["box"], genre[0]["box"]
    if abs((a[0]+a[2]) / 2 - (b[0]+b[2]) / 2) < .24 or abs(a[1] - b[1]) > .033:
        return None
    return research[0], genre[0]


def _same_position(left, right, tolerance):
    return max(abs(a-b) for a, b in zip(left["box"], right["box"])) <= tolerance


def _page_dates(lines):
    values = set()
    for line in lines:
        text = clean(line["text"])
        box = line["box"]
        if box[1] > .30 or BODY.search(text):
            continue
        for match in DATE.finditer(text):
            prefix, suffix = text[:match.start()], text[match.end():]
            labeled = ISSUE.fullmatch(prefix)
            masthead = box[1] <= .115 and (prefix or not suffix)
            if labeled or masthead:
                try:
                    values.add(date(*(int(part) for part in match.groups())).isoformat())
                except ValueError:
                    return None
    return values


def prove_continuous_pages(lines, *, issue_hint=None):
    """Bind a dated cover through unchanged dual mastheads and whole-document folios."""
    count = len(lines)
    if count < 2:
        return None
    cover, cover_dates = _dated_titles(lines[0], .20)
    if len(cover) != 1:
        return None
    (title, issue), anchors = next(iter(cover.items()))
    if (cover_dates != {issue} or len(anchors) != 1 or anchors[0]["binding"] != "native_line"
            or (issue_hint and date.fromisoformat(str(issue_hint)).isoformat() != issue)):
        return None
    page_proofs = []
    for number, page in enumerate(lines, 1):
        if any(line["box"][1] < .23 and _COMPILATION.search(clean(line["text"])) for line in page):
            return None
        foot, headings = _folio(page, number, count), _mastheads(page)
        if not foot or not headings:
            return None
        style, marker = foot
        owner, series = headings
        issues = _page_dates(page)
        if issues is None or issues - {issue}:
            return None
        if number > 1:
            dated, dates = _dated_titles(page, .24)
            titles = set(title_strings(page, .22))
            if dates - {issue} or set(dated) - {(title, issue)} or titles - {title}:
                return None
            first = page_proofs[0]
            if (
                style != first["folio_style"] or not _same_position(first["folio"], marker, .013)
                or clean(first["research_header"]["text"]) != clean(owner["text"])
                or clean(first["series_header"]["text"]) != clean(series["text"])
                or not _same_position(first["research_header"], owner, .008)
                or not _same_position(first["series_header"], series, .008)
            ):
                return None
        page_proofs.append({"page_number": number, "folio": marker, "folio_style": style,
                            "research_header": owner, "series_header": series})
    return {"title": title, "issue": issue, "cover": anchors[0], "pages": page_proofs}


def inspect_continuity(pdf, *, expected_count, issue_hint=None):
    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != expected_count:
            raise ValueError("Continuing issue page count differs from its archive")
        first_page = source[0]
        first = first_page.rect
        cover = native_lines(first_page)
        if not _mastheads(cover) or not _folio(cover, 1, expected_count) or not _dated_titles(cover, .20)[0]:
            return None
        pages = [cover]
        for page in source:
            if page.rotation or abs(page.rect.width - first.width) > .5 or abs(page.rect.height - first.height) > .5:
                return None
            if page.number:
                pages.append(native_lines(page))
    return prove_continuous_pages(pages, issue_hint=issue_hint)


def restore_continuous_issue(route, effective, edition, pdf, parent):
    count = parent["page_count"]
    blocked = {}
    for number, reason in _skip_rows(route, effective, edition, parent):
        blocked.setdefault(number, set()).add(reason)
    tasks = Counter(item["page_number"] for item in route.get("page_tasks", ()))
    if set(tasks) != set(range(1, count + 1)) or any(n != 1 for n in tasks.values()):
        return effective, edition
    if any(_TAIL in reasons for reasons in blocked.values()):
        return effective, edition
    candidates = {
        number for number, reason in edition["blocked_pages"]
        if reason == _UNPROVED and blocked[number] == {_UNPROVED} and 2 <= number <= count
    }
    if not candidates:
        return effective, edition
    source_sha = parent["pdf_sha256"]
    if (route.get("pdf_sha256") != source_sha or effective.get("pdf_sha256") != source_sha
            or route.get("page_count") != count or effective.get("page_count") != count or sha256(pdf) != source_sha):
        raise ValueError("Continuing issue source identity differs from its archive")
    proof = inspect_continuity(pdf, expected_count=count, issue_hint=parent.get("report_date"))
    if not proof:
        return effective, edition

    updated = {
        **effective,
        **{key: _restore_tasks(route, effective, key, candidates) for key in ("page_tasks", "table_tasks")},
        "skipped_pages": [
            row for row in effective.get("skipped_pages", ())
            if row["page_number"] not in candidates or row["reason"] != _UNPROVED
        ],
    }
    audit = {
        **edition, "adapter": ADAPTER,
        "active_pages": sorted(set(edition["active_pages"]) | candidates),
        "blocked_pages": [pair for pair in edition["blocked_pages"] if pair[0] not in candidates],
        "effective_route_sha256": _digest(updated),
        "continuous_issue_restoration": {
            "version": VERSION, "pdf_sha256": source_sha,
            "previous_effective_route_sha256": _digest(effective),
            "restored_pages": sorted(candidates), **proof,
        },
    }
    return updated, audit
