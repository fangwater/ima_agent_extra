"""Read-only corpus audit of billet-stock normalization and native inventory evidence."""

import argparse
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from hashlib import sha256 as hash_bytes

import pymupdf

from agent import aluminum_inventory_series_scope as rule

from .historical_native_fact_revision import _original_extraction
from .historical_quote_claim_identity import _stage_outputs
from .historical_same_issue_pages import restore_same_issue_pages
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, local_path, read_json, relative, sha256, write_json

BASE = ROOT / "data/agent_improvements/aluminum-inventory-series-scope-20261209"
INPUT = BASE / "current-candidates.json"
OUTPUT = BASE / "source-and-receipt-audit.json"


def inherited_parent(row, page):
    """Bind local city detail only when its own paragraph spells the inventory parent."""
    quote = rule.compact(row["quote"])
    if not quote or not re.search(r"(?:由|从)[+-]?\d", quote):
        return None
    geo = re.match(r"(?:其中)?(?P<name>[\u4e00-\u9fff]{2,5})(?:库存)?(?:由|从)", quote)
    if not geo or geo["name"].removesuffix("库存") not in rule.compact(
        row["subject"] + " " + row["metric"]
    ):
        return None
    blocks = sorted(
        (
            (pymupdf.Rect(b[:4]), rule.compact(b[4]))
            for b in page.get_text("blocks")
            if b[6] == 0 and rule.compact(b[4])
        ),
        key=lambda data: (data[0].y0, data[0].x0),
    )
    runs = []
    for rect, piece in blocks:
        if runs:
            previous, previous_text = runs[-1][-1]
            overlap = min(rect.x1, previous.x1) - max(rect.x0, previous.x0)
            if (
                not previous_text.endswith(("。", "？", "！"))
                and 0 <= rect.y0 - previous.y1 <= page.rect.height * 0.014
                and abs(rect.x0 - previous.x0) < page.rect.width * 0.055
                and overlap >= 0.8 * min(rect.width, previous.width)
            ):
                runs[-1].append((rect, piece))
                continue
        runs.append([(rect, piece)])
    hits = []
    for run in runs:
        if len(run) > 8:
            continue
        text = "".join(piece for _, piece in run)
        if text.count(quote) == 1:
            rect = pymupdf.Rect()
            for b, _ in run:
                rect |= b
            hits.append((list(rect), text))
    if len(hits) != 1:
        return None
    rect, text = hits[0]
    prefix = text[: text.index(quote)]
    scope = prefix.rpartition("其中")
    if not scope[1] or re.search(r"库存合计|不同品种|再生铝|合金|图\d", scope[2]):
        return None
    parent = scope[0].rstrip("。").split("。")[-1]
    result = rule.classify_inventory_form(row, source_quote=parent)
    if result.form in {rule.UNPROVED, rule.MIXED, rule.BILLET}:
        return None
    return {
        "layer": "native_same_inventory_paragraph",
        "form": result.form,
        "source_phrase": result.source_phrase,
        "parent_clause": parent,
        "detail": quote,
        "bbox": [
            v / (page.rect.height if i % 2 else page.rect.width)
            for i, v in enumerate(rect)
        ],
        "proof_sha256": hash_bytes(text.encode()).hexdigest(),
    }


