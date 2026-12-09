"""Bounded, deterministic, read-only PDF evidence tools for Luna runners.

Page numbers and coordinates in the public API are one-based and normalized to
the physical page. PDF text is returned as source blocks with stable evidence
identifiers; this module never joins separate blocks into a quote.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

import pymupdf


PROJECT_ROOT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra").resolve()
MAX_SEARCH_PAGES = 8
MAX_FIND_LIMIT = 20
MAX_CONTEXT_BLOCKS = 3
MIN_RENDER_WIDTH = 1200
MAX_MANIFEST_PAGES = 300
MAX_TABLE_SCAN_PAGES = 24
MAX_BLOCKS_PER_PAGE = 500
MAX_TEXT_CHARS_PER_PAGE = 50000
MAX_BLOCK_CHARS = 12000
MAX_RENDER_PIXELS = 16_000_000
MAX_RENDER_DIMENSION = 12_000
MAX_PAGE_ASPECT_RATIO = 10.0
MAX_TABLES_PER_PAGE = 12
MAX_TABLE_CELLS = 600
MAX_TABLE_TEXT_CHARS = 30000
MAX_CELL_TEXT_CHARS = 3000


class PdfEvidenceError(ValueError):
    """An invalid request, unsafe path, or changed source document."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _strict_int(value: Any, name: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PdfEvidenceError(f"{name} must be an integer")
    if not minimum <= value <= maximum:
        raise PdfEvidenceError(f"{name} must be between {minimum} and {maximum}")
    return value


def _bbox_values(value: Any) -> tuple[float, float, float, float]:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise PdfEvidenceError("bbox must contain four normalized numbers")
    vals = []
    for part in value:
        if isinstance(part, bool) or not isinstance(part, (int, float)):
            raise PdfEvidenceError("bbox values must be finite numbers")
        part = float(part)
        if not math.isfinite(part) or part < 0 or part > 1:
            raise PdfEvidenceError("bbox values must be finite and within [0, 1]")
        vals.append(part)
    x0, y0, x1, y1 = vals
    if x0 >= x1 or y0 >= y1:
        raise PdfEvidenceError("bbox must have positive width and height")
    return x0, y0, x1, y1


