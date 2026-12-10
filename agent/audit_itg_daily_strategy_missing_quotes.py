"""Measure literal missing-quote locations on already-proved ITG strategy rows."""

import argparse
from collections import Counter
from pathlib import Path

from .historical_quote_claim_identity import _stage_outputs
from .historical_view_fields import _text
from .luna_digest_v2_router import _page_ocr_lines
from .paths import local_path, read_json, relative, sha256, write_json

_VERSION = "itg-daily-strategy-missing-quote-audit-v1"


def _first_literal(source, row, lines):
    if len(source) != 1:
        return None
    number, raw, kind, anchor = source[0]
    input_lines = Counter(_text(line["text"]) for line in anchor["source_pages"].get(1, {}).get("ocr_lines", ()))
    cell_lines = Counter(_text(line["text"]) for line in lines)
    if (number != 1 or kind != "views" or anchor["raw_page_numbers"].count(1) != 1
            or any(raw.get(key) != row.get(key) for key in ("quote", "target_product", "statement"))
            or not cell_lines <= input_lines):
        return None
    return {key: value for key, value in anchor.items() if key != "source_pages"} | {"raw_row": raw}


def _unique_cell(row, grid, archived_ocr):
    quote = _text(row["quote"])
    if len(quote) < 12:
        return "quote_too_short", None
    matches = [source for source in grid["rows"] if source["status"] == "complete"
               and source["logic"]["text"] == quote]
    if not matches:
        return "no_literal_complete_prose_cell", None
    if len(matches) != 1:
        return "repeated_complete_prose_cell", None
    match = matches[0]
    if match["target_product"] != row["target_product"]:
        return "different_printed_product", None
    lines = match["logic"]["lines"]
    first_line = _text(lines[0]["text"])
    if len(first_line) < 12:
        return "first_prose_line_too_short", None
    # Require the leading printed line to have a unique 12-character anchor
    # on the whole archived page, including incomplete and ambiguous rows.
    prefix = first_line[:12]
    if sum(_text(line["text"]).count(prefix) for line in archived_ocr) != 1:
        return "prose_anchor_repeats_in_archived_page", None
    return "exact_complete_prose_cell", match


def audit(catalog, layouts):
    layout_index = read_json(layouts)
    catalog_hash = sha256(catalog)
    if layout_index["catalog_sha256"] != catalog_hash:
        raise ValueError("ITG grid audit source catalog differs")
    parents = {entry["identity"]["run_id"]: entry for entry in layout_index["entries"] if entry["identity"]["run_id"]}
    counts, entries = Counter(), []
    for record in read_json(catalog)["records"]:
        if not record["run_id"]:
            continue
        entry = parents[record["run_id"]]
        parent_path = local_path(record["bundle_path"])
        if entry.get("bundle_sha256") and sha256(parent_path) != entry["bundle_sha256"]:
            raise ValueError("ITG source parent differs from the verified layout")
        parent = read_json(parent_path)
        claims = [
            row for row in parent["views"]
            if row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == ["quote_not_found_on_page"]
            and row.get("evidence") is None and row.get("page_number") == 1
        ]
        if not claims:
            continue
        counts["source_location_pending"] += len(claims)
        if not entry.get("layout_path"):
            counts["proven_grid_unavailable"] += len(claims)
            continue
        layout_path = local_path(entry["layout_path"])
        prepared_path = local_path(entry["prepared"])
        route_path = local_path(entry["route"])
        if any(sha256(path) != entry[key] for path, key in (
            (layout_path, "layout_sha256"), (prepared_path, "prepared_sha256"), (route_path, "route_sha256"),
        )):
            raise ValueError("ITG grid or archived source checksum differs")
        grid = read_json(layout_path)["layout"]
        lines = _page_ocr_lines(read_json(prepared_path)["pages"][0])
        found = {}
        for row in claims:
            status, match = _unique_cell(row, grid, lines)
            if match:
                found[row["item_id"]] = (row, match)
            else:
                counts[status] += 1
        if not found:
            continue
        raw_rows = _stage_outputs(route_path, record["pdf_sha256"], set(found))
        for iid, (row, source) in found.items():
            first = _first_literal(raw_rows.get(iid, ()), row, source["logic"]["lines"])
            if not first:
                counts["first_extraction_unproved"] += 1
                continue
            counts["unique_literal_location"] += 1
            entries.append({"item_id": iid, "parent_run": record["run_id"], "date": record["catalog_date"],
                            "target_product": row["target_product"], "topic_slot": row["topic_slot"],
                            "layout_sha256": entry["layout_sha256"], "prose_cell": source["logic"],
                            "independent_rating_cell": source["rating"], "first_extraction": first})
    output = layouts.parent / "missing-quote-location-audit.json"
    write_json(output, {"rule_version": _VERSION, "source_catalog_sha256": catalog_hash,
                        "layout_audit_sha256": sha256(layouts), "counts": dict(counts), "locations": entries,
                        "model_calls": 0, "ocr_calls": 0, "publication_writes": 0})
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("catalog", type=Path)
    parser.add_argument("layouts", type=Path)
    args = parser.parse_args()
    output = audit(local_path(args.catalog), local_path(args.layouts))
    print(relative(output), sha256(output))


if __name__ == "__main__":
    main()
