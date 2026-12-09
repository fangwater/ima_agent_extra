"""Zero-AI deterministic batch queue scheduler & bounded runner for luna_digest_v2."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timezone
import fcntl
import json
from pathlib import Path
import re
import threading
from typing import Any, Callable

import pymupdf

from classify_reports import classify, financial_futures_products, stock_index_products

from . import report_categories
from .digest_sha_lock import try_sha_lock
from .fact_projection_policy import (
    FACT_VERSION_SUFFIX, ELEVEN_FACT_GUARD_SUFFIX, TEN_FACT_GUARD_SUFFIX, NINE_FACT_GUARD_SUFFIX, EIGHT_FACT_GUARD_SUFFIX, SEVEN_FACT_GUARD_SUFFIX, SIX_FACT_GUARD_SUFFIX,
    FIVE_FACT_GUARD_SUFFIX, FOUR_FACT_GUARD_SUFFIX, THREE_FACT_GUARD_SUFFIX, TWO_FACT_GUARD_SUFFIX, STRUCTURE_VERSIONS,
)
from .view_projection_policy import (
    BASIS_VERSION, FIELD_VERSION, LEGACY_VERSION as LEGACY_VIEW_VERSION, MARKET_SIDE_VERSION, METHOD_NOTE_VERSION, REQUEST_COPIES,
    SPREAD_VERSION, VERSIONS as VIEW_SECTION_VERSIONS,
)
from .luna_digest_v2_labels import PRODUCT_CATALOG
from .luna_digest_v2_runner import (
    CallBudgetExhausted,
    MODEL as RUNNER_MODEL,
    TEXT_ONLY_VERSION,
    TEXT_VIEWS_VERSION,
    VALID_BACKENDS,
    VALID_EFFORTS,
    VERSION as RUNNER_VERSION,
    model_dir_slug,
    resolve_runner_models,
    run_document_v2,
)
from .luna_digest_v2_store import DigestV2Store
from .paths import ROOT, digest_job_directory, local_path, read_json, write_json

VERSION = "luna-digest-v2-batch-v1"

DEFAULT_PRIORITY_PRODUCTS = list(PRODUCT_CATALOG)
TIERED_MAX_PAGES = 200
FULL_BATCH_LOCK_NAME = "digest-v2-full-batch.lock"
# IMA catalog rows live under this storage root; other sources (e.g. M15 Hibor) have their own queues.
IMA_STORAGE_ROOT = "commodity_reports"

_EXCHANGE_FOLDERS = {
    "01_上期所", "02_能源中心", "03_大商所", "04_郑商所", "05_广期所", "06_境外交易所",
}
_COMMODITY_THEME = re.compile(r"能源|化工|金属|粮油|粮食|航运|集运|运价|油粕|双粕|橡胶|原油|石化")
_EQUITY_SECTOR = re.compile(r"机器人|家电|医药|计算机|传媒|银行|非银|社服|社会服务|军工|电子|半导体")

_DAILY_TITLE = re.compile(r"日评|日报|早报|晨报|晨会|早班车|晚报|收评|每日")
_WEEKLY_TITLE = re.compile(r"周报|周评|周度")
_LONG_TITLE = re.compile(r"月报|月度|季报|年报|深度|专题")


def report_cadence_rank(title: str) -> int:
    """0=daily, 1=weekly, 2=other/general, 3=monthly/annual/deep."""
    if _DAILY_TITLE.search(title):
        return 0
    if _WEEKLY_TITLE.search(title):
        return 1
    if _LONG_TITLE.search(title):
        return 3
    return 2


def inspect_page_counts(
    candidates: list[dict[str, Any]], cache_path: Path, *, persist: bool = True,
) -> dict[str, int | None]:
    """Read and cache physical PDF page counts without invoking any model."""
    cache = read_json(cache_path) if cache_path.exists() else {}
    dirty = False
    for row in candidates:
        sha = row["pdf_sha256"]
        if sha in cache:
            continue
        pdf = ROOT / row["pdf_path"]
        pages: int | None
        try:
            with pymupdf.open(pdf) as doc:
                pages = None if doc.needs_pass else len(doc)
        except (OSError, ValueError, RuntimeError):
            pages = None
        cache[sha] = pages
        dirty = True
    if dirty and persist:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        write_json(cache_path, cache)
    return cache


def is_eligible_futures_report(row: dict[str, Any], *, check_industry_topic: bool = False) -> bool:
    """Use existing catalog products first, then title-only evidence for untagged briefs."""
    folder = (row.get("exchange_folder") or "").split("/", 1)[0]
    if folder in _EXCHANGE_FOLDERS or row.get("products"):
        return True
    body, publisher, _ = report_categories.title_parts(row["title"])
    classification = report_categories.classify_title(row["title"])
    category = classification["main_category"]
    if category == "equity_research" and (
        classification["tags"]["stock_codes"] or report_categories.COMPANY.search(body)
        or re.search(r"北交所|北证|股价|首次覆盖|盈利预测|业绩", body)
    ):
        return False
    future_source = bool(publisher and "期货" in publisher)
    if check_industry_topic and category == "industry_research" and not future_source:
        # 下载分类中的“能源”和“蛋白”也会命中新能源设备和蛋白质研究。
        # 无品种的行业标题若只靠这种子串入选，要求另外的商品或期货依据。
        stripped = re.sub(r"新能源|蛋白质", " ", body)
        if stripped != body and not re.search(r"期货|期权", body) and classify(stripped) is None:
            return False
    if (
        financial_futures_products(body, future_source=future_source)
        or category == "commodity_futures"
        or report_categories.COMMODITY_GENERAL.search(body)
    ):
        return True
    non_futures_asset = (
        category in {"fixed_income", "funds_asset_management"} or report_categories.FIXED_INCOME.search(body)
        or report_categories.FUNDS.search(body)
    )
    if non_futures_asset:
        return bool(_COMMODITY_THEME.search(body) and re.search(r"期货|商品|现货", body))
    return not _EQUITY_SECTOR.search(body) or bool(_COMMODITY_THEME.search(body))


def version_jobs_dir(base: Path, active_ver: str, model_spec: dict[str, str]) -> Path:
    slug = model_dir_slug(model_spec)
    name = f"{active_ver}--{slug}" if slug else active_ver
    return digest_job_directory(base, name)


def document_job_dir(base, version, model_spec, sha, *, resume_previous=True):
    current = version_jobs_dir(base, version, model_spec) / sha
    if not resume_previous or current.exists():
        return current
    from .scoped_patch_review_policy import VERSION as patch_policy

    prior_policy = version.removesuffix("+" + patch_policy)
    previous_versions = []
    before_copies = prior_policy.removesuffix("+" + REQUEST_COPIES)
    if before_copies != prior_policy:
        previous_versions.append(before_copies)
    without_views, _, policy = before_copies.rpartition("+")
    if policy in VIEW_SECTION_VERSIONS:
        for previous in reversed(VIEW_SECTION_VERSIONS[:VIEW_SECTION_VERSIONS.index(policy)]):
            prefix = without_views + "+" + previous
            previous_versions.extend((prefix + "+" + REQUEST_COPIES, prefix))
        previous_versions.append(without_views)
    else:
        without_views = before_copies
    if without_views.endswith(FACT_VERSION_SUFFIX):
        original = version.partition("+")[0]
        recent_suffixes = [FIVE_FACT_GUARD_SUFFIX + "+" + marker for marker in reversed(STRUCTURE_VERSIONS[6:-1])]
        for suffix in (*recent_suffixes, ELEVEN_FACT_GUARD_SUFFIX, TEN_FACT_GUARD_SUFFIX):
            for old_view in reversed(VIEW_SECTION_VERSIONS):
                prior = original + suffix + "+" + old_view
                previous_versions.extend((prior + "+" + REQUEST_COPIES, prior))
        for old_view in (MARKET_SIDE_VERSION, SPREAD_VERSION):
            prior = original + NINE_FACT_GUARD_SUFFIX + "+" + old_view
            previous_versions.extend((prior + "+" + REQUEST_COPIES, prior))
        previous_versions.extend((original + EIGHT_FACT_GUARD_SUFFIX + "+" + SPREAD_VERSION + "+" + REQUEST_COPIES,
                                  original + SEVEN_FACT_GUARD_SUFFIX + "+" + BASIS_VERSION + "+" + REQUEST_COPIES,
                                  original + SEVEN_FACT_GUARD_SUFFIX + "+" + METHOD_NOTE_VERSION + "+" + REQUEST_COPIES,
                                  original + SIX_FACT_GUARD_SUFFIX + "+" + FIELD_VERSION + "+" + REQUEST_COPIES,
                                  original + SIX_FACT_GUARD_SUFFIX + "+" + FIELD_VERSION,
                                  original + SIX_FACT_GUARD_SUFFIX,
                                  original + FIVE_FACT_GUARD_SUFFIX + "+" + FIELD_VERSION,
                                  original + FIVE_FACT_GUARD_SUFFIX,
                                  original + FOUR_FACT_GUARD_SUFFIX + "+" + FIELD_VERSION,
                                  original + FOUR_FACT_GUARD_SUFFIX,
                                  original + THREE_FACT_GUARD_SUFFIX + "+" + LEGACY_VIEW_VERSION,
                                  original + THREE_FACT_GUARD_SUFFIX, original + TWO_FACT_GUARD_SUFFIX, original))
    if prior_policy != version:
        previous_versions = [prior_policy, *(variant for prior in previous_versions
                             for variant in (prior + "+" + patch_policy, prior))]
    for previous_version in previous_versions:
        previous = version_jobs_dir(base, previous_version, model_spec) / sha
        if any(read_json(request).get("stage", "").startswith(("extract_", "recall_", "table_", "vtable_"))
               for request in previous.glob("stages/*/request.json")):
            return previous
    return current


def apply_model_spec_to_route(
    route: dict[str, Any],
    model_spec: dict[str, str],
    *,
    extract_effort: str | None = None,
    review_effort: str | None = None,
) -> dict[str, Any]:
    resolved = dict(route)
    if model_spec["backend"] == "agy":
        resolved["extract_effort"] = model_spec["extract_effort"]
    elif extract_effort is not None:
        resolved["extract_effort"] = extract_effort
    if model_spec["review_backend"] == "agy":
        resolved["review_effort"] = model_spec["review_effort"]
    elif review_effort is not None:
        resolved["review_effort"] = review_effort
    return resolved


def tiered_document_route(pages: int) -> tuple[str, dict[str, Any]]:
    long = pages >= 13
    effort = "high" if long else "medium"
    return (TEXT_VIEWS_VERSION if long else TEXT_ONLY_VERSION), {
        "text_only": True,
        "views_only": long,
        "extract_effort": effort,
        "review_effort": effort,
        "summary_table_limit": 0,
    }


def tiered_sort_key(row: dict[str, Any], *, fallback_date: str = "") -> tuple[int, int, int, int, str]:
    try:
        day = date.fromisoformat(row.get("report_date") or fallback_date).toordinal()
    except ValueError:
        day = 0
    pages = row["page_count"]
    return (-day, report_cadence_rank(row["title"]), int(pages > 12), pages, row["pdf_sha256"])


def fetch_catalog_candidates(
    store: DigestV2Store,
    *,
    products: list[str] | None = None,
    title_regex: str | None = None,
    exclude_only_products: list[str] | None = None,
    min_date: str | None = None,
    max_date: str | None = None,
    downloaded_since: datetime | None = None,
    storage_root: str | None = IMA_STORAGE_ROOT,
    include_report: Callable[[dict[str, Any]], bool] | None = None,
) -> list[dict[str, Any]]:
    """Query unique local PDFs from ima_reports.reports with storage path (IMA storage root by default)."""
    # A single PDF may have several catalog titles. When filtering titles in
    # Python, choose the first eligible, readable alias before collapsing a SHA.
    distinct = "" if include_report else "DISTINCT ON (r.sha256)"
    sql = f"""
        SELECT {distinct}
            r.sha256 AS pdf_sha256,
            r.title,
            r.report_date::text AS report_date,
            r.products,
            r.exchange_folder,
            f.created_at AS downloaded_at,
            s.directory || '/' || r.relative_path AS abs_path
        FROM ima_reports.reports r
        JOIN ima_reports.storage_roots s ON s.name = r.storage_root_name
        JOIN ima_reports.files f ON f.sha256 = r.sha256
        WHERE r.sha256 IS NOT NULL
          AND r.source_deleted = false
          AND r.relative_path IS NOT NULL
    """
    params: list[Any] = []
    if storage_root:
        sql += " AND r.storage_root_name = %s"
        params.append(storage_root)
    if products and title_regex:
        if exclude_only_products:
            sql += (
                " AND (r.products && %s::text[] OR ("
                "r.title ~ %s AND NOT (coalesce(r.products, '{}'::text[]) && %s::text[]"
                " AND NOT (coalesce(r.products, '{}'::text[]) && %s::text[]))))"
            )
            params.extend([products, title_regex, exclude_only_products, products])
        else:
            sql += " AND (r.products && %s::text[] OR r.title ~ %s)"
            params.extend([products, title_regex])
    elif products:
        sql += " AND r.products && %s::text[]"
        params.append(products)
    elif title_regex:
        if exclude_only_products:
            sql += " AND r.title ~ %s AND NOT (coalesce(r.products, '{}'::text[]) && %s::text[])"
            params.extend([title_regex, exclude_only_products])
        else:
            sql += " AND r.title ~ %s"
            params.append(title_regex)
    if min_date:
        sql += " AND r.report_date >= %s::date"
        params.append(min_date)
    if max_date:
        sql += " AND r.report_date <= %s::date"
        params.append(max_date)
    if downloaded_since is not None:
        sql += " AND f.created_at >= %s"
        params.append(downloaded_since)
    sql += " ORDER BY r.sha256, r.report_date DESC NULLS LAST, r.first_seen_at DESC, r.source_media_id"

    with store.session() as conn:
        rows = conn.execute(sql, params).fetchall()

    out = []
    accepted = set()
    root_resolved = ROOT.resolve()
    for r in rows:
        if include_report and (r["pdf_sha256"] in accepted or not include_report(r)):
            continue
        p = Path(r["abs_path"]).resolve()
        if not p.is_relative_to(root_resolved) or not p.is_file():
            continue
        out.append({
            "pdf_sha256": r["pdf_sha256"],
            "title": r["title"],
            "report_date": r["report_date"],
            "products": list(r["products"] or []),
            "exchange_folder": r["exchange_folder"],
            "downloaded_at": r["downloaded_at"].isoformat(),
            "pdf_path": str(p.relative_to(root_resolved)),
        })
        if include_report:
            accepted.add(r["pdf_sha256"])
    return out


def build_queue(
    candidates: list[dict[str, Any]],
    *,
    already_done_shas: set[str],
    page_counts: dict[str, int | None],
    max_pages: int = 12,
    jobs_dir: Path,
    diversify: bool = False,
    text_only: bool = False,
    views_only: bool = False,
    model: str = RUNNER_MODEL,
) -> list[dict[str, Any]]:
    """Deterministically rank eligible PDFs: daily/short first, newest date first."""
    if views_only:
        text_only = True
    active_ver = TEXT_VIEWS_VERSION if views_only else (TEXT_ONLY_VERSION if text_only else RUNNER_VERSION)
    eligible = []
    for row in candidates:
        sha = row["pdf_sha256"]
        if sha in already_done_shas:
            continue
        bundle_file = jobs_dir / sha / "bundle.json"
        if bundle_file.exists():
            try:
                b = read_json(bundle_file)
                if b.get("version") == active_ver and b.get("model") == model and not b.get("stage_failures"):
                    continue
            except (OSError, ValueError):
                pass
        pages = page_counts.get(sha)
        if pages is None or not (1 <= pages <= max_pages):
            continue
        eligible.append({
            **row,
            "page_count": pages,
            "cadence_rank": report_cadence_rank(row["title"]),
            "est_calls": (
                max(2, (pages + 9) // 10 + 1) if views_only
                else (max(2, (pages + 5) // 6 + 1) if text_only else max(2, pages + 1))
            ),
        })

    def sort_key(item: dict[str, Any]):
        d = item.get("report_date") or "0000-00-00"
        inv_date = "".join(chr(ord("9") - (ord(c) - ord("0"))) if c.isdigit() else c for c in d)
        p = item["page_count"]
        # Prioritize 2-8 page prose+table reports before 1-page pure-chart dashboards, then >8 page reports.
        page_tier = 0 if 2 <= p <= 8 else (1 if p == 1 else 2)
        return (item["cadence_rank"], page_tier, inv_date, p, item["pdf_sha256"])

    eligible.sort(key=sort_key)
    if not diversify:
        return eligible

    # Round-robin across (primary_product, report_date) inside each (cadence_rank, page_tier) so small batches maximize coverage.
    from collections import defaultdict, deque

    ordered: list[dict[str, Any]] = []
    tiers: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for item in eligible:
        p = item["page_count"]
        page_tier = 0 if 2 <= p <= 8 else (1 if p == 1 else 2)
        tiers[(item["cadence_rank"], page_tier)].append(item)

    for tier_key in sorted(tiers):
        buckets: dict[tuple[str, str], deque] = {}
        for item in tiers[tier_key]:
            prod = (item.get("products") or ["其他"])[0]
            bk = (prod, item.get("report_date") or "0000-00-00")
            buckets.setdefault(bk, deque()).append(item)
        keys = list(buckets.keys())
        while keys:
            next_keys = []
            for bk in keys:
                q = buckets[bk]
                if q:
                    ordered.append(q.popleft())
                if q:
                    next_keys.append(bk)
            keys = next_keys
    return ordered


def run_batch(
    *,
    work_dir: str | Path = "data/digest_v2",
    products: list[str] | None = None,
    title_regex: str | None = None,
    exclude_only_products: list[str] | None = None,
    all_products: bool = False,
    min_date: str | None = None,
    max_date: str | None = None,
    max_pages: int = 12,
    max_docs: int = 10,
    max_calls: int = 100,
    workers: int = 1,
    skip_any_version: bool = False,
    text_only: bool = False,
    views_only: bool = False,
    extract_effort: str | None = None,
    review_effort: str | None = None,
    backend: str = "codex",
    model: str | None = None,
    review_backend: str | None = None,
    review_model: str | None = None,
    run_review: bool = True,
    apply_db: bool = True,
    dry_run: bool = False,
    diversify: bool = False,
    transport: Any = None,
    store: DigestV2Store | None = None,
) -> dict[str, Any]:
    """Run bounded v2 extraction batch over prioritized reports."""
    model_spec = resolve_runner_models(
        backend=backend,
        model=model,
        review_backend=review_backend,
        review_model=review_model,
        extract_effort=extract_effort,
        review_effort=review_effort,
    )
    eff_extract_effort = model_spec["extract_effort"]
    eff_review_effort = model_spec["review_effort"]
    effective_bundle_model = model_spec["bundle_model"]
    if views_only:
        text_only = True
    active_ver = TEXT_VIEWS_VERSION if views_only else (TEXT_ONLY_VERSION if text_only else RUNNER_VERSION)
    base = local_path(work_dir, must_exist=False)
    jobs_dir = version_jobs_dir(base, active_ver, model_spec)
    jobs_dir.mkdir(parents=True, exist_ok=True)
    store = store or DigestV2Store()
    if apply_db and not dry_run:
        store.migrate()

    selected_products = None if all_products else (products if products is not None else (None if title_regex else DEFAULT_PRIORITY_PRODUCTS))
    candidates = fetch_catalog_candidates(
        store,
        products=selected_products,
        title_regex=title_regex,
        exclude_only_products=exclude_only_products,
        min_date=min_date,
        max_date=max_date,
    )
    page_counts = inspect_page_counts(candidates, base / "page-counts.json")
    if apply_db:
        done_shas = (
            store.existing_shas(model=effective_bundle_model)
            if skip_any_version
            else store.existing_shas(runner_version=active_ver, model=effective_bundle_model)
        )
    else:
        done_shas = set()
    queue = build_queue(
        candidates,
        already_done_shas=done_shas,
        page_counts=page_counts,
        max_pages=max_pages,
        jobs_dir=jobs_dir,
        diversify=diversify,
        text_only=text_only,
        views_only=views_only,
        model=effective_bundle_model,
    )

    if dry_run:
        preview = queue[:max_docs]
        return {
            "version": VERSION,
            "dry_run": True,
            "candidates_total": len(candidates),
            "eligible_in_page_limit": len(queue),
            "selected_count": len(preview),
            "estimated_calls": sum(x["est_calls"] for x in preview),
            "selected": [
                {
                    "sha256": x["pdf_sha256"][:12],
                    "report_date": x["report_date"],
                    "pages": x["page_count"],
                    "cadence": x["cadence_rank"],
                    "products": x["products"],
                    "title": x["title"],
                }
                for x in preview
            ],
        }

    calls_used = 0
    docs_done = 0
    totals = Counter()
    results = []
    lock = threading.Lock()
    n_workers = max(1, int(workers or 1))

    def _process_one(item: dict[str, Any]) -> dict[str, Any]:
        sha = item["pdf_sha256"]
        job_out = document_job_dir(base, active_ver, model_spec, sha, resume_previous=skip_any_version)
        bundle = run_document_v2(
            item["pdf_path"],
            job_out,
            extract_effort=eff_extract_effort,
            review_effort=eff_review_effort,
            backend=model_spec["backend"],
            model=model_spec["model"],
            review_backend=model_spec["review_backend"],
            review_model=model_spec["review_model"],
            run_review=run_review,
            text_only=text_only,
            views_only=views_only,
            max_pages=max_pages,
            transport=transport,
            report_products=item["products"],
        )
        return {"item": item, "job_out": job_out, "bundle": bundle}

    def _record_result(payload: dict[str, Any]) -> None:
        nonlocal calls_used, docs_done
        item = payload["item"]
        job_out = payload["job_out"]
        bundle = payload["bundle"]
        sha = item["pdf_sha256"]
        doc_calls = int(bundle.get("usage", {}).get("calls", 0))
        with lock:
            calls_used += doc_calls
            docs_done += 1
            for k in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens"):
                totals[k] += int(bundle.get("usage", {}).get(k, 0))
            for k in (
                "facts_total",
                "facts_verified",
                "facts_code_validated",
                "views_total",
                "views_verified",
                "views_code_validated",
                "stage_failures",
            ):
                totals[k] += int(bundle.get("counts", {}).get(k, 0))

            import_res = None
            if apply_db:
                import_res = store.import_bundle(job_out / "bundle.json", dry_run=False)

            entry = {
                "pdf_sha256": sha,
                "report_date": item["report_date"],
                "products": item["products"],
                "title": item["title"],
                "page_count": item["page_count"],
                "calls": doc_calls,
                "counts": bundle["counts"],
                "imported": import_res,
            }
            results.append(entry)

            status_payload = {
                "version": VERSION,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "max_docs": max_docs,
                "max_calls": max_calls,
                "max_pages": max_pages,
                "workers": n_workers,
                "docs_processed": docs_done,
                "calls_used": calls_used,
                "totals": dict(totals),
                "results": results,
            }
            write_json(base / "batch-status.json", status_payload)

    if n_workers == 1:
        for item in queue:
            if docs_done >= max_docs:
                break
            if calls_used >= max_calls or calls_used + 2 > max_calls:
                break
            _record_result(_process_one(item))
    else:
        it_queue = iter(queue)
        in_flight: dict[Any, dict[str, Any]] = {}
        submitted = 0
        with ThreadPoolExecutor(max_workers=n_workers) as pool:
            def _can_submit() -> bool:
                with lock:
                    est_pending = sum(max(2, x["est_calls"]) for x in in_flight.values())
                    return submitted < max_docs and (calls_used + est_pending + 2 <= max_calls)

            while len(in_flight) < n_workers and _can_submit():
                nxt = next(it_queue, None)
                if nxt is None:
                    break
                fut = pool.submit(_process_one, nxt)
                in_flight[fut] = nxt
                submitted += 1

            while in_flight:
                done_futs = next(as_completed(list(in_flight.keys())))
                in_flight.pop(done_futs)
                _record_result(done_futs.result())
                while len(in_flight) < n_workers and _can_submit():
                    nxt = next(it_queue, None)
                    if nxt is None:
                        break
                    fut = pool.submit(_process_one, nxt)
                    in_flight[fut] = nxt
                    submitted += 1

    return {
        "version": VERSION,
        "dry_run": False,
        "candidates_total": len(candidates),
        "eligible_in_page_limit": len(queue),
        "docs_processed": docs_done,
        "calls_used": calls_used,
        "totals": dict(totals),
        "results": results,
    }


def run_tiered_archive_batch(
    *,
    work_dir: str | Path = "data/digest_v2",
    max_docs: int = 0,
    max_calls: int = 0,
    workers: int = 20,
    backend: str = "codex",
    model: str | None = None,
    review_backend: str | None = None,
    review_model: str | None = None,
    extract_effort: str | None = None,
    review_effort: str | None = None,
    run_review: bool = True,
    dry_run: bool = False,
    json_days: int | None = None,
    transport: Any = None,
    store: DigestV2Store | None = None,
) -> dict[str, Any]:
    """Drain the archive queue, using import state and stage receipts to resume."""
    if workers < 1 or min(max_docs, max_calls) < 0:
        raise ValueError("workers must be positive and max-docs/max-calls must be nonnegative")
    model_spec = resolve_runner_models(
        backend=backend,
        model=model,
        review_backend=review_backend,
        review_model=review_model,
        extract_effort=extract_effort,
        review_effort=review_effort,
    )
    effective_bundle_model = model_spec["bundle_model"]
    base = local_path(work_dir, must_exist=False)
    with (ROOT / "tmp" / FULL_BATCH_LOCK_NAME).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"dry_run": dry_run, "skipped": "full_batch_holds_lock"}
        store = store or DigestV2Store()
        candidates = fetch_catalog_candidates(store)
        futures = [row for row in candidates if is_eligible_futures_report(row)]
        done = store.existing_shas(model=effective_bundle_model, exclude_stage_failures=True)
        page_counts = inspect_page_counts(
            futures, base / "page-counts.json", persist=not dry_run and base == ROOT / "data/digest_v2",
        )
        eligible = []
        for row in futures:
            pages = page_counts.get(row["pdf_sha256"])
            if isinstance(pages, int) and 1 <= pages <= TIERED_MAX_PAGES:
                version, _ = tiered_document_route(pages)
                eligible.append({**row, "page_count": pages, "runner_version": version})
        queue = sorted((row for row in eligible if row["pdf_sha256"] not in done), key=tiered_sort_key)
        selected = queue[:max_docs or None]
        summary = {
            "dry_run": dry_run,
            "candidates_total": len(candidates),
            "futures_candidates": len(futures),
            "excluded_by_title": len(candidates) - len(futures),
            "excluded_by_page_count": len(futures) - len(eligible),
            "total_eligible": len(eligible),
            "already_imported": len(eligible) - len(queue),
            "pending": len(queue),
            "selected_count": len(selected),
            "page_tiers": dict(Counter(row["runner_version"] for row in eligible)),
            "max_pages": TIERED_MAX_PAGES,
            "max_docs": max_docs,
            "max_calls": max_calls,
            "workers": workers,
            "run_review": run_review,
        }
        if dry_run:
            return {**summary, "selected": selected}
        return _drain_tiered_archive(
            selected, summary=summary, base=base, max_calls=max_calls, workers=workers,
            store=store, transport=transport, model_spec=model_spec,
            extract_effort=extract_effort, review_effort=review_effort, run_review=run_review,
            json_days=json_days,
        )


def _drain_tiered_archive(
    selected: list[dict[str, Any]], *, summary: dict[str, Any], base: Path,
    max_calls: int, workers: int, store: DigestV2Store, transport: Any,
    model_spec: dict[str, str], extract_effort: str | None = None, review_effort: str | None = None,
    run_review: bool = True, json_days: int | None = None,
) -> dict[str, Any]:
    from .luna_digest_v2_daily_service import _refresh_exports

    calls_used = 0
    call_lock = threading.Lock()
    progress = Counter(completed=0, imported=0, failed=0, budget_deferred=0)
    totals = Counter()
    recent = deque(maxlen=20)
    errors = deque(maxlen=50)
    started_at = datetime.now(timezone.utc).isoformat()
    in_flight = {}
    remaining = iter(selected)

    def reserve_call() -> None:
        nonlocal calls_used
        with call_lock:
            if max_calls and calls_used >= max_calls:
                raise CallBudgetExhausted()
            calls_used += 1

    def process(row: dict[str, Any]) -> dict[str, Any]:
        sha = row["pdf_sha256"]
        version, route = tiered_document_route(row["page_count"])
        route = apply_model_spec_to_route(
            route, model_spec, extract_effort=extract_effort, review_effort=review_effort,
        )
        out = document_job_dir(base, version, model_spec, sha)
        entry = {**row, "status": "failed"}
        with try_sha_lock(sha) as held:
            if not held:
                entry["status"] = "budget_deferred"
                entry["deferred_reason"] = "sha_locked_by_other_queue"
                return entry
            return _process_locked(row, entry, out, route)

    def _process_locked(row: dict[str, Any], entry: dict[str, Any], out: Path, route: dict[str, Any]) -> dict[str, Any]:
        sha = row["pdf_sha256"]
        try:
            bundle = run_document_v2(
                row["pdf_path"], out, **route,
                backend=model_spec["backend"],
                model=model_spec["model"],
                review_backend=model_spec["review_backend"],
                review_model=model_spec["review_model"],
                run_review=run_review,
                max_pages=TIERED_MAX_PAGES, max_transport_retries=1,
                before_model_call=reserve_call, replay_failed_stages=False, transport=transport,
                report_products=row["products"], expected_sha256=sha,
            )
            counts = bundle["counts"]
            entry.update(counts=counts, usage=bundle.get("usage", {}))
            admitted_items = (
                counts.get("facts_verified", 0)
                + counts.get("views_verified", 0)
                + (0 if run_review else (counts.get("facts_code_validated", 0) + counts.get("views_code_validated", 0)))
            )
            if bundle["stage_failures"] and not admitted_items:
                entry["error_type"] = "unverified_after_stage_failure"
            else:
                store.import_bundle(out / "bundle.json")
                entry["status"] = "imported"
        except CallBudgetExhausted:
            entry["status"] = "budget_deferred"
        except Exception as exc:
            entry["error_type"] = type(exc).__name__
        return entry

    def checkpoint(*, finished: bool = False) -> dict[str, Any]:
        with call_lock:
            used = calls_used
        now = datetime.now(timezone.utc).isoformat()
        status = {
            **summary, **progress, "remaining": summary["pending"] - progress["imported"],
            "in_flight": len(in_flight), "calls_used": used, "totals": dict(totals),
            "started_at": started_at, "updated_at": now, "finished_at": now if finished else None,
            "recent_completed": list(recent), "errors": list(errors),
        }
        write_json(base / "full-batch-status.json", status, temp_dir=ROOT / "tmp")
        return status

    with ThreadPoolExecutor(max_workers=workers) as pool:
        def fill_workers() -> None:
            while len(in_flight) < workers:
                with call_lock:
                    budget_exhausted = bool(max_calls and calls_used >= max_calls)
                if budget_exhausted or (row := next(remaining, None)) is None:
                    break
                in_flight[pool.submit(process, row)] = row["pdf_sha256"]

        fill_workers()
        checkpoint()
        while in_flight:
            future = next(as_completed(in_flight))
            in_flight.pop(future)
            entry = future.result()
            status = entry["status"]
            progress[status] += 1
            if status != "budget_deferred":
                progress["completed"] += 1
                recent.append(entry)
            if status == "failed":
                errors.append(entry)
            totals.update(entry.get("counts", {}))
            totals.update(entry.get("usage", {}))
            fill_workers()
            checkpoint()
            if status == "imported" and progress["imported"] % 200 == 0:
                try:
                    if json_days is not None:
                        _refresh_exports(store, base, json_days=json_days)
                    else:
                        _refresh_exports(store, base)
                except Exception as exc:
                    errors.append({"phase": "refresh_exports", "error_type": type(exc).__name__})
    if json_days is not None:
        _refresh_exports(store, base, json_days=json_days)
    else:
        _refresh_exports(store, base)
    return checkpoint(finished=True)


def main():
    parser = argparse.ArgumentParser(description="Bounded batch scheduler for luna_digest_v2.")
    parser.add_argument("--work-dir", default="data/digest_v2")
    parser.add_argument("--products", nargs="*", default=None)
    parser.add_argument("--title-regex", default=None)
    parser.add_argument("--exclude-only-products", nargs="*", default=None)
    parser.add_argument("--all-products", action="store_true")
    parser.add_argument("--min-date", default=None)
    parser.add_argument("--max-date", default=None)
    parser.add_argument("--max-pages", type=int, default=12)
    parser.add_argument("--max-docs", type=int)
    parser.add_argument("--max-calls", type=int)
    parser.add_argument("--workers", type=int)
    parser.add_argument("--tiered-full-archive", action="store_true",
                        help="Run both v2.6 tiers across the archive (0 or omitted caps are unlimited).")
    parser.add_argument("--skip-any-version", action="store_true")
    parser.add_argument("--text-only", action="store_true")
    parser.add_argument("--views-only", action="store_true")
    parser.add_argument("--extract-effort", default=None, choices=list(VALID_EFFORTS))
    parser.add_argument("--review-effort", default=None, choices=list(VALID_EFFORTS))
    parser.add_argument("--backend", default="codex", choices=sorted(VALID_BACKENDS))
    parser.add_argument("--model", default=None)
    parser.add_argument("--review-backend", default=None, choices=sorted(VALID_BACKENDS))
    parser.add_argument("--review-model", default=None)
    parser.add_argument("--skip-review", action="store_true")
    parser.add_argument("--no-db", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--diversify", action="store_true")
    parser.add_argument("--json-days", type=int, default=None, help="Recent day window for subjective_by_product_date.json (default 180)")
    args = parser.parse_args()

    if args.tiered_full_archive:
        if args.no_db:
            parser.error("--tiered-full-archive requires the digest store; use --dry-run for a preview")
        res = run_tiered_archive_batch(
            work_dir=args.work_dir, max_docs=args.max_docs or 0, max_calls=args.max_calls or 0,
            workers=20 if args.workers is None else args.workers,
            backend=args.backend, model=args.model,
            review_backend=args.review_backend, review_model=args.review_model,
            extract_effort=args.extract_effort, review_effort=args.review_effort,
            run_review=not args.skip_review,
            dry_run=args.dry_run,
            json_days=args.json_days,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return

    res = run_batch(
        work_dir=args.work_dir,
        products=args.products,
        title_regex=args.title_regex,
        exclude_only_products=args.exclude_only_products,
        all_products=args.all_products,
        min_date=args.min_date,
        max_date=args.max_date,
        max_pages=args.max_pages,
        max_docs=10 if args.max_docs is None else args.max_docs,
        max_calls=100 if args.max_calls is None else args.max_calls,
        workers=1 if args.workers is None else args.workers,
        skip_any_version=args.skip_any_version,
        text_only=args.text_only,
        views_only=args.views_only,
        extract_effort=args.extract_effort,
        review_effort=args.review_effort,
        backend=args.backend,
        model=args.model,
        review_backend=args.review_backend,
        review_model=args.review_model,
        run_review=not args.skip_review,
        apply_db=not args.no_db,
        dry_run=args.dry_run,
        diversify=args.diversify,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
