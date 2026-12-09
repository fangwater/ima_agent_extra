"""Prove printed positions and ratings separately in a dual-panel daily chart.

The result describes source coverage and conflicting fields. It has no path
to view admission or database writes.
"""

from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import pymupdf

from .historical_continuous_issue import restore_continuous_issue
from .historical_quote_claim_identity import _same_rows, _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import _page_ocr_lines
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json
from .prepare import _bounded_dpi, _encode_png_with_sha, _pixels
from .price_read_protection import UNPROVEN, price_evidence_hold
from .scanned_basis_prepared import prepared_path_matches
from .scanned_daily_comment_rows import _runs
from .view_driver_cells import _locate, _names, _position_read, _strip_name, _text, driver_cell

VERSION = "position-outlook-grid-audit-v1"
_PANELS = ("宏观/黑色建材", "农业/能化/有色")
_DIRECTION_FOR_RATING = {"bullish": "up", "bearish": "down", "range": "range", "neutral": "flat"}


def _anchors(lines, texts):
    result = []
    for value in texts:
        found = [line for line in lines if _text(line["text"]) == value]
        if len(found) != 1:
            return None
        result.extend(found)
    return result


def _geometry(lines, physical):
    labels = _anchors(lines, _PANELS)
    headings = sorted((line for line in lines if _text(line["text"]) == "观点"),
                      key=lambda line: line["bbox"][0])
    if not labels or len(headings) != 2:
        return None
    row = (labels[0], headings[0], labels[1], headings[1])
    boxes = [line["bbox"] for line in row]
    if (max(b[1] for b in boxes) > min(b[3] for b in boxes)
            or any(a[2] >= b[0] for a, b in zip(boxes, boxes[1:]))):
        return None
    pix = physical.get_pixmap(alpha=False, colorspace=pymupdf.csRGB)
    rgb = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
    h, w = rgb.shape[:2]
    header_colors = []
    for x0, y0, x1, y1 in boxes:
        crop = rgb[round(y0*h):round(y1*h), round(x0*w):round(x1*w)]
        if not crop.size:
            return None
        red, green, blue = (int(v) for v in np.median(crop.reshape(-1, 3), axis=0))
        header_colors.append([red, green, blue])
    if (not all(b - r > 38 and g - r > 28 for r, g, b in header_colors[:2])
            or not all(r - g > 40 and g - b > 38 for r, g, b in header_colors[2:])):
        return None
    return row, header_colors, rgb


def _row_grid(label, cell, geometry):
    headers, colors, rgb = geometry
    h, w = rgb.shape[:2]
    a, b = label["bbox"], cell["bbox"]
    center = (a[0] + a[2]) / 2
    index = int(center > (headers[1]["bbox"][2] + headers[2]["bbox"][0]) / 2)
    label_head, cell_head = headers[2*index:2*index+2]
    between_heads = (label_head["bbox"][2], cell_head["bbox"][0])
    lo = max(a[2], between_heads[0])
    hi = min(b[0], between_heads[1])
    if lo >= hi or min(a[3], b[3]) <= max(a[1], b[1]):
        return None
    # Thin white rules separate the differently tinted rows and panels.
    lows = rgb.min(axis=2)
    near_white = (lows > 227) & (rgb.max(axis=2) - lows < 19)
    top = round(max(line["bbox"][3] for line in headers)*h)
    body = lows[top:round(.91*h)] > 224
    divider = _runs(np.flatnonzero(body[:, round(lo*w):round(hi*w)].mean(axis=0) > .94) + round(lo*w))
    if len(divider) != 1 or divider[0][1] - divider[0][0] > .009*w:
        return None
    from_x, to_x = round((a[0]+a[2])*w/2), round((b[0]+b[2])*w/2)
    horizontals = _runs(np.flatnonzero(near_white[:, from_x:to_x].mean(axis=1) > .90))
    edges = [round((u+v)/2) if v-u <= .018*h else u
             for u,v in horizontals if top <= u <= .94*h]
    row_bounds = [(u,v) for u,v in zip(edges, edges[1:])
                  if .03*h < v-u < .16*h and u <= min(a[1],b[1])*h < max(a[3],b[3])*h <= v]
    if len(row_bounds) != 1:
        return None
    return {"panel_header": label_head, "opinion_header": cell_head, "header_colors": colors,
            "x_separator_pixels": list(divider[0]), "y_row_pixels": list(row_bounds[0]), "pixel_size": [w,h]}



def has_position_diagnostic(row):
    diagnostics = set(row.get("diagnostics") or ())
    return UNPROVEN in diagnostics and diagnostics <= {UNPROVEN, "driver_cell_summary_or_role_unconfirmed"}

