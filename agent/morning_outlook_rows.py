"""Locate morning-notice ratings in their ruled product rows, including explicit groups."""

from datetime import date
import re

import pymupdf

from .contract_outlook_grid import correct as correct_outlook
from .luna_digest_v2_router import normalize_binding_text as text
from .paths import local_path, sha256
from .prepare import PYMUPDF_LOCK, _bbox
from .price_read_protection import OUTLOOK_ROW_PENDING, PRODUCT_CONFLICT
from .view_driver_cells import _ROW_TARGETS

VERSION = "morning-outlook-rows-v1"
_HEADERS = ("板块", "品种", "多（空）", "推荐理由")
_BODY_STARTS = {"【行情复盘】", "【行情回顾】"}
_OWNER = "格林大华期货研究院"
_ISSUE = re.compile(r"(20\d{2})年(\d{1,2})月(\d{1,2})日(?:星期[一二三四五六日天])?")
_UP = {"偏多", "震荡偏多", "震荡偏强", "偏强震荡"}
_DOWN = {"偏空", "震荡偏空", "偏空震荡", "震荡偏弱", "弱势震荡"}
_RANGE = {"低位震荡", "区间震荡", "窄幅震荡", "震荡", "宽幅震荡"}
_RATINGS = _UP | _DOWN | _RANGE
_BEARISH_RANGE = {"震荡偏空", "偏空震荡", "震荡偏弱", "弱势震荡"}
_BULLISH_RANGE = {"震荡偏多", "震荡偏强", "偏强震荡"}


def _target(label):
    return _ROW_TARGETS.get(text(label or "").casefold())


def surface(row):
    evidence = row.get("evidence") or {}
    quote = text(row.get("quote") or "")
    return (
        row.get("review_status") == "needs_code_repair"
        and row.get("diagnostics") == [PRODUCT_CONFLICT]
        and row.get("stance_type") == "price_outlook" and row.get("topic_slot") == "price"
        and row.get("kind") in {"forecast", "viewpoint"} and row.get("assertion_role") == "forecast_or_view"
        and row.get("attribution_kind") == "author" and row.get("strategy_action") == "none"
        and row.get("horizon_bucket") in {None, "unspecified"} and row.get("price_level") in {None, "unknown"}
        and not any(row.get(k) for k in (
            "condition_text", "horizon_text", "horizon_start", "horizon_end", "contract", "entry_zone",
            "stop_loss", "target_zone", "long_leg", "short_leg",
        ))
        and bool(_target(row.get("target_product"))) and quote in _RATINGS
        and evidence.get("source_kind") == "native_block" and len(evidence.get("bboxes") or ()) == 1
    )


def _lines(page):
    return [
        {"id": f"p{page.number + 1}-morning-b{index}-l{number}", "text": value, "box": line["bbox"]}
        for index, block in enumerate(page.get_text("dict")["blocks"]) if block["type"] == 0
        for number, line in enumerate(block["lines"])
        if (value := text("".join(span["text"] for span in line["spans"])))
    ]


def _one(lines, value):
    matches = [line for line in lines if line["text"] == value]
    return matches[0] if len(matches) == 1 else None


def _center(box, *, axis=0):
    return (box[axis] + box[axis + 2]) / 2


def _cell(page, lines):
    boxes = [line["box"] for line in lines]
    union = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
    return {
        "id": "+".join(line["id"] for line in lines), "page_number": page.number + 1,
        "text": "".join(line["text"] for line in lines), "bbox": _bbox(union, page),
        "line_ids": [line["id"] for line in lines],
    }


def _rulings(page, product_x, rating_x, rationale_x):
    return sorted({
        tuple(round(float(n), 3) for n in path["rect"])
        for path in page.get_drawings()
        if path["type"] == "s" and len(path["items"]) == 1 and path["items"][0][0] == "l"
        and path["rect"].height < .15 and path["rect"].x0 < product_x < rating_x < rationale_x < path["rect"].x1
    }, key=lambda box: box[1])


