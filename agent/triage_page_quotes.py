"""Locate pending quotations before choosing between layout, OCR and content review."""

import argparse
from collections import Counter

import pymupdf

from .luna_digest_v2_router import compact_text
from .luna_digest_v2_store import DigestV2Store
from .paths import local_path, read_json, sha256, write_json
from .prepare import PYMUPDF_LOCK
from .recover_pending_views import _route_for


def near_ocr_lines(quote, lines):
    """Find one changed Han character inside a cached line, solely to locate a crop."""
    q = compact_text(quote)
    if len(q) < 12:
        return []
    middle = len(q) // 2
    hits = []
    for line in lines:
        s = compact_text(line.get("text") or "")
        starts = set()
        for offset, anchor in [(0, q[:middle]), (middle, q[middle:])]:
            pos = s.find(anchor)
            while pos >= 0:
                start = pos - offset
                if 0 <= start <= len(s) - len(q):
                    starts.add(start)
                pos = s.find(anchor, pos + 1)
        for start in sorted(starts):
            part = s[start : start + len(q)]
            diff = [(a, b) for a, b in zip(part, q) if a != b]
            if len(diff) == 1 and all("\u3400" <= c <= "\u9fff" for c in diff[0]):
                hits.append(
                    {
                        "line_id": line.get("ocr_id"),
                        "bbox": line.get("bbox"),
                        "source_text": part,
                        "cached_character": diff[0][0],
                        "quote_character": diff[0][1],
                    }
                )
    return hits


def inspect_parent(path, items):
    parent = read_json(path)
    pdf = local_path(parent["pdf_path"])
    route_path = _route_for(path, parent)
    projection = (
        parent.get("page_field_projection")
        or parent.get("view_recovery_projection")
        or parent.get("non_price_projection")
        or parent.get("report_edition_projection")
    )
    if projection and sha256(route_path) != projection["route_sha256"]:
        raise ValueError("Archived route checksum differs from projection")
    route = read_json(route_path)
    if sha256(pdf) != parent["pdf_sha256"] or route["pdf_sha256"] != parent["pdf_sha256"]:
        raise ValueError("PDF or route differs from parent")
    tasks = {p["page_number"]: p for p in route["page_tasks"]}
    records = []
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        cache = {}

        def text(number):
            if number not in cache:
                cache[number] = compact_text(doc[number - 1].get_text())
            return cache[number]

        for item in items:
            n = item["page_number"]
            q = compact_text(item["quote"] or "")
            if not q:
                records.append({**item, "route": "empty_quote"})
                continue
            neighbours = [i for i in (n - 1, n + 1) if 1 <= i <= len(doc) and q in text(i)]
            native = text(n).count(q)
            lines = tasks.get(n, {}).get("ocr_lines", [])
            ocr_exact = [line["ocr_id"] for line in lines if q in compact_text(line.get("text") or "")]
            near = near_ocr_lines(q, lines) if not native and not ocr_exact else []
            matches = []
            if native or neighbours:
                matches = [i for i in range(1, len(doc) + 1) if q in text(i)]
            if native or ocr_exact:
                route_name = "check_bound_span_and_meaning"
            elif neighbours:
                route_name = "check_page_and_attribution"
            elif len(near) == 1:
                route_name = "inspect_ocr_line"
            else:
                route_name = "inspect_layout_or_extracted_wording"
            records.append(
                {
                    **item,
                    "route": route_name,
                    "native_occurrences": native,
                    "matching_pages": matches,
                    "neighbour_matches": neighbours,
                    "ocr_lines": len(lines),
                    "exact_ocr_lines": ocr_exact,
                    "near_ocr_lines": near,
                    "native_characters": len(text(n)),
                }
            )
    return records


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runs", help="JSON array of archived run IDs")
    parser.add_argument("output")
    args = parser.parse_args()
    ids = read_json(local_path(args.runs))
    grouped = {}
    with DigestV2Store().session() as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        for kind in ("facts", "views"):
            rows = conn.execute(
                f"""
                SELECT i.run_id,i.item_id,i.page_number,i.quote,i.pdf_sha256,r.bundle_path
                FROM ima_reports.digest_v2_{kind} i JOIN ima_reports.digest_v2_runs r USING(run_id)
                WHERE i.run_id=ANY(%s) AND i.review_status='needs_code_repair'
                  AND i.diagnostics ? 'quote_not_found_on_page' ORDER BY i.run_id,i.item_id
            """,
                (ids,),
            )
            for row in rows:
                path = local_path(row.pop("bundle_path"))
                grouped.setdefault(path, []).append({"kind": kind, **row})
    records = [item for path, items in grouped.items() for item in inspect_parent(path, items)]
    summary = dict(Counter(i["route"] for i in records))
    write_json(local_path(args.output, must_exist=False), {"summary": summary, "items": records})
    print(summary)


if __name__ == "__main__":
    main()
