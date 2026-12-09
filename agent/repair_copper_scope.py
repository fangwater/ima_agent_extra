"""Preview and publish source-bound copper component labels for current report runs."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import os
import re

import psycopg
from psycopg.rows import dict_row
import pymupdf

from .cached_view_evidence import bind_unique_cached_view_quote, load_cached_view_pages
from .luna_digest_v2_labels import resolve_view_product
from .luna_digest_v2_scale_sync import _recompute_product_day_bucket
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, sha256, write_json
from .prepare import _bbox
from .publish_digest_days import publish_product
from .recover_pending_views import _route_for
from .view_usage import BASKETS, COPPER_COMPONENTS, COPPER_COMPONENT_VERSION, SCORING_VIEWS, bound_copper_component

_SELECT = f"""
    SELECT v.*, lr.products, lr.pdf_path, b.bundle_path,
           coalesce(i.publish_date,lr.report_date::text,'未知日期') AS day
    FROM {SCORING_VIEWS} v
    JOIN ima_reports.digest_v2_latest_runs lr ON lr.run_id=v.run_id
    JOIN ima_reports.digest_v2_runs b ON b.run_id=v.run_id
    LEFT JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=lr.pdf_sha256
"""
# Scope does not depend on an item's admission or change its raw labels.
_FIELDS = ("target_product", "contract", "long_leg", "short_leg", "strategy_action", "topic_slot",
           "subject", "statement", "quote", "page_number", "evidence", "review_status")


def decision(row):
    # An existing explicit scope is a prior decision. Wording-only rows can be supplemented.
    if row["usage_product"] is not None or row["usage_context_only"]:
        return None
    target = row.get("target_product")
    if target in COPPER_COMPONENTS:
        if row.get("strategy_action") == "spread" or row.get("long_leg") or row.get("short_leg"):
            return None
        if target in (row.get("quote") or ""):
            return target
        return None
    return bound_copper_component(row)


def dependencies(row):
    values = {key: row.get(key) for key in (*_FIELDS, "pdf_sha256", "run_id", "item_id", "products",
                                            "day", "pdf_path", "bundle_path")}
    encoded = json.dumps(values, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def bind_component_quote(row, page):
    material = decision(row)
    if not material:
        return None
    text = re.sub(r"\s+", "", row["quote"]).strip("。")
    # A short named metric can establish the material of an existing viewpoint.
    # Keep the general claim validator's length threshold and all geometry checks.
    short_metric = (row["evidence"].get("source_kind") == "native_block"
                    and material in text
                    and re.search(r"产量|消费|库存|开工率|供应", text)
                    and re.search(r"回升|回落|增[长加]|减少|下[降滑]|偏紧|高位|低位|亮眼", text))
    return bind_unique_cached_view_quote(row["quote"], page, minimum_length=7 if short_metric else 12)


def original_component_binding(row, page):
    """Locate the full quote in PDF content order and reproduce the parser's block IDs and boxes."""
    evidence = row["evidence"]
    quote = re.sub(r"\s+", "", row["quote"])
    material = decision(row)
    if (not material or material not in quote or len(quote) < 6
            or evidence.get("source_kind") not in {"native_block", "native_multi_blocks", "native_adjacent_blocks"}
            or page.number + 1 != row["page_number"] or evidence.get("page_number") != row["page_number"]):
        return None
    # PyMuPDF's block number identifies the same physical block in both orders.
    # Extraction assigns its stable ID in geometrically sorted order, while PDF
    # content order can preserve a column split into nonconsecutive sorted blocks.
    ids = {b[5]: f"p{row['page_number']}-b{i}" for i, b in enumerate(page.get_text("blocks", sort=True)) if b[6] == 0}
    blocks = [b for b in page.get_text("blocks", sort=False) if b[6] == 0]
    parts = [re.sub(r"\s+", "", b[4]) for b in blocks]
    full = "".join(parts)
    start = full.find(quote)
    if start < 0 or full.find(quote, start + 1) >= 0:
        return None
    selected = []
    offset = 0
    for block, part in zip(blocks, parts):
        if part and offset < start + len(quote) and offset + len(part) > start:
            selected.append(block)
        offset += len(part)
    block_ids = [ids.get(block[5]) for block in selected]
    boxes = [_bbox(block[:4], page) for block in selected]
    if block_ids != evidence.get("block_ids") or boxes != evidence.get("bboxes"):
        return None
    return {"page_number": page.number + 1, "block_ids": block_ids, "bboxes": boxes,
            "cached_source": {"kind": "pdf_native_blocks", "path": row["pdf_path"],
                              "sha256": row["pdf_sha256"], "version": "copper-component-source-v3"}}