def _cover(physical):
    if physical.rotation:
        return None
    lines = _lines(physical)
    masthead, owner = _one(lines, "早盘提示"), _one(lines, _OWNER)
    headings = [_one(lines, s) for s in _HEADERS]
    issue_lines = [(line, match) for line in lines if (match := _ISSUE.fullmatch(line["text"]))]
    if not masthead or not owner or not all(headings) or len(issue_lines) != 1:
        return None
    if max(_center(h["box"], axis=1) for h in headings) - min(_center(h["box"], axis=1) for h in headings) > 2:
        return None
    if any(a["box"][2] >= b["box"][0] for a, b in zip(headings, headings[1:])):
        return None
    issue, match = issue_lines[0]
    if not masthead["box"][3] < issue["box"][1] < issue["box"][3] < headings[0]["box"][1]:
        return None
    try:
        day = date(*map(int, match.groups())).isoformat()
    except ValueError:
        return None
    signatures = {}
    for line in lines:
        match = re.fullmatch(r"研究员[:：]([\u4e00-\u9fff]{2,4})", line["text"])
        if not match or not issue["box"][3] < line["box"][1] < headings[0]["box"][1]:
            continue
        levels = [l for l in lines if abs(_center(line["box"], axis=1) - _center(l["box"], axis=1)) <= 2]
        certs = [[l for l in levels if re.fullmatch(rf"{label}[:：]{value}[0-9]{{7}}", l["text"])]
                 for label, value in (("从业资格", "F"), ("交易咨询资格", "Z"))]
        if all(len(c) == 1 and c[0]["box"][0] > line["box"][2] for c in certs):
            signatures.setdefault(match[1], []).append([_cell(physical, [line]), *(_cell(physical, c) for c in certs)])
    return {
        "issue": {"day": day, **_cell(physical, [issue])},
        "masthead": _cell(physical, [masthead]), "owner": _cell(physical, [owner]),
        "headings": headings, "signatures": signatures,
    }


def _rating_fields(row, quote):
    sign = "bullish" if quote in _UP else "bearish" if quote in _DOWN else "range"
    directions = ({"up"} if quote in _UP else {"down"} if quote in _DOWN else {"range"})
    if quote in _BULLISH_RANGE | _BEARISH_RANGE:
        directions.add("range")
    return (
        row.get("price_implication") == sign and row.get("direction") in directions
        and row.get("price_direction") in directions
        and row.get("metric_direction") in directions | {"unknown", "range"}
    )


def _contains(outer, inner, margin=.4):
    return all(outer[i] - margin <= inner[i] for i in (0, 1)) and all(
        inner[i] <= outer[i] + margin for i in (2, 3)
    )


def _body_rows(physical, headings, *, ratings=_RATINGS):
    lines = _lines(physical)
    x = [_center(line["box"]) for line in headings]
    rulings = _rulings(physical, *x[1:])
    if physical.number == 0:
        middle = _center(headings[0]["box"], axis=1)
        head = [i for i, (upper, lower) in enumerate(zip(rulings, rulings[1:])) if upper[1] < middle < lower[1]]
        if len(head) != 1:
            return
        rulings = rulings[head[0] + 1:]
    label_left, label_right = (x[0] + x[1]) / 2, (x[1] + x[2]) / 2
    for upper, lower in zip(rulings, rulings[1:]):
        if lower[1] - upper[1] < 20:
            continue
        inside = [line for line in lines if upper[1] < line["box"][1] < line["box"][3] < lower[1]]
        rationale = [line for line in inside if line["text"] in _BODY_STARTS and line["box"][0] > headings[2]["box"][2]
                     and line["box"][3] - upper[1] <= 25 and line["box"][2] < x[-1]]
        if len(rationale) != 1:
            continue
        rating_right = rationale[0]["box"][0]
        rating = [line for line in inside if label_right < _center(line["box"]) < rating_right]
        labels = sorted([line for line in inside if label_left < _center(line["box"]) < label_right],
                        key=lambda line: line["box"][1])
        if len(rating) != 1 or not labels or rating[0]["text"] not in ratings:
            continue
        if not _contains((label_right, upper[1], rating_right, lower[1]), rating[0]["box"]):
            continue
        group = "".join(line["text"] for line in labels)
        products = [_target(label) for label in re.split(r"[、，,]", group)]
        label_mid = (labels[0]["box"][1] + labels[-1]["box"][3]) / 2
        if (not all(products) or len(set(products)) != len(products)
                or abs(label_mid - _center(rating[0]["box"], axis=1)) > 2):
            continue
        if any(not _contains((label_left, upper[1], label_right, lower[1]), line["box"]) for line in labels):
            continue
        yield {
            "products": products, "product": _cell(physical, labels), "rating": _cell(physical, rating),
            "row_separators": [_bbox(box, physical) for box in (upper, lower)],
            "rationale_start": _cell(physical, rationale),
        }


