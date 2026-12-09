"""Read historical page evidence without running OCR or changing extraction artifacts."""
from __future__ import annotations

from collections import defaultdict
from functools import cached_property
import hashlib
import json
from pathlib import Path
import re

from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_router import (
    _bbox_union, _native_column_flows, _ocr_column_flows, _ocr_column_successors, _page_ocr_lines, build_table_payload,
)
from .paths import PHYSICAL_ROOT

VERSION = "cached-view-evidence-v1"
_COORDINATES = "display_normalized_top_left"
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Equivalent glyph styles only. Preserve all punctuation positions, signs and digits.
_STYLE = str.maketrans("，；：！？（）％．＋－", ",;:!?()%.+-")
_WHITESPACE = re.compile(r"\s+")
_NUMERIC_MARKS = frozenset("+-,.%")
_PAGED_UNIT_ID = re.compile(r"^p(\d+)-(?:b|ocr)")


def _box(unit):
    bbox = unit.get("bbox")
    if (isinstance(bbox, (list, tuple)) and len(bbox) == 4
            and all(type(n) in (int, float) and 0 <= n <= 1 for n in bbox)
            and bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        return tuple(bbox)
    return None


def _signature(units, id_key, page_number):
    result = {}
    for unit in units:
        unit_id = unit.get(id_key)
        bbox = _box(unit)
        text = unit.get("text")
        if not isinstance(unit_id, str) or not unit_id or not bbox or not isinstance(text, str):
            return None
        id_page = _PAGED_UNIT_ID.match(unit_id)
        if unit_id in result or (id_page and int(id_page[1]) != page_number):
            return None
        result[unit_id] = (bbox, text.strip(), unit.get("roi_id"), unit.get("roi_kind"), bool(unit.get("is_axis_tick")))
    return result


def _explicit_ocr_lines(page):
    raw_lines = page.get("ocr", {}).get("lines", [])
    if any(not (line.get("ocr_id") or line.get("id")) for line in raw_lines
           if not line.get("overlaps_native") and (line.get("text") or "").strip()):
        raise ValueError("Missing stable OCR line ID")
    return _page_ocr_lines(page)


def _source_units(page):
    page_number = page["page_number"]
    return (
        _signature(page.get("blocks", []), "id", page_number),
        _signature(_explicit_ocr_lines(page), "ocr_id", page_number),
    )


def _extends(candidate, base):
    """Require a same-page anchor and complete retention of historical source units."""
    if None in (*candidate, *base) or not any(base):
        return False
    for new, old in zip(candidate, base):
        for unit_id, signature in old.items():
            unit = new.get(unit_id)
            if unit is None or unit[0] != signature[0] or unit[2:] != signature[2:]:
                return False
            if not unit[1].startswith(signature[1]):
                return False
    return True


def _artifact(path, kind, raw):
    resolved = path.resolve()
    return {
        "kind": kind,
        "path": str(resolved.relative_to(PHYSICAL_ROOT)) if resolved.is_relative_to(PHYSICAL_ROOT) else str(resolved),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "coordinate_space": _COORDINATES,
        "version": VERSION,
    }


def _read_prepared(path, source_sha256, page_count):
    try:
        raw = path.read_bytes()
        prepared = json.loads(raw)
        if (prepared.get("sha256") != source_sha256 or prepared.get("page_count") != page_count
                or prepared.get("schema_version") != "1.0" or prepared.get("parse_key") != path.parent.name
                or prepared.get("status") != "prepared"):
            return None
        pages = {page["page_number"]: page for page in prepared["pages"]}
        if set(pages) != set(range(1, page_count + 1)) or len(prepared["pages"]) != page_count:
            return None
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        return None
    return pages, _artifact(path, "prepared", raw)


def _routed_table_geometry(page, cached):
    # The compact route retained cell text, original row indices and column order.
    # Recreate it before attaching boxes discarded during serialization.
    candidates = [(table, build_table_payload(cached, table)["rows"])
                  for table in cached.get("tables", []) if not table.get("error")]
    replacements = {}
    for index, routed in enumerate(page["inline_view_tables"]):
        matches = [table for table, rows in candidates if rows == routed]
        if len(matches) == 1:
            replacements[f"p{page['page_number']}-itbl{index}"] = matches[0]
    if replacements:
        return [replacements.get(table["id"], table) for table in page["tables"]]
    return None


def load_cached_view_pages(
    route_path: Path, source_sha256: str, *, artifacts_root: Path | None = None,
    page_numbers: set[int] | None = None, pinned_sources: dict | None = None, include_table_geometry: bool = False,
    include_ocr_confidence: bool = False,
) -> dict[int, dict]:
    """Load only pages tied to the verified source digest and parent route.

    The caller verifies the PDF bytes once. A prepared page may supersede the route
    page when it contains every routed source unit and is compatible with every
    other eligible cache. Route-only pages retain the routed OCR units and metadata.
    """
    raw = route_path.read_bytes()
    route = json.loads(raw)
    if not _SHA256.fullmatch(source_sha256) or route.get("pdf_sha256") != source_sha256:
        raise ValueError("Historical route source SHA-256 differs")
    count = route.get("page_count")
    if type(count) is not int or count < 1:
        raise ValueError("Invalid historical route page count")
    tasks = route.get("page_tasks", [])
    numbers = [task.get("page_number") for task in tasks]
    if len(set(numbers)) != len(numbers) or any(type(n) is not int or not 1 <= n <= count for n in numbers):
        raise ValueError("Invalid historical route page numbers")

    if page_numbers is not None:
        tasks = [task for task in tasks if task["page_number"] in page_numbers]
    if not tasks:
        return {}
    # The historical router carries source IDs under block_id and ocr_id.
    filtered_route = {
        **route,
        "page_tasks": tasks,
        "table_tasks": [table for table in route.get("table_tasks", [])
                        if page_numbers is None or table["page_number"] in page_numbers],
    }
    pages, _ = build_pages_from_route(filtered_route)
    missing_block_ids = {
        task["page_number"] for task in tasks
        if any(not (unit.get("id") or unit.get("block_id"))
               for unit in (task.get("all_blocks") or task.get("blocks") or []))
    }
    route_source = _artifact(route_path, "route", raw)
    parse_dir = (artifacts_root or (PHYSICAL_ROOT / "artifacts")) / source_sha256 / "parse"
    sources = []
    for path in sorted(parse_dir.glob("*/prepared.json")):
        if pinned_sources is not None and not any(
            entry["kind"] == "prepared" and PHYSICAL_ROOT / entry["path"] == path
            for entry in pinned_sources.values()
        ):
            continue
        if path.resolve() != path.absolute():
            continue
        saved = _read_prepared(path, source_sha256, count)
        if saved:
            sources.append(saved)
    selected = {}
    for number, page in pages.items():
        if number in missing_block_ids:
            continue
        try:
            route_signature = _source_units(page)
            candidates = []
            for saved, source in sources:
                if pinned_sources is not None and source != pinned_sources.get(str(number)):
                    continue
                # Multiple parses can agree on the text and disagree on OCR
                # confidence. Keep the pinned route unless one parse owns it.
                if include_ocr_confidence and route_signature[1] and len(sources) > 1:
                    continue
                cached = saved[number]
                signature = _source_units(cached)
                if (_extends(signature, route_signature) and (signature != route_signature or
                        (include_ocr_confidence and len(sources) == 1 and route_signature[1]))):
                    candidates.append((cached, source, signature))
            chosen = next((candidate for candidate in candidates
                           if all(_extends(candidate[2], other[2]) for other in candidates)), None)
        except (TypeError, AttributeError, ValueError, KeyError, IndexError):
            chosen = None
        if chosen:
            prepared, source, _ = chosen
            # Routed tables retain the old extraction context. Only the source
            # geometry channels are replaced by one complete prepared page.
            page = {**page, "blocks": prepared.get("blocks", []), "ocr": prepared.get("ocr", {})}
        else:
            source = route_source
        if include_table_geometry and len(sources) == 1 and page.get("inline_view_tables"):
            cached_pages, prepared_source = sources[0]
            cached = cached_pages[number]
            try:
                compatible = _extends(_source_units(cached), _source_units(pages[number]))
                tables = _routed_table_geometry(page, cached) if compatible else None
            except (TypeError, AttributeError, ValueError, KeyError, IndexError):
                tables = None
            if tables:
                page, source = {**page, "tables": tables}, prepared_source
        if pinned_sources is not None and source != pinned_sources.get(str(number)):
            raise ValueError("Archived page evidence differs from its recorded source")
        selected[number] = _CachedPage(page, source)
    return selected


def _normalize(value):
    # Keep whitespace between digits as a boundary so "1 2" never proves "12".
    return _indexed_text([{"text": value}])[0].strip()


class _CachedPage(dict):
    def __init__(self, page, source):
        super().__init__(page, cached_source=source)

    @cached_property
    def quote_index(self):
        return tuple(_quote_index(self))


def _quote_chains(page):
    blocks = [u for u in page.get("blocks", []) if u.get("text")]
    ocr = _explicit_ocr_lines(page)
    if None in (_signature(blocks, "id", page["page_number"]),
                _signature(ocr, "ocr_id", page["page_number"])):
        return
    groups = defaultdict(list)
    for unit in ocr:
        if _box(unit) and unit.get("ocr_id") and not unit.get("is_axis_tick"):
            groups[(unit.get("roi_id"), unit.get("roi_kind"))].append(unit)
    yield from ((False, chain) for chain in _native_column_flows(blocks))
    yield from ((False, [unit]) for unit in blocks)
    for units in groups.values():
        yield from ((True, chain) for chain in _ocr_column_flows(units))
        if not units[0].get("roi_kind") or units[0]["roi_kind"] in {"text", "paragraph"}:
            yield from ((True, chain) for chain in _split_prose_flows(units))
        yield from ((True, [unit]) for unit in units)


def _split_prose_flows(units):
    """Reassemble prose rows split by OCR into touching boxes with jittered tops."""
    # Cluster by baseline before sorting left-to-right. The narrower box must
    # have almost its entire width outside its neighbour; repeated boxes,
    # separate columns, numeric cells and different regions stay separate.
    bands = []
    for unit in sorted(units, key=lambda u: sum(u["bbox"][1::2])):
        box = unit["bbox"]
        if bands:
            ref = bands[-1][0]["bbox"]
            height = min(box[3] - box[1], ref[3] - ref[1])
            if abs((box[1] + box[3]) - (ref[1] + ref[3])) <= 0.5 * height:
                bands[-1].append(unit)
                continue
        bands.append([unit])
    rows = []
    joined = False
    for band in bands:
        seq = []
        for unit in sorted(band, key=lambda u: u["bbox"][0]):
            if seq:
                a, b = seq[-1]["bbox"], unit["bbox"]
                height = min(a[3] - a[1], b[3] - b[1])
                gap = b[0] - a[2]
                if not (max(a[3] - a[1], b[3] - b[1]) <= 1.3 * height and
                        -min(0.8 * height, 0.06 * min(a[2] - a[0], b[2] - b[0])) <= gap <= 0.4 * height
                        and all(len(re.findall(r"[\u3400-\u9fff]", u["text"])) >= 4 for u in (seq[-1], unit))):
                    rows.append({"bbox": _bbox_union([u["bbox"] for u in seq]), "units": seq})
                    seq = []
                else:
                    joined = True
            seq.append(unit)
        rows.append({"bbox": _bbox_union([u["bbox"] for u in seq]), "units": seq})
    if not joined:
        return
    successors = _ocr_column_successors(rows)
    for head in set(range(len(rows))) - set(successors.values()):
        flow = []
        has_split = False
        while head is not None:
            fragments = rows[head]["units"]
            successor = successors.get(head)
            if len(fragments) > 1:
                following = rows[successor] if successor is not None else None
                if (not following or len(following["units"]) != 1
                        or len(re.findall(r"[\u3400-\u9fff]", following["units"][0]["text"])) < 12
                        or abs(following["bbox"][2] - rows[head]["bbox"][2]) > 0.04
                        or following["bbox"][0] > fragments[0]["bbox"][0] + 0.04):
                    if has_split:
                        yield flow
                    flow, has_split = [], False
                    head = successor
                    continue
                has_split = True
            flow.extend(fragments)
            head = successor
        if has_split:
            yield flow


def _indexed_text(chain):
    text = []
    offsets = []
    for index, unit in enumerate(chain):
        if index:
            text.append("\n")
            offsets.append(None)
        for offset, char in enumerate(unit["text"].translate(_STYLE)):
            text.append(char)
            offsets.append((index, offset))
    raw = "".join(text)
    parts, retained = [], []
    cursor = 0
    for whitespace in _WHITESPACE.finditer(raw):
        start, end = whitespace.span()
        parts.append(raw[cursor:start])
        retained.extend(offsets[cursor:start])
        if start and end < len(raw) and _numeric_neighbors(raw[start - 1], raw[end]):
            parts.append(" ")
            retained.append(offsets[start])
        cursor = end
    parts.append(raw[cursor:])
    retained.extend(offsets[cursor:])
    return "".join(parts), retained


def _numeric_neighbors(left, right):
    return (
        left.isdigit() and (right.isdigit() or right in _NUMERIC_MARKS)
        or right.isdigit() and left in _NUMERIC_MARKS
    )


def _quote_index(page):
    for is_ocr, chain in _quote_chains(page):
        text, offsets = _indexed_text(chain)
        yield is_ocr, chain, text, offsets


def bind_unique_cached_view_quote(quote: str, page: dict, *, minimum_length: int = 12) -> dict | None:
    """Return a unique contiguous same-page span with original source IDs and boxes."""
    needle = _normalize(quote)
    if len(needle) < minimum_length:
        return None
    matches = {}
    try:
        index = page.quote_index if isinstance(page, _CachedPage) else _quote_index(page)
        for is_ocr, chain, text, offsets in index:
            start = text.find(needle)
            while start >= 0:
                first = offsets[start]
                end = start + len(needle)
                last = offsets[end - 1]
                numeric_fragment = (
                    start > 0 and needle[0].isdigit() and _numeric_neighbors(text[start - 1], needle[0])
                    or end < len(text) and needle[-1].isdigit() and _numeric_neighbors(needle[-1], text[end])
                )
                if first is not None and last is not None and not numeric_fragment:
                    i, left = first
                    j, right = last
                    hit = chain[i:j + 1]
                    ids = [unit["ocr_id" if is_ocr else "id"] for unit in hit]
                    boxes = [unit["bbox"] for unit in hit]
                    key = (is_ocr, tuple(ids), tuple(map(tuple, boxes)), left, right)
                    if key not in matches:
                        originals = [unit["text"] for unit in hit]
                        if i == j:
                            verbatim = originals[0][left:right + 1]
                        else:
                            verbatim = "\n".join([originals[0][left:], *originals[1:-1], originals[-1][:right + 1]])
                        if is_ocr:
                            kind = "ocr_line" if i == j else "ocr_column_lines"
                        else:
                            kind = "native_block" if i == j else "native_multi_blocks"
                        matches[key] = {
                            "source_kind": kind, "page_number": page["page_number"],
                            "block_ids": ids, "bboxes": boxes, "matched_text": "\n".join(originals),
                            "verbatim_quote": verbatim,
                            **({"cached_source": page["cached_source"]} if "cached_source" in page else {}),
                            **({"bbox_union": _bbox_union(boxes)} if i != j else {}),
                        }
                    if len(matches) > 1:
                        return None
                start = text.find(needle, start + 1)
    except (TypeError, AttributeError, ValueError, KeyError, IndexError):
        return None
    return next(iter(matches.values()), None)