def ocr_component_metric_binding(row, page):
    """A short material metric in a single confident, uniquely located OCR line."""
    material = decision(row)
    if not material or row["evidence"].get("source_kind") != "ocr_line":
        return None
    quote = re.sub(r"\s+", "", row["quote"]).rstrip("。")
    pattern = (re.escape(material) + r"(?:开工率|产量|库存)(?:季节性|同比|环比|持续|明显)?"
               r"(?:回落|回升|上升|下降|减少|增加)")
    if not re.fullmatch(pattern, quote):
        return None
    binding = bind_unique_cached_view_quote(row["quote"], page, minimum_length=6)
    if not binding or binding["source_kind"] != "ocr_line":
        return None
    wanted, = binding["block_ids"]
    for line in page.get("ocr", {}).get("lines", []):
        if (line.get("ocr_id") or line.get("id")) != wanted:
            continue
        confidence = line.get("confidence")
        if type(confidence) in (int, float) and 0.98 <= confidence <= 1:
            return binding
    return None


def source_records(rows, misses, *, binding_version):
    row = rows[0]
    path = local_path(row["bundle_path"])
    bundle = read_json(path)
    digest = row["pdf_sha256"]
    if (compute_run_id(bundle) != row["run_id"] or bundle.get("pdf_sha256") != digest
            or sha256(local_path(row["pdf_path"])) != digest):
        raise ValueError("Source PDF or archived run differs")
    archived = {item["item_id"]: item for item in bundle["views"]}
    route = _route_for(path, bundle)
    pages = load_cached_view_pages(route, digest, page_numbers={r["page_number"] for r in rows})
    bundle_digest = sha256(path)
    out = []
    for r in rows:
        item = archived[r["item_id"]]
        if any(item.get(key) != r.get(key) for key in _FIELDS):
            misses["archived_field_differs"] += 1
            continue
        page = pages.get(r["page_number"])
        binding = None
        if page:
            binding = (bind_component_quote(r, page) if binding_version >= 2
                       else bind_unique_cached_view_quote(r["quote"], page))
        if binding_version >= 4 and not binding and r["evidence"].get("source_kind") == "ocr_line":
            number = r["page_number"]
            verified_pages = load_cached_view_pages(route, digest, page_numbers={number}, include_ocr_confidence=True)
            if number in verified_pages:
                binding = ocr_component_metric_binding(r, verified_pages[number])
        if binding_version >= 3 and (not binding or any(binding.get(k) != r["evidence"].get(k)
                                                        for k in ("page_number", "block_ids", "bboxes"))):
            with pymupdf.open(local_path(row["pdf_path"])) as original:
                binding = original_component_binding(r, original[r["page_number"] - 1])
        if not binding or any(binding.get(k) != r["evidence"].get(k) for k in ("page_number", "block_ids", "bboxes")):
            misses["page_binding_not_reproduced"] += 1
            continue
        out.append(dict(run_id=r["run_id"], item_id=r["item_id"], pdf_sha256=digest, day=r["day"],
                        page=r["page_number"], product=decision(r), old_series=resolve_view_product(r),
                        row_sha256=dependencies(r), bundle_sha256=bundle_digest, source=binding["cached_source"]))
    return out


def preview(conn):
    rows = conn.execute(_SELECT + """
        WHERE (v.target_product=ANY(%s) OR v.target_product ~* '^CU[0-9]*$')
          AND (v.target_product=ANY(%s) OR v.subject ~ %s)
          AND v.usage_product IS NULL AND NOT coalesce(v.usage_context_only,false)
        ORDER BY v.run_id,v.item_id""",
        (list(COPPER_COMPONENTS) + ["沪铜", "铜", "铜价", "铜期货"], list(COPPER_COMPONENTS),
         "|".join(COPPER_COMPONENTS))).fetchall()
    groups = defaultdict(list)
    for row in rows:
        if decision(row):
            groups[row["run_id"]].append(row)
    misses = Counter()
    records = []
    for group in groups.values():
        records.extend(source_records(group, misses, binding_version=4))
    return {"version": COPPER_COMPONENT_VERSION, "binding_version": 4, "screened": len(rows), "unresolved": dict(misses),
            "items": records}