class PdfEvidenceTools:
    """Read-only evidence access for one pinned PDF inside this project."""

    def __init__(self, pdf_path: str | Path, expected_sha256: str,
                 output_dir: str | Path | None = None):
        if not isinstance(expected_sha256, str) or len(expected_sha256) != 64 or any(
            c not in "0123456789abcdefABCDEF" for c in expected_sha256
        ):
            raise PdfEvidenceError("expected_sha256 must be a 64-character hex digest")
        if not isinstance(pdf_path, (str, Path)):
            raise PdfEvidenceError("pdf_path must name a project PDF")
        raw = Path(pdf_path)
        candidate = raw if raw.is_absolute() else PROJECT_ROOT / raw
        self.pdf_path = candidate.resolve(strict=True)
        if not self.pdf_path.is_relative_to(PROJECT_ROOT) or not self.pdf_path.is_file():
            raise PdfEvidenceError("PDF must be a file inside the project root")
        if self.pdf_path.suffix.lower() != ".pdf":
            raise PdfEvidenceError("source file must have a .pdf extension")
        self.expected_sha256 = expected_sha256.lower()
        if _sha256(self.pdf_path) != self.expected_sha256:
            raise PdfEvidenceError("PDF SHA-256 does not match expected_sha256")

        default_out = PROJECT_ROOT / "data/report_digest/luna-code-pilot/tools/resources"
        out_candidate = Path(output_dir) if output_dir is not None else default_out
        if not out_candidate.is_absolute():
            out_candidate = PROJECT_ROOT / out_candidate
        self.output_dir = out_candidate.resolve()
        if not self.output_dir.is_relative_to(PROJECT_ROOT):
            raise PdfEvidenceError("output_dir must be inside the project root")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._check_source()
        try:
            self._doc = pymupdf.open(self.pdf_path)
        except Exception as exc:
            raise PdfEvidenceError("PDF could not be opened") from exc
        if not self._doc.is_pdf:
            raise PdfEvidenceError("source is not a PDF")
        self._pages = len(self._doc)

    def _check_source(self) -> None:
        if _sha256(self.pdf_path) != self.expected_sha256:
            raise PdfEvidenceError("source PDF changed after initialization")

    def _page(self, page: Any):
        self._check_source()
        page_no = _strict_int(page, "page", 1, max(1, self._pages))
        if self._pages < 1:
            raise PdfEvidenceError("PDF has no physical pages")
        return self._doc.load_page(page_no - 1)

    def _blocks(self, page_no: int) -> list[dict[str, Any]]:
        # Public methods pin the source hash at entry and exit. Avoid hashing a
        # potentially large PDF again for every page/block during one call.
        page = self._doc.load_page(page_no - 1)
        found: list[dict[str, Any]] = []
        data = page.get_text("dict", sort=False)
        for block_index, block in enumerate(data.get("blocks", [])):
            if block.get("type") != 0:
                continue
            lines = []
            for line_index, line in enumerate(block.get("lines", [])):
                spans = [s for s in line.get("spans", []) if s.get("text")]
                raw = "".join(s["text"] for s in spans)
                if raw.strip():
                    lines.append({"line_index": line_index, "text": raw,
                                  "bbox": tuple(float(v) for v in line["bbox"])})
            text = "\n".join(line["text"] for line in lines)
            if not text.strip():
                continue
            rect = tuple(float(v) for v in block["bbox"])
            identity = json.dumps([self.expected_sha256, page_no, block_index,
                                   [round(v, 3) for v in rect], text],
                                  ensure_ascii=False, separators=(",", ":"))
            stable_id = "ev_" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:24]
            found.append({"id": stable_id, "block_index": block_index,
                          "bbox": rect, "text": text, "lines": lines})
        return found

    def _bounded_blocks(self, page_no: int) -> list[dict[str, Any]]:
        found = self._blocks(page_no)
        total_chars = sum(len(block["text"]) for block in found)
        if len(found) > MAX_BLOCKS_PER_PAGE or total_chars > MAX_TEXT_CHARS_PER_PAGE:
            raise PdfEvidenceError(
                f"page {page_no} exceeds the text output budget "
                f"({len(found)} blocks, {total_chars} characters; limits "
                f"{MAX_BLOCKS_PER_PAGE} blocks, {MAX_TEXT_CHARS_PER_PAGE} characters)"
            )
        if any(len(block["text"]) > MAX_BLOCK_CHARS for block in found):
            raise PdfEvidenceError(
                f"page {page_no} contains a text block exceeding {MAX_BLOCK_CHARS} characters"
            )
        return found

    @staticmethod
    def _public_block(page_no: int, block: dict[str, Any]) -> dict[str, Any]:
        return {"evidence_id": block["id"], "page": page_no,
                "bbox": [round(v, 2) for v in block["bbox"]],
                "quote": block["text"],
                "quote_kind": "native_layout_block_reconstruction",
                "quote_is_exact_native_literal": False,
                "quote_assembly": "PDF text spans concatenated within layout lines; line breaks inserted between nonempty lines. Verify against the native page before treating as a continuous literal quote."}

    def manifest(self) -> dict[str, Any]:
        self._check_source()
        if self._pages > MAX_MANIFEST_PAGES:
            raise PdfEvidenceError(
                f"manifest page budget exceeded: {self._pages} physical pages; "
                f"limit is {MAX_MANIFEST_PAGES}"
            )
        pages = []
        for page_no in range(1, self._pages + 1):
            page = self._doc.load_page(page_no - 1)
            blocks = self._bounded_blocks(page_no)
            chars = sum(len(b["text"]) for b in blocks)
            images = page.get_images(full=True)
            table_candidates = None
            finder = getattr(page, "find_tables", None)
            table_scan_status = "unsupported"
            if callable(finder) and page_no <= MAX_TABLE_SCAN_PAGES:
                try:
                    table_candidates = len(finder().tables)
                    table_scan_status = "scanned_layout_candidates_only"
                except Exception:
                    table_candidates = None
                    table_scan_status = "failed"
            elif callable(finder):
                table_scan_status = "not_scanned_budget"
            pages.append({"page": page_no,
                          "width_pt": round(float(page.rect.width), 2),
                          "height_pt": round(float(page.rect.height), 2),
                          "text_blocks": len(blocks), "text_characters": chars,
                          "embedded_images": len(images),
                          "readability": "readable_text" if chars else ("image_or_scan" if images else "empty_or_unreadable"),
                          "table_layout_candidates": table_candidates,
                          "table_scan_status": table_scan_status})
        self._check_source()
        return {"source_sha256": self.expected_sha256,
                "source_path": self.pdf_path.relative_to(PROJECT_ROOT).as_posix(),
                "physical_page_count": self._pages,
                "page_numbering": "one-based physical PDF pages",
                "pages": pages}

    def page_info(self, page: int) -> dict[str, Any]:
        p = self._page(page)
        blocks = self._bounded_blocks(page)
        cover = None
        if page == 1:
            from .raster_masthead_date import read_cover

            cover = read_cover(p)
        self._check_source()
        return {"source_sha256": self.expected_sha256, "page": page,
                **({"printed_cover_issue": cover} if cover else {}),
                "width_pt": round(float(p.rect.width), 2),
                "height_pt": round(float(p.rect.height), 2),
                "readability": "readable_text" if any(b["text"].strip() for b in blocks) else "image_or_scan_or_empty",
                "text_blocks": [self._public_block(page, b) for b in blocks]}

    def find_text(self, query: str, page_range: list[int] | tuple[int, int] | None = None,
                  limit: int = 20) -> dict[str, Any]:
        self._check_source()
        if not isinstance(query, str) or not query.strip() or len(query) > 500:
            raise PdfEvidenceError("query must be non-empty text of at most 500 characters")
        limit = _strict_int(limit, "limit", 1, MAX_FIND_LIMIT)
        if page_range is None:
            start, end = 1, min(self._pages, MAX_SEARCH_PAGES)
            capped = self._pages > MAX_SEARCH_PAGES
        else:
            if not isinstance(page_range, (list, tuple)) or len(page_range) != 2:
                raise PdfEvidenceError("page_range must be [first_page, last_page]")
            start = _strict_int(page_range[0], "page_range start", 1, self._pages)
            end = _strict_int(page_range[1], "page_range end", 1, self._pages)
            if start > end:
                raise PdfEvidenceError("page_range start must not exceed end")
            if end - start + 1 > MAX_SEARCH_PAGES:
                raise PdfEvidenceError(f"page_range may cover at most {MAX_SEARCH_PAGES} pages")
            capped = False
        matches = []
        results_truncated = False
        for page_no in range(start, end + 1):
            for block in self._bounded_blocks(page_no):
                if query.casefold() in block["text"].casefold():
                    if len(matches) == limit:
                        results_truncated = True
                        break
                    item = self._public_block(page_no, block)
                    item["matched_query"] = query
                    matches.append(item)
            if results_truncated:
                break
        self._check_source()
        return {"source_sha256": self.expected_sha256, "query": query,
                "matches": matches, "match_count": len(matches),
                "limit": limit, "truncated": results_truncated or capped,
                "results_truncated": results_truncated, "coverage_truncated": capped,
                "searched_pages": [start, end],
                "coverage_note": (f"Search covers pages {start}-{end}; default searches are capped at {MAX_SEARCH_PAGES} pages." if capped else f"Search covers pages {start}-{end}.")}

    def get_region(self, page: int, bbox: list[float] | tuple[float, ...],
                   context_blocks: int = 1) -> dict[str, Any]:
        p = self._page(page)
        aspect = max(float(p.rect.width), float(p.rect.height)) / min(float(p.rect.width), float(p.rect.height))
        if aspect > MAX_PAGE_ASPECT_RATIO:
            raise PdfEvidenceError(f"page aspect ratio {aspect:.2f} exceeds render limit {MAX_PAGE_ASPECT_RATIO}")
        normalized = _bbox_values(bbox)
        context_blocks = _strict_int(context_blocks, "context_blocks", 0, MAX_CONTEXT_BLOCKS)
        rect = p.rect
        req = pymupdf.Rect(normalized[0] * rect.width, normalized[1] * rect.height,
                           normalized[2] * rect.width, normalized[3] * rect.height)
        blocks = self._bounded_blocks(page)
        intersecting = [b for b in blocks if pymupdf.Rect(b["bbox"]).intersects(req)]
        selected = set(b["id"] for b in intersecting)
        # Infer separated text columns from the largest horizontal gap. If the
        # layout does not show a reliable gap, return requested-region text
        # only; geometric proximity is never presented as proven same-column.
        if intersecting and context_blocks:
            centers = sorted((b["bbox"][0] + b["bbox"][2]) / 2 for b in blocks)
            gaps = [(centers[i + 1] - centers[i], i) for i in range(len(centers) - 1)]
            largest_gap, split_at = max(gaps, default=(0.0, -1))
            has_column_split = largest_gap >= rect.width * 0.12
            if has_column_split:
                split_x = (centers[split_at] + centers[split_at + 1]) / 2
                column_by_id = {b["id"]: (0 if (b["bbox"][0] + b["bbox"][2]) / 2 <= split_x else 1) for b in blocks}
                requested_columns = {column_by_id[b["id"]] for b in intersecting}
                candidates = []
                for b in blocks:
                    if b["id"] in selected or column_by_id[b["id"]] not in requested_columns:
                        continue
                    x0, y0, x1, y1 = b["bbox"]
                    if any(x0 < hit["bbox"][2] and hit["bbox"][0] < x1 for hit in intersecting):
                        dy = min(abs(y0 - hit["bbox"][3]) if y0 >= hit["bbox"][3] else abs(hit["bbox"][1] - y1)
                                 for hit in intersecting)
                        candidates.append((dy, b))
                for _, b in sorted(candidates, key=lambda pair: (pair[0], pair[1]["bbox"][1]))[:context_blocks]:
                    selected.add(b["id"])
        chosen = [b for b in blocks if b["id"] in selected]
        if chosen:
            actual = pymupdf.Rect(chosen[0]["bbox"])
            for b in chosen[1:]:
                actual |= pymupdf.Rect(b["bbox"])
            actual &= rect
        else:
            actual = req

        # Full-page fallback is always supplied, rendered at >=1200 px wide.
        scale = max(1.0, MIN_RENDER_WIDTH / float(rect.width))
        scale = min(scale, MAX_RENDER_DIMENSION / float(rect.width), MAX_RENDER_DIMENSION / float(rect.height),
                    math.sqrt(MAX_RENDER_PIXELS / (float(rect.width) * float(rect.height))))
        if rect.width * scale < MIN_RENDER_WIDTH:
            raise PdfEvidenceError("page dimensions exceed the screenshot pixel budget at minimum render width")
        pix = p.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False)
        if pix.width > MAX_RENDER_DIMENSION or pix.height > MAX_RENDER_DIMENSION or pix.width * pix.height > MAX_RENDER_PIXELS:
            raise PdfEvidenceError("rendered page exceeds screenshot pixel budget")
        out_dir = self.output_dir / self.expected_sha256[:16]
        out_dir.mkdir(parents=True, exist_ok=True)
        relpath = Path(self.expected_sha256[:16]) / f"page-{page:04d}-region.png"
        dest = (self.output_dir / relpath).resolve()
        if not dest.is_relative_to(self.output_dir):
            raise PdfEvidenceError("generated resource path escaped output_dir")
        self._check_source()
        pix.save(dest)
        try:
            self._check_source()
        except PdfEvidenceError:
            dest.unlink(missing_ok=True)
            raise
        return {"source_sha256": self.expected_sha256, "page": page,
                "requested_bbox_normalized": [round(v, 6) for v in normalized],
                "actual_context_bbox_pt": [round(v, 2) for v in actual],
                "context_blocks_requested": context_blocks,
                "context_blocks_returned": [self._public_block(page, b) for b in chosen],
                "context_selection": ("separated_column_geometry" if chosen else "requested_region_only"),
                "column_identity_verified": False,
                "image": {"path": relpath.as_posix(), "mime_type": "image/png",
                          "width_px": pix.width, "height_px": pix.height,
                          "native_render": True, "render_scope": "complete_physical_page_fallback"},
                "coverage_note": "Image is a full-page fallback. Text is native layout-block reconstruction, not certified continuous literal text. Supplemental context uses separated-column geometry where detectable; column identity is not semantically verified."}

    def table_candidates(self, page: int) -> dict[str, Any]:
        """Return bounded PyMuPDF layout candidates; never interpret table facts."""
        p = self._page(page)
        finder = getattr(p, "find_tables", None)
        if not callable(finder):
            return {"source_sha256": self.expected_sha256, "page": page,
                    "status": "unknown", "tables": [], "truncated": False,
                    "diagnostic": "PyMuPDF table candidate detection is unavailable on this runtime."}
        try:
            candidates = finder().tables
        except Exception as exc:
            self._check_source()
            return {"source_sha256": self.expected_sha256, "page": page,
                    "status": "unknown", "tables": [], "truncated": False,
                    "diagnostic": f"Table candidate detection failed: {type(exc).__name__}"}

        tables: list[dict[str, Any]] = []
        total_cells = 0
        total_chars = 0
        truncated = len(candidates) > MAX_TABLES_PER_PAGE
        for table_index, table in enumerate(candidates[:MAX_TABLES_PER_PAGE]):
            row_count = int(table.row_count)
            col_count = int(table.col_count)
            cell_count = row_count * col_count
            table_out: dict[str, Any] = {
                "candidate_index": table_index,
                "bbox_pt": [round(float(v), 2) for v in table.bbox],
                "row_count": row_count,
                "column_count": col_count,
                "cells": [],
                "truncated": False,
                "candidate_only": True,
            }
            available = MAX_TABLE_CELLS - total_cells
            if cell_count > available:
                table_out["truncated"] = True
                table_out["truncation_reason"] = "cell_count_budget"
                truncated = True
                tables.append(table_out)
                continue
            total_cells += cell_count
            try:
                extracted = table.extract()
            except Exception:
                table_out["truncated"] = True
                table_out["truncation_reason"] = "cell_text_extraction_failed"
                truncated = True
                tables.append(table_out)
                continue
            cell_bboxes = table.cells
            for row_index in range(row_count):
                for col_index in range(col_count):
                    flat_index = row_index * col_count + col_index
                    text = (extracted[row_index][col_index]
                            if row_index < len(extracted) and col_index < len(extracted[row_index]) else None)
                    text = text if isinstance(text, str) else ""
                    cell_truncated = False
                    if total_chars + len(text) > MAX_TABLE_TEXT_CHARS:
                        remaining = max(0, MAX_TABLE_TEXT_CHARS - total_chars)
                        text = text[:remaining]
                        cell_truncated = True
                        table_out["truncated"] = True
                        table_out["truncation_reason"] = "text_budget"
                        truncated = True
                    elif len(text) > MAX_CELL_TEXT_CHARS:
                        text = text[:MAX_CELL_TEXT_CHARS]
                        cell_truncated = True
                        table_out["truncated"] = True
                        table_out["truncation_reason"] = "per_cell_text_budget"
                        truncated = True
                    total_chars += len(text)
                    raw_bbox = cell_bboxes[flat_index] if flat_index < len(cell_bboxes) else None
                    cell = {"row": row_index, "column": col_index,
                            "bbox_pt": ([round(float(v), 2) for v in raw_bbox]
                                        if raw_bbox is not None else None),
                            "text": text, "text_truncated": cell_truncated}
                    table_out["cells"].append(cell)
                    has_more_cells = (row_index < row_count - 1 or col_index < col_count - 1
                                      or table_index < len(candidates[:MAX_TABLES_PER_PAGE]) - 1)
                    if total_chars >= MAX_TABLE_TEXT_CHARS and has_more_cells:
                        # Do not emit an incomplete-looking matrix as complete.
                        table_out["truncated"] = True
                        table_out["truncation_reason"] = "text_budget"
                        truncated = True
                        break
                if total_chars >= MAX_TABLE_TEXT_CHARS and table_out["truncated"]:
                    break
            if table_out["truncated"]:
                truncated = True
            tables.append(table_out)
        self._check_source()
        return {"source_sha256": self.expected_sha256, "page": page,
                "status": "candidates_found" if tables else "no_candidates",
                "tables": tables, "truncated": truncated,
                "limits": {"max_tables": MAX_TABLES_PER_PAGE,
                           "max_cells": MAX_TABLE_CELLS,
                           "max_text_characters": MAX_TABLE_TEXT_CHARS,
                           "max_cell_text_characters": MAX_CELL_TEXT_CHARS},
                "diagnostic": "Layout candidates only. Cell text and coordinates are native table-detection output; no metric, unit, label, or reported fact has been inferred or validated."}

    def dispatch(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(name, str):
            raise PdfEvidenceError("tool name must be text")
        if not isinstance(args, dict):
            raise PdfEvidenceError("tool arguments must be an object")
        if name == "page_info":
            if set(args) != {"page"}:
                raise PdfEvidenceError("page_info accepts only {page}")
            return self.page_info(args["page"])
        if name == "find_text":
            if set(args) - {"query", "page_range", "limit"} or "query" not in args:
                raise PdfEvidenceError("find_text accepts query, optional page_range and limit")
            return self.find_text(args["query"], args.get("page_range"), args.get("limit", 20))
        if name == "get_region":
            if set(args) != {"page", "bbox"} and set(args) != {"page", "bbox", "context_blocks"}:
                raise PdfEvidenceError("get_region accepts page, bbox and optional context_blocks")
            return self.get_region(args["page"], args["bbox"], args.get("context_blocks", 1))
        if name == "table_candidates":
            if set(args) != {"page"}:
                raise PdfEvidenceError("table_candidates accepts only {page}")
            return self.table_candidates(args["page"])
        raise PdfEvidenceError("unsupported PDF tool")

