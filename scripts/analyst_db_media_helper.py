#!/usr/bin/env python3
"""Bounded on-demand helper invoked by rust/analyst-db-server for:
1. PDF page PNG rendering (with NVMe cache in tmp/web_pages/)
2. PDF bbox crop PNG rendering (with NVMe cache in tmp/web_crops/)
3. NHCI 20-constituent backtest JSON payload computation (reusing agent/nhci_backtest.py)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra").resolve()
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PAGE_CACHE_DIR = ROOT / "tmp/web_pages"
CROP_CACHE_DIR = ROOT / "tmp/web_crops"


def _resolve_pdf(pdf_path: str) -> Path:
    p = Path(pdf_path)
    if not p.is_absolute():
        p = (ROOT / p).resolve()
    else:
        p = p.resolve()
    if not p.is_relative_to(ROOT) or not p.is_file():
        raise FileNotFoundError(f"PDF not found inside workspace root: {pdf_path}")
    return p


def cmd_render_page(args: argparse.Namespace) -> None:
    import pymupdf

    pdf_file = _resolve_pdf(args.pdf_path)
    dpi = max(72, min(240, int(args.dpi)))
    page_num = max(1, int(args.page))
    PAGE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_path = PAGE_CACHE_DIR / f"{args.sha}_p{page_num}_d{dpi}.png"
    if not out_path.is_file():
        with pymupdf.open(str(pdf_file)) as doc:
            if page_num > len(doc):
                raise ValueError(f"page {page_num} exceeds page count {len(doc)}")
            page = doc[page_num - 1]
            pix = page.get_pixmap(dpi=dpi, alpha=False)
            tmp = out_path.with_suffix(f".{os.getpid()}.tmp.png")
            pix.save(str(tmp))
            os.replace(tmp, out_path)
    print(str(out_path))


def cmd_render_crop(args: argparse.Namespace) -> None:
    import pymupdf

    pdf_file = _resolve_pdf(args.pdf_path)
    dpi = max(96, min(260, int(args.dpi)))
    page_num = max(1, int(args.page))
    x0, y0, x1, y1 = float(args.x0), float(args.y0), float(args.x1), float(args.y1)
    key = hashlib.sha256(
        f"{args.sha}:{page_num}:{dpi}:{x0:.4f}:{y0:.4f}:{x1:.4f}:{y1:.4f}".encode()
    ).hexdigest()[:24]
    CROP_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out_path = CROP_CACHE_DIR / f"{args.sha[:16]}_p{page_num}_{key}.png"
    if not out_path.is_file():
        with pymupdf.open(str(pdf_file)) as doc:
            if page_num > len(doc):
                raise ValueError(f"page {page_num} exceeds page count {len(doc)}")
            page = doc[page_num - 1]
            rect = page.rect
            # Support both normalized [0..1] and absolute PDF coordinates
            if max(abs(x0), abs(y0), abs(x1), abs(y1)) <= 1.05:
                rx0, ry0 = x0 * rect.width, y0 * rect.height
                rx1, ry1 = x1 * rect.width, y1 * rect.height
            else:
                rx0, ry0, rx1, ry1 = x0, y0, x1, y1
            pad = 14.0
            clip = pymupdf.Rect(
                max(0.0, min(rx0, rx1) - pad),
                max(0.0, min(ry0, ry1) - pad),
                min(rect.width, max(rx0, rx1) + pad),
                min(rect.height, max(ry0, ry1) + pad),
            )
            if clip.is_empty or clip.width < 4 or clip.height < 4:
                clip = rect
            pix = page.get_pixmap(dpi=dpi, clip=clip, alpha=False)
            tmp = out_path.with_suffix(f".{os.getpid()}.tmp.png")
            pix.save(str(tmp))
            os.replace(tmp, out_path)
    print(str(out_path))


def cmd_nhci(args: argparse.Namespace) -> None:
    os.environ.setdefault(
        "PGSERVICEFILE",
        str(ROOT / "postgresql/pg_service.conf"),
    )
    os.environ.setdefault("PGSERVICE", "ima_reports")
    window_days = max(5, min(60, int(args.window)))

    from agent.luna_digest_v2_web import _build_nhci_cat_counts, _build_nhci_matrix_data
    from agent.nhci_backtest import compute_nhci_backtest

    mat, _ = _build_nhci_matrix_data()
    cat_counts, _ = _build_nhci_cat_counts()
    result = compute_nhci_backtest(mat, cat_counts, window_days=window_days)
    sys.stdout.write(json.dumps(result, ensure_ascii=False))


def cmd_day_members(args: argparse.Namespace) -> None:
    import psycopg
    from psycopg.rows import dict_row

    from agent.luna_digest_v2_labels import is_admitted_status
    from agent.luna_digest_v2_web import group_views_by_product_date
    from agent.publish_digest_days import _read_day_views

    request = json.load(sys.stdin)
    with psycopg.connect(row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        rows = _read_day_views(conn, args.date, shas=request["shas"])
    if request["admitted_only"]:
        rows = [row for row in rows if is_admitted_status(row["review_status"])]
    buckets = group_views_by_product_date(rows, product=args.product)["buckets"]
    members = [
        [item["run_id"], item["item_id"]]
        for bucket in buckets if bucket["report_date"] == args.date
        for item in bucket["items"]
    ]
    json.dump(members, sys.stdout)


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_page = sub.add_parser("render-page")
    p_page.add_argument("--sha", required=True)
    p_page.add_argument("--pdf-path", required=True)
    p_page.add_argument("--page", type=int, required=True)
    p_page.add_argument("--dpi", type=int, default=144)

    p_crop = sub.add_parser("render-crop")
    p_crop.add_argument("--sha", required=True)
    p_crop.add_argument("--pdf-path", required=True)
    p_crop.add_argument("--page", type=int, required=True)
    p_crop.add_argument("--x0", type=float, required=True)
    p_crop.add_argument("--y0", type=float, required=True)
    p_crop.add_argument("--x1", type=float, required=True)
    p_crop.add_argument("--y1", type=float, required=True)
    p_crop.add_argument("--dpi", type=int, default=180)

    p_nhci = sub.add_parser("nhci")
    p_nhci.add_argument("--window", type=int, default=20)

    p_members = sub.add_parser("day-members")
    p_members.add_argument("--product", required=True)
    p_members.add_argument("--date", required=True)

    args = parser.parse_args()
    if args.cmd == "render-page":
        cmd_render_page(args)
    elif args.cmd == "render-crop":
        cmd_render_crop(args)
    elif args.cmd == "nhci":
        cmd_nhci(args)
    elif args.cmd == "day-members":
        cmd_day_members(args)


if __name__ == "__main__":
    main()