def prove(row, routed, physical, prepared, *, page_cache=None):
    """Separate original row ownership, position movement, and explicit price rating."""
    original = row.get("evidence") or {}
    number = row["page_number"]
    names = _names(row["target_product"])
    if (not has_position_diagnostic(row) or row.get("topic_slot") != "other"
            or row.get("stance_type") != "fundamental_driver" or row.get("assertion_role") != "monitoring"
            or not original or original.get("source_kind") != "ocr_line"
            or physical.rotation or physical.number + 1 != number or routed["page_number"] != number):
        return "outside_position_scope", None
    text = physical.get_text()
    if "主力动向" not in text or "GOLDTRUST FUTURES" not in text or "情景假设" in text:
        return "original_section_unproved", None
    frozen = prepared["pages"][number-1]
    ocr = frozen.get("ocr") or {}
    rois = ocr.get("rois", ())
    if (frozen["rotation"] or physical.rect.width != frozen["width"] or physical.rect.height != frozen["height"]
            or ocr.get("status") != "complete" or len(rois) != 1 or rois[0].get("bbox") != [0,0,1,1]
            or rois[0].get("status") != "complete"):
        return "one_full_page_roi_unproved", None
    frozen_lines, lines = _page_ocr_lines(frozen), _page_ocr_lines(routed)
    keys = ("ocr_id", "text", "bbox", "roi_id", "roi_kind")
    if ([[line.get(k) for k in keys] for line in lines] != [[line.get(k) for k in keys] for line in frozen_lines]
            or len({line["ocr_id"] for line in lines}) != len(lines)):
        return "route_ocr_mismatch", None
    quote, _ = _strip_name(_text(row["quote"]), names)
    reading = _position_read(quote, True)
    if not reading:
        return "complete_printed_position_unproved", None
    position = _locate(quote, quote, names, routed, position=True, combined=True)
    if not position or position["source_kind"] != "ocr_line":
        return "unique_target_row_unproved", None
    units = {line["ocr_id"]: line for line in lines}
    old_ids = original.get("block_ids") or []
    if len(old_ids) != 1 or old_ids[0] not in units:
        return "prior_cell_unproved", None
    first_match = units[old_ids[0]]
    if ([first_match["bbox"]] != original.get("bboxes") or first_match["text"] != original.get("matched_text")
            or _text(first_match["text"]) != quote):
        return "prior_cell_unproved", None
    target = units[position["product_binding"]["block_id"]]
    chosen = units[position["block_ids"][0]]
    if _text(chosen["text"]) != quote:
        return "different_rating_at_target_row", None
    checked = page_cache.get(number) if page_cache is not None else None
    if checked is None:
        geometry = _geometry(lines, physical)
        if not geometry:
            return "original_row_rulings_unproved", None
        region = rois[0]["bbox"]
        dpi = _bounded_dpi(physical, max(prepared["parse_config"]["dpi"], 240), region)
        _, digest, size = _encode_png_with_sha(_pixels(physical, dpi, region), dpi)
        if digest != rois[0].get("render_sha256"):
            return "original_ocr_raster_differs", None
        checked = (geometry, {"sha256": digest, "dpi": dpi, "size": list(size)})
        if page_cache is not None:
            page_cache[number] = checked
    geometry, render = checked
    grid = _row_grid(target, chosen, geometry)
    if not grid:
        return "original_row_rulings_unproved", None

    statement, _ = _strip_name(_text(row["statement"]), names)
    summary = _position_read(statement, True)
    old_behavior = driver_cell(row, routed, combined=True)
    issue = []
    if summary != reading:
        issue.append("summary_role_or_rating_unproved")
    if row.get("attribution_kind") != "author" or row.get("attribution_name"):
        issue.append("individual_attribution_unproved")
    if row.get("price_level") not in {None, "unknown"} or row.get("condition_text"):
        issue.append("level_or_condition_not_printed")
    if row.get("metric_direction") not in reading.directions:
        issue.append("position_metric_direction_conflicts")
    if (row.get("price_implication") != reading.implication
            or row.get("price_direction") != _DIRECTION_FOR_RATING[reading.implication]):
        issue.append("price_rating_conflicts")
    return "row_and_rating_proved", {"version": VERSION, "page_number": number,
            "position": {"side": reading.subject, "change": reading.change, "metric_direction": reading.directions[0]},
            "price_rating": {"implication": reading.implication, "direction_label": _DIRECTION_FOR_RATING[reading.implication]},
            "old_binding": original, "target_binding": position, "geometry": grid,
            "frozen_roi": render,
            "old_driver_cell_status": old_behavior[2] if old_behavior else "not_applicable",
            "old_price_read_hold": price_evidence_hold(row), "unproved_fields": issue, "admission": False}