def _original_rating(row, physical, normalized, rows):
    width, height = physical.rect.width, physical.rect.height
    a, b, c, d = normalized
    archived = (a * width, b * height, c * width, d * height)
    captured = [line for line in _lines(physical) if _contains(archived, line["box"])]
    if "".join(line["text"] for line in captured) != text(row["evidence"].get("matched_text") or ""):
        return False
    ratings = [line for line in captured if line["text"] == text(row["quote"])]
    if len(ratings) != 1 or len(captured) < 2:
        return False
    quote, = ratings
    label_lines = [line["text"] for line in captured if line is not quote]
    label = "".join(label_lines)
    matches = [entry for entry in rows if entry["rating"]["text"] == quote["text"]
               and _contains(normalized, entry["rating"]["bbox"], margin=.001)
               and any(_target(label.rstrip("、，,")) == product for product in entry["products"])]
    return len(matches) == 1


def analyze(row, physical, *, expected_issue=None, cache=None):
    if (not surface(row) or physical.rotation or row["page_number"] != physical.number + 1
            or row["evidence"].get("page_number") != row["page_number"]):
        return None
    quote = text(row["quote"])
    if not _rating_fields(row, quote):
        return None
    cache = {} if cache is None else cache
    cover = physical.parent[0]
    if "morning_cover" not in cache:
        cache["morning_cover"] = _cover(cover)
    masthead = cache["morning_cover"]
    if not masthead or (expected_issue and masthead["issue"]["day"] != str(expected_issue)):
        return None
    if cover.rect.width != physical.rect.width or cover.rect.height != physical.rect.height:
        return None
    author = row.get("attribution_name")
    matches = masthead["signatures"].get(author, [])
    if author not in {None, _OWNER} and len(matches) != 1:
        return None
    headings = masthead["headings"]
    key = ("morning_rows", physical.number)
    if key not in cache:
        cache[key] = list(_body_rows(physical, headings))
    target = _target(row["target_product"])
    owner_rows = [entry for entry in cache[key] if target in entry["products"]]
    if len(owner_rows) != 1 or owner_rows[0]["rating"]["text"] != quote:
        return None
    entry = owner_rows[0]
    original = row["evidence"]["bboxes"][0]
    if not _original_rating(row, physical, original, cache[key]):
        return None
    labels = re.split(r"[、，,]", entry["product"]["text"])
    target_label = next(label for label in labels if _target(label) == target)
    subject = text(row.get("subject") or "")
    possible = {target, target_label, ""}
    summary = text(row.get("statement") or "").rstrip("。")
    plain = {p + suffix + quote for p in possible for suffix in (("",) if not p else ("", "观点", "期价", "价格", "价"))}
    plain |= {p + "观点为" + quote for p in possible if p}
    plain |= {p + form + quote for p in possible if p for form in ("预计", "价格预计", "期价预计")}
    plain |= {p + quote + "看待" for p in possible if p}
    unverified = [tag for tag in row.get("driver_tags") or () if text(tag) not in {quote, target_label, target}]
    cells = {"product": entry["product"], "rating": entry["rating"]}
    columns = {key: _cell(cover, [headings[i]]) for key, i in (("product_header", 1), ("rating_header", 2))}
    cells = {**columns, **cells}
    return {
        "rule_version": VERSION, "layout": "morning_product_recommendation_rows", "page_number": row["page_number"],
        "issue": masthead["issue"], "target": target, "contract_from_source": None, "raw_contract": None,
        "printed_products": entry["products"], "rating": quote, "printed_implication": row["price_implication"],
        "cells": cells, "source_credit": masthead["owner"], "masthead": masthead["masthead"],
        "validated_author": matches[0] if matches else [], "row_separators": entry["row_separators"],
        "rationale_start": entry["rationale_start"], "unverified_driver_tags": unverified,
        "statement_needs_review": summary not in plain or _target(subject) != target,
        "original_binding": row["evidence"], "admission": False,
    }


def correct(row, proof, *, run_review=False):
    return correct_outlook(row, proof, run_review=run_review, rule_version=VERSION)


def review_source(row):
    if OUTLOOK_ROW_PENDING in (row.get("diagnostics") or ()):
        for repair in reversed(row.get("code_repairs") or ()):
            if repair.get("rule_version") == VERSION:
                return repair["source_proof"]
    return {}


def reconcile_initial_views(rows, pages, pdf, digest, *, run_review):
    selected = [(i, row) for i, row in enumerate(rows) if row["page_number"] in pages and surface(row)]
    if not selected:
        return rows
    path = local_path(pdf)
    if sha256(path) != digest:
        raise ValueError("Morning outlook PDF differs from its pinned source")
    revised = list(rows)
    with PYMUPDF_LOCK, pymupdf.open(path) as doc:
        cache = {}
        for index, row in selected:
            n = row["page_number"]
            if 1 <= n <= len(doc) and (proof := analyze(row, doc[n - 1], cache=cache)):
                revised[index] = correct(row, proof, run_review=run_review)
    return revised