def check_manifest(conn, manifest):
    binding_version = manifest.get("binding_version", 1)
    if manifest["version"] != COPPER_COMPONENT_VERSION or binding_version not in {1, 2, 3, 4}:
        raise ValueError("Different product scope version")
    groups = defaultdict(list)
    for r in manifest["items"]:
        groups[r["run_id"]].append(r)
    for run, group in groups.items():
        wanted = {r["item_id"]: r for r in group}
        if len(wanted) != len(group):
            raise ValueError("Duplicate item in scope manifest")
        rows = [r for r in conn.execute(_SELECT + " WHERE v.run_id=%s AND v.item_id=ANY(%s)",
                                        (run, list(wanted)))
                if dependencies(r) == wanted[r["item_id"]]["row_sha256"] and decision(r)]
        if rows:
            actual = source_records(rows, Counter(), binding_version=binding_version)
            if len(actual) != len(rows) or any(r != wanted[r["item_id"]] for r in actual):
                raise ValueError("Pinned file, page binding or selected classification differs")


def apply(conn, manifest):
    check_manifest(conn, manifest)
    days = defaultdict(list)
    for record in manifest["items"]:
        days[record["day"]].append(record)
    counts = Counter()
    for day, batch in sorted(days.items()):
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))")
            products = set()
            for rec in batch:
                row = conn.execute(_SELECT + " WHERE v.run_id=%s AND v.item_id=%s",
                                   (rec["run_id"], rec["item_id"])).fetchone()
                if row is None or dependencies(row) != rec["row_sha256"]:
                    counts["stale_source"] += 1
                    continue
                if row["usage_product"] == rec["product"] and row["usage_context_only"]:
                    counts["already_published"] += 1
                    continue
                if (decision(row) != rec["product"] or resolve_view_product(row) != rec["old_series"]
                        or row["day"] != day):
                    counts["prior_decision_changed"] += 1
                    continue
                result = conn.execute("""
                    INSERT INTO ima_reports.digest_v2_usage_v1 AS u(run_id,item_id,product,context_only)
                    VALUES (%s,%s,%s,true) ON CONFLICT(run_id,item_id) DO UPDATE
                    SET product=excluded.product,context_only=true WHERE u.product IS NULL AND NOT u.context_only
                """, (row["run_id"], row["item_id"], rec["product"]))
                if result.rowcount != 1:
                    raise ValueError("Concurrent usage decision")
                counts["published"] += 1
                if rec["old_series"] not in BASKETS:
                    products.add(rec["old_series"])
            if products:
                # A deferred publisher may already have read the previous labels.
                conn.execute("UPDATE ima_reports.digest_v2_pending_days SET generation=pg_current_xact_id() "
                             "WHERE report_date=%s", (day,))
            for product in sorted(products):
                _recompute_product_day_bucket(conn, product, day)
                conn.execute("""
                    DELETE FROM ima_reports.digest_v2_run_product_days d WHERE d.product=%s AND d.report_date=%s
                    AND NOT EXISTS (SELECT FROM ima_reports.digest_v2_product_day_events e WHERE e.product=d.product
                    AND e.report_date=d.report_date AND e.status_scope='all' AND d.pdf_sha256=ANY(e.report_shas))
                """, (product, day))
                conn.execute("""
                    UPDATE ima_reports.digest_v2_run_product_days d SET has_admitted=EXISTS (
                    SELECT FROM ima_reports.digest_v2_product_day_events e WHERE e.product=d.product
                    AND e.report_date=d.report_date AND e.status_scope='verified' AND d.pdf_sha256=ANY(e.report_shas))
                    WHERE d.product=%s AND d.report_date=%s
                """, (product, day))
                conn.execute("INSERT INTO ima_reports.digest_v2_pending_products VALUES (%s) ON CONFLICT DO NOTHING",
                             (product,))
    for product in sorted({r["old_series"] for r in manifest["items"]} - BASKETS):
        publish_product(conn, product)
    return dict(counts)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--apply", action="store_true")
    ap.add_argument("--manifest", required=True)
    args = ap.parse_args()
    path = local_path(args.manifest, must_exist=args.apply)
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    with psycopg.connect("", autocommit=True, row_factory=dict_row) as conn:
        if args.preview:
            result = preview(conn)
            write_json(path, result)
            print(result["screened"], len(result["items"]), result["unresolved"], flush=True)
        else:
            plan = read_json(path)
            print(apply(conn, plan), flush=True)


if __name__ == "__main__":
    main()