def original_extraction(row, proof, matches):
    if (len(matches) != 1 or matches[0][0] != row["page_number"] or matches[0][2] != "views"
            or not _same_rows(matches[0][1], row, "views")):
        return None
    stage = matches[0][3]
    pages = stage["source_pages"]
    page = pages.get(row["page_number"], {})
    prompt_text = "\n".join(_text(line["text"]) for line in page.get("ocr_lines", ()))
    label = _text(proof["target_binding"]["product_binding"]["label"])
    if (_text(row["quote"]) not in prompt_text or label not in prompt_text
            or stage["raw_page_numbers"].count(row["page_number"]) != 1):
        return None
    return {k: stage[k] for k in ("stage", "request_sha256", "request_file_sha256", "receipt_file_sha256")}

def audit(snapshot):
    rows = read_json(snapshot)
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["bundle_path"]].append(row)
    results = []
    for parent_file, candidates in grouped.items():
        path = local_path(parent_file)
        parent = read_json(path)
        digest = parent["pdf_sha256"]
        pdf = local_path(parent["pdf_path"])
        routed = _archived_route(path, parent)
        if not routed or sha256(pdf) != digest or any(r["run_id"] != compute_run_id(parent) for r in candidates):
            raise ValueError(f"Pinned position page differs: {parent_file}")
        rp, route, route_hash = routed
        effective, edition = adapt_route(route, pdf, parent)
        effective, edition = restore_continuous_issue(route, effective, edition, pdf, parent)
        effective, edition = restore_same_issue_pages(route, effective, edition, pdf, parent)
        pages, _ = build_pages_from_route(effective)
        excluded = {entry["page_number"] for artifact in (route, parent) for entry in artifact.get("skipped_pages", ())}
        active = set(edition["active_pages"]).intersection(pages) - excluded
        matches = _stage_outputs(rp, digest, {r["item_id"] for r in candidates})
        paths = sorted((ROOT/"artifacts"/digest/"parse").glob("*/prepared.json"))
        prepared = [(p, read_json(p)) for p in paths]
        archived = {r["item_id"]:r for r in parent["views"]}
        source_caches = defaultdict(dict)
        with pymupdf.open(pdf) as doc:
            if len(doc) != parent["page_count"]:
                raise ValueError(f"Position source page count differs: {parent_file}")
            for row in candidates:
                number, item_id = row["page_number"], row["item_id"]
                before = archived[item_id]
                if not _same_rows(before, row, "views") or before["evidence"] != row["evidence"]:
                    raise ValueError(f"Snapshot fields differ for {item_id}")
                status, evidence = "no_frozen_page", None
                passed = []
                if number in active and number <= len(doc):
                    for parser_path, source in prepared:
                        if (source.get("sha256") != digest or source.get("page_count") != len(doc)
                                or source.get("parser_version") != "pymupdf-ocr-layout-4"
                                or len(source.get("pages", ())) != len(doc)
                                or not prepared_path_matches(parser_path, source)):
                            continue
                        status, evidence = prove(before, pages[number], doc[number-1], source,
                                                 page_cache=source_caches[parser_path])
                        if evidence:
                            passed.append((parser_path,status,evidence))
                record = {"item_id": item_id, "run_id": row["run_id"], "pdf_sha256":digest,
                          "page_number": number, "report_date": row["report_date"], "target_product": row["target_product"], "status": status,
                          "bundle_path":parent_file, "route_sha256":route_hash}
                if len(passed) != 1:
                    if len(passed) > 1:
                        record["status"] = "competing_prepared_pages"
                    results.append(record)
                    continue
                artifact, _, evidence = passed[0]
                receipt = original_extraction(before, evidence, matches.get(item_id, ()))
                if not receipt:
                    record["status"] = "original_extraction_unproved"
                    results.append(record)
                    continue
                record.update(prepared_path=relative(artifact), prepared_sha256=sha256(artifact),
                              proof=evidence, original_extraction=receipt)
                results.append(record)
    return {"version": VERSION, "snapshot_sha256": sha256(snapshot),
            "counts": dict(Counter(r["status"] for r in results)), "rows":results, "model_calls":0, "new_ocr":0}


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("snapshot", type=Path)
    cli.add_argument("out", type=Path)
    args = cli.parse_args()
    out = local_path(args.out, must_exist=False)
    result = audit(local_path(args.snapshot))
    write_json(out, result)
    print(result["counts"],sha256(out))