def read_report(job):
    path, scope = job
    records = []
    parent = read_json(local_path(path))
    digest = parent["pdf_sha256"]
    run = compute_run_id(parent)
    assert {row["run_id"] for row in scope} == {run} and {
        row["pdf_sha256"] for row in scope
    } == {digest}
    original = local_path(parent["pdf_path"])
    assert sha256(original) == digest
    rows = {r["item_id"]: r for r in parent["facts"]}
    archive = _archived_route(local_path(path), parent)
    receipt_map = {}
    active = set()
    route_name = None
    route_pages = {}
    if archive:
        route_path, route, route_sha = archive
        route_name = {"path": relative(route_path), "sha256": route_sha}
        effective, edition = adapt_route(route, original, parent)
        effective, edition = restore_same_issue_pages(
            route, effective, edition, original, parent
        )
        active = set(edition["active_pages"])
        route_pages, _ = build_pages_from_route(effective)
        receipt_map = _stage_outputs(route_path, digest, {r["item_id"] for r in scope})
    prepared = (
        rule.prepared_sources(digest, parent["page_count"])
        if any(r["evidence"].get("source_kind", "").startswith("ocr_") for r in scope)
        else []
    )
    with pymupdf.open(original) as doc:
        assert len(doc) == parent["page_count"]
        for frozen in scope:
            key = frozen["item_id"]
            row = rows[key]
            n = row["page_number"]
            evidence_matches_archive = (row.get("evidence") or {}) == frozen["evidence"]
            assert all(
                row.get(k) == frozen[k]
                for k in (
                    "review_status",
                    "subject",
                    "metric",
                    "statement",
                    "quote",
                    "canonical_product",
                    "canonical_metric",
                    "scope_kind",
                    "norm_rule_version",
                    "series_candidate_key",
                )
            )
            row = {**row, "evidence": frozen["evidence"]}
            decision = rule.classify_inventory_form(row)
            record = {
                "pdf_sha256": digest,
                "parent_run": run,
                "item_id": key,
                "page": n,
                "pdf_path": relative(original),
                "review_status": row["review_status"],
                "source_kind": row["evidence"].get("source_kind"),
                "subject": row["subject"],
                "metric": row["metric"],
                "quote": row["quote"],
                "reported_form": decision.form,
                "source_phrase": decision.source_phrase,
                "ordinary_candidate": rule.guarded_series_candidate(
                    row, rule.BILLET_SERIES
                ),
                "original_route": route_name,
                "active_edition_page": n in active,
                "evidence_matches_archive": evidence_matches_archive,
            }
            receipt = _original_extraction(receipt_map.get(key, ()), row)
            evidence = rule.native_quote_proof(row, doc[n - 1]) or rule.ocr_quote_proof(
                row, doc[n - 1], route_pages.get(n), prepared
            )
            record["original_extraction"] = receipt
            record["physical_source"] = evidence
            record["physical_form"] = rule.UNPROVED
            if evidence:
                owner_free = rule.classify_inventory_form(
                    {**row, "subject": "", "metric": ""}
                )
                record["physical_form"] = (
                    owner_free.form
                    if owner_free.form != rule.UNPROVED
                    else decision.form
                )
                if (
                    decision.form == rule.UNPROVED
                    and evidence["layer"] == "native_bound_quote"
                ) and (inherited := inherited_parent(row, doc[n - 1])):
                    record["physical_form"] = inherited["form"]
                    record["parent_detail"] = inherited
            records.append(record)
    return records


def audit(source, output, workers):
    originals = read_json(source)["rows"]
    groups = defaultdict(list)
    for row in originals:
        groups[row["bundle_path"]].append(row)
    assert originals and len({(r["run_id"], r["item_id"]) for r in originals}) == len(
        originals
    )
    out = []
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for subset in pool.map(read_report, sorted(groups.items()), chunksize=3):
            out += subset
    assert len(out) == len(originals)
    status = Counter()
    by_form = Counter()
    for item in out:
        form = item["physical_form"]
        by_form[form] += 1
        status[
            (
                form,
                item["review_status"],
                bool(item["physical_source"]),
                bool(item["original_extraction"]),
                item["active_edition_page"],
            )
        ] += 1
    ledger = {
        "source": relative(source),
        "source_sha256": sha256(source),
        "reports": len(groups),
        "rows": len(out),
        "physical_forms": dict(by_form),
        "dimensions": [
            {
                "physical_form": f,
                "review_status": s,
                "physical_anchor": p,
                "raw_receipt": r,
                "active_page": a,
                "rows": n,
            }
            for (f, s, p, r, a), n in sorted(status.items())
        ],
        "items": out,
        "production_writes": 0,
        "model_calls": 0,
        "new_ocr": 0,
    }
    write_json(output, ledger)
    print(dict(by_form), flush=True)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", default=INPUT, type=local_path)
    cli.add_argument(
        "--output", default=OUTPUT, type=lambda path: local_path(path, must_exist=False)
    )
    cli.add_argument("--workers", default=7, type=int)
    args = cli.parse_args()
    audit(args.input, args.output, args.workers)
