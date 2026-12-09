"""Restore only archived tasks on a native page bearing the cover's dated title."""

from datetime import date
import hashlib
import json
import re

import pymupdf

from .historical_edition_identity_preflight import BODY, DATE, ISSUE, clean, native_lines, title_strings
from .paths import sha256
from .prepare import PYMUPDF_LOCK

VERSION = "historical-same-issue-page-v1"
_UNPROVED = "historical_edition_unproved"
_OLD_TAIL = "historical_daily_compilation_tail"
_TASKS = ("page_tasks", "table_tasks")
_WEEKDAY = re.compile(r"星期[一二三四五六日天]|周[一二三四五六日天]")


def _digest(value):
    payload = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def _dated_titles(lines, top):
    """Find direct title/date identity in a native line or a single masthead row."""
    pairs = {}
    conflicts = set()
    detached = []
    for line in lines:
        if line["box"][1] >= top:
            continue
        text = clean(line["text"])
        matches = list(DATE.finditer(text))
        if len(matches) != 1 or BODY.search(text):
            continue
        match = matches[0]
        try:
            issue = date(*(int(part) for part in match.groups())).isoformat()
        except ValueError:
            continue
        prefix = text[:match.start()].rstrip("：:|")
        if ISSUE.fullmatch(prefix):
            prefix = ""
        suffix = _WEEKDAY.sub("", text[match.end():]).lstrip("：:|")
        # A standalone labeled date can veto another date, but cannot prove
        # association with an independently positioned title.
        if not prefix and not suffix:
            if ISSUE.fullmatch(text[:match.start()]):
                conflicts.add(issue)
            if line["box"][1] < .115 and line["box"][0] >= .66:
                detached.append((issue, line))
            continue
        if prefix and suffix:
            continue
        title = prefix or suffix
        if len(title) < 6 or title not in title_strings([{"text": title, "box": line["box"]}], top):
            continue
        key = title, issue
        pairs.setdefault(key, []).append({"title": line, "date": line, "binding": "native_line"})
        conflicts.add(issue)
    for issue, issue_line in detached:
        y0, y1 = issue_line["box"][1], issue_line["box"][3]
        aligned = [
            (title, candidate)
            for candidate in lines
            if abs(candidate["box"][1] - y0) <= .004
            and abs(candidate["box"][3] - y1) <= .004
            for title in title_strings([candidate], .115)
        ]
        if len(aligned) != 1:
            continue
        title, title_line = aligned[0]
        if (
            len(title) < 6 or DATE.search(title_line["text"])
            or title_line["box"][0] > .30 or title_line["box"][2] > .60
        ):
            continue
        pairs.setdefault((title, issue), []).append(
            {"title": title_line, "date": issue_line, "binding": "repeated_masthead_row"},
        )
        conflicts.add(issue)
    return pairs, conflicts


def _proof(cover, target, issue_hint, number):
    cover_pairs, cover_dates = cover
    target_pairs, target_dates = target
    shared = cover_pairs.keys() & target_pairs.keys()
    if len(shared) != 1:
        return None
    title, issue = next(iter(shared))
    if (
        cover_dates != {issue} or target_dates != {issue}
        or (issue_hint and issue_hint != issue)
        or len(cover_pairs[(title, issue)]) != 1 or len(target_pairs[(title, issue)]) != 1
    ):
        return None
    cover_anchor = cover_pairs[(title, issue)][0]
    target_anchor = target_pairs[(title, issue)][0]
    if cover_anchor["binding"] != target_anchor["binding"]:
        return None
    if cover_anchor["binding"] == "repeated_masthead_row" and any(
        abs(cover_anchor[field]["box"][axis] - target_anchor[field]["box"][axis]) > .012
        for field, axes in (("title", (0, 1)), ("date", (1, 2))) for axis in axes
    ):
        return None
    return {
        "page_number": number, "title": title, "issue": issue,
        "cover": {"page_number": 1, **cover_anchor},
        "target": {"page_number": number, **target_anchor},
    }


def _skip_rows(route, effective, edition, parent):
    for container in (route, effective, parent):
        for item in container.get("skipped_pages", ()):
            yield item["page_number"], item["reason"]
    yield from (tuple(record) for record in edition.get("blocked_pages", ()))


def _restore_tasks(route, effective, key, restored):
    current = effective.get(key, ())
    retained = {_digest(task): task for task in current}
    authoritative = [
        retained.pop(_digest(task), task)
        for task in route.get(key, ())
        if task["page_number"] in restored or _digest(task) in retained
    ]
    return [*authoritative, *retained.values()]


def restore_same_issue_pages(route, effective, edition, pdf, parent):
    """Return a copied route and audit after a direct same-title/same-issue check."""
    by_page = {}
    older = set()
    count = parent.get("page_count")
    if type(count) is not int or count < 1:
        raise ValueError("Same-issue restoration requires the archived physical page count")
    for number, reason in _skip_rows(route, effective, edition, parent):
        by_page.setdefault(number, set()).add(reason)
        if reason == _OLD_TAIL:
            older.add(number)
    cutoff = min(older, default=count + 1)
    original_task_pages = {
        task["page_number"] for key in _TASKS for task in route.get(key, ())
    }
    candidates = {
        number for number, reason in edition.get("blocked_pages", ())
        if reason == _UNPROVED and by_page[number] == {_UNPROVED}
        and number in original_task_pages and 2 <= number < cutoff and number <= count
    }
    if not candidates:
        return effective, edition

    expected_sha = parent.get("pdf_sha256")
    if (
        not expected_sha or route.get("pdf_sha256") != expected_sha
        or effective.get("pdf_sha256") != expected_sha
        or route.get("page_count") != count or effective.get("page_count") != count
        or sha256(pdf) != expected_sha
    ):
        raise ValueError("Same-issue restoration source identity differs from the archived PDF")

    with PYMUPDF_LOCK, pymupdf.open(pdf) as source:
        if len(source) != count:
            raise ValueError("Same-issue restoration PDF page count differs from the archived route")
        cover = _dated_titles(native_lines(source[0]), .34)
        proofs = [
            proof for number in sorted(candidates)
            if (proof := _proof(cover, _dated_titles(native_lines(source[number - 1]), .115),
                                parent.get("report_date"), number))
        ]
    if not proofs:
        return effective, edition

    restored = {proof["page_number"] for proof in proofs}
    updated = {
        **effective,
        **{key: _restore_tasks(route, effective, key, restored) for key in _TASKS},
        "skipped_pages": [
            item for item in effective.get("skipped_pages", ())
            if item["page_number"] not in restored or item["reason"] != _UNPROVED
        ],
    }
    audit = {
        **edition,
        "active_pages": sorted(set(edition["active_pages"]) | restored),
        "blocked_pages": [record for record in edition["blocked_pages"] if record[0] not in restored],
        "effective_route_sha256": _digest(updated),
        "same_issue_restoration": {
            "version": VERSION, "pdf_sha256": expected_sha,
            "previous_effective_route_sha256": _digest(effective), "pages": proofs,
        },
    }
    return updated, audit
