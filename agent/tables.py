"""Conservative native and OCR table structure; all cell coordinates retain source page."""
from bisect import bisect_right
from collections import Counter
import re

def _metadata(rows):
    if not rows:
        return [], None
    first = [str(c.get('text') or '').strip() for c in rows[0]]
    header = [0] if any(first) and not all(re.fullmatch(r'[-+\d.,%]+', x or '0') for x in first) else []
    units = []
    for row in rows[:2]:
        for c in row:
            text = str(c.get('text') or '')
            if re.search(r'单位\s*[:：]|\([^)]*(?:元|吨|桶|%)[^)]*\)|（[^）]*(?:元|吨|桶|%)[^）]*）', text):
                units.append({'text': text, 'page_number': c['page_number'], 'bbox': c['bbox']})
    return header, units or None

def extract(page, number, bbox):
    found = []
    try:
        try:
            tf = page.find_tables(use_layout=False)
        except TypeError:
            tf = page.find_tables()
        for i, table in enumerate(tf.tables):
            rows = []
            for row, cells in zip(table.extract(), table.rows):
                rows.append([{'text': value, 'bbox': bbox(rect, page) if rect else None, 'page_number': number, 'row': len(rows), 'column': j} for j, (value, rect) in enumerate(zip(row, cells.cells))])
            headers, units = _metadata(rows)
            found.append({'id': f'p{number}-table{i}', 'bbox': bbox(table.bbox, page), 'rows': rows, 'header_rows': headers, 'unit_evidence': units, 'footnotes': [], 'status': 'review_required', 'method': 'pymupdf_find_tables', 'continuation': 'unresolved', 'topic': None})
    except (AttributeError, ValueError, RuntimeError):
        return [], 'failed'
    return found, 'candidates_only'

def _in_box(line, bbox):
    x0, y0, x1, y1 = line['bbox']
    return bbox[0] <= x0 < x1 <= bbox[2] and bbox[1] <= y0 < y1 <= bbox[3]


def _line_center(line):
    return (line['bbox'][1] + line['bbox'][3]) / 2


def _row_bands(lines, rules=()):
    bands = []
    for line in sorted(lines, key=lambda l: (_line_center(l), l['bbox'][0])):
        center = _line_center(line)
        height = line['bbox'][3] - line['bbox'][1]
        interval = bisect_right(rules, center)
        if not bands or interval != bands[-1][2] or abs(center-bands[-1][0]) > max(height, bands[-1][1])*.6:
            bands.append((center, height, interval, []))
        bands[-1][3].append(line)
    return bands


def _line_bounds(lines):
    boxes = [line['bbox'] for line in lines]
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def aligned_ocr_zones(lines, table_bbox, min_rows=3):
    """Find bounded runs of nearby multi-cell rows for borderless reconstruction."""
    selected = [line for line in lines if _in_box(line, table_bbox) and not line.get('overlaps_native')]
    runs = []
    for band in _row_bands(selected):
        if not runs or band[0] - runs[-1][-1][0] > max(.06, 4 * max(band[1], runs[-1][-1][1])):
            runs.append([])
        runs[-1].append(band)
    for run in runs:
        anchors = [i for i, band in enumerate(run) if len(band[3]) >= 2]
        if len(anchors) >= min_rows:
            yield _line_bounds([line for band in run[anchors[0]:anchors[-1]+1] for line in band[3]])


def _column_positions(line):
    left, _, right, _ = line['bbox']
    return left, (left+right)/2, right


def _column_distance(a, b):
    return min(abs(x-y) for x, y in zip(a, b))


def _column_match(position, anchors, tolerance):
    distances = [_column_distance(anchor, position) for anchor in anchors]
    col = min(range(len(anchors)), key=distances.__getitem__)
    separation = min(abs(anchor[1]-anchors[col][1]) for j, anchor in enumerate(anchors) if col != j)
    return col if distances[col] <= min(tolerance, separation*.48) else None


def _extend_anchors(bands, anchors):
    # A column can be absent from the seed row. Require repeated positions
    # in different rows before adding a column from the unmatched lines.
    clusters = []
    for i, band in enumerate(bands):
        for line in band[3]:
            position = _column_positions(line)
            if _column_match(position, anchors, .10) is not None:
                continue
            for anchor, rows in clusters:
                if _column_distance(anchor, position) <= .035:
                    rows.add(i)
                    break
            else:
                clusters.append((position, {i}))
    extra = [position for position, rows in clusters if len(rows) >= 2]
    return sorted(anchors + extra, key=lambda anchor: anchor[1])


def _assign_columns(band, anchors, tolerance):
    cells = {}
    for line in band[3]:
        col = _column_match(_column_positions(line), anchors, tolerance)
        if col is None:
            return None
        if col in cells:
            previous = cells[col][-1]['bbox']
            current = line['bbox']
            overlap = min(previous[3], current[3]) - max(previous[1], current[1])
            if overlap > .25 * min(previous[3]-previous[1], current[3]-current[1]):
                return None
            cells[col].append(line)
            continue
        cells[col] = [line]
    return cells


def _wrapped_band_target(index, bands, assigned, has_rules):
    center, height, interval, _ = bands[index]
    col, lines = next(iter(assigned[index].items()))
    if re.fullmatch(r'[+\-−.,%\d\s]+', lines[0]['text'].strip()):
        return None
    neighbors = []
    for i in (index-1, index+1):
        if not 0 <= i < len(bands) or col not in assigned[i]:
            continue
        other_center, other_height, other_interval, _ = bands[i]
        distance = abs(center - other_center)
        wrap_spacing = 2.5 if has_rules and interval == 1 else 1.75
        if interval == other_interval and distance <= max(height, other_height)*wrap_spacing:
            neighbors.append((distance, i))
    if len(neighbors) == 2 and max(n[0] for n in neighbors) < 1.4 * min(n[0] for n in neighbors):
        return None
    if neighbors:
        _, target = min(neighbors)
        # Prefer a nearby main row. A run of single-cell rows may continue a
        # wrapped cell within the same ruled band.
        if len(assigned[target]) >= 2 or has_rules:
            return target
    return None


def from_ocr(lines, page_number, table_bbox, table_id, h_ys=None):
    """Align OCR lines to candidate cells while retaining every contributing source box and ID."""
    result = {'id': table_id, 'bbox': table_bbox, 'rows': [], 'header_rows': [],
              'unit_evidence': None, 'footnotes': [], 'method': 'ocr_alignment',
              'status': 'review_required', 'topic': None, 'continuation': 'unresolved'}
    selected = [line for line in lines if _in_box(line, table_bbox) and not line.get('overlaps_native')]
    rules = sorted(set(h_ys or []))
    bands = _row_bands(selected, rules)
    if sum(len(band[3]) >= 2 for band in bands) < 2:
        return {**result, 'error': 'irregular or insufficient cells'}

    seed = max(bands, key=lambda band: len(band[3]))[3]
    anchors = sorted((_column_positions(line) for line in seed), key=lambda anchor: anchor[1])
    if len(rules) >= 3 or sum(len(band[3]) >= 2 for band in bands) >= 3:
        anchors = _extend_anchors(bands, anchors)
    # Confirm the wider tolerance against repeated aligned rows before accepting it.
    assigned = [_assign_columns(band, anchors, .10) for band in bands]
    repeated = sum(cells is not None and len(cells) >= 2 for cells in assigned)
    relaxed = len(rules) >= 3 or repeated >= 3
    if not relaxed:
        assigned = [_assign_columns(band, anchors, .08) for band in bands]
    if any(cells is None for cells in assigned):
        return {**result, 'error': 'column alignment uncertain'}
    repeated_columns = Counter(col for cells in assigned for col in cells)
    if sum(len(cells) >= 2 for cells in assigned) < 2 or sum(n >= 2 for n in repeated_columns.values()) < 2:
        return {**result, 'error': 'irregular or insufficient cells'}
    if not rules:
        prose = [sum(len(re.findall(r'[\u4e00-\u9fff]', line['text'])) >= 20 or len(line['text'].split()) >= 8
                     for line in lines) for cells in assigned if len(cells) >= 2 for lines in cells.values()]
        if sum(prose) >= len(prose)*.75:
            return {**result, 'error': 'aligned prose'}

    if relaxed:
        for i, cells in enumerate(assigned):
            if len(cells) != 1:
                continue
            target = _wrapped_band_target(i, bands, assigned, bool(rules))
            if target is not None:
                col, lines = next(iter(cells.items()))
                assigned[target][col].extend(lines)
                cells.clear()

    rows = result['rows']
    for source_cells in filter(None, assigned):
        row = []
        for col in range(len(anchors)):
            cell_lines = sorted(source_cells.get(col, []), key=_line_center)
            confidences = [line['confidence'] for line in cell_lines if line.get('confidence') is not None]
            cell = {'text': ' '.join(line['text'] for line in cell_lines),
                    'bbox': _line_bounds(cell_lines) if cell_lines else None,
                    'page_number': page_number, 'row': len(rows), 'column': col,
                    'ocr_line_ids': [line['id'] for line in cell_lines if 'id' in line]}
            if confidences:
                cell['confidence'] = min(confidences)
            row.append(cell)
        rows.append(row)
    headers, units = _metadata(rows)
    if headers and len(rows) > 1 and 0 < sum(bool(c['text']) for c in rows[1]) < len(anchors) and not any(re.search(r'\d', c['text']) for c in rows[1]):
        headers.append(1)
    result.update(header_rows=headers, unit_evidence=units)
    return result


def join_continuation(first, second):
    """Join only explicit, identical reviewed topic/unit and column headers."""
    def headers(t):
        indices=t.get('header_rows') or []
        return tuple(tuple((c.get('text') or '').strip() for c in t['rows'][i]) for i in indices)
    def unit(t):
        return tuple(e['text'].strip() for e in (t.get('unit_evidence') or []))
    a,b=first.get('rows',[]),second.get('rows',[])
    if not a or not b or not first.get('topic') or first.get('topic') != second.get('topic') or not headers(first) or headers(first)!=headers(second) or not unit(first) or unit(first)!=unit(second) or any(len(r)!=len(a[0]) for r in a+b):
        return {'status':'review_required','reason':'column, header, unit, or topic missing or mismatched','tables':[first['id'],second['id']]}
    skip=set(second['header_rows'])
    return {'status':'joined_candidate','tables':[first['id'],second['id']],'rows':a+[r for i,r in enumerate(b) if i not in skip], 'topic':first['topic'], 'unit_evidence':first['unit_evidence']+second['unit_evidence']}


def from_grid(grid, lines, page_number, table_id):
    """Assign OCR lines to detected ruled cells by center; retain source line IDs."""
    xs,ys=grid['xs'],grid['ys']
    cells = {}
    for line in lines:
        if line.get('overlaps_native'):
            continue
        x0, y0, x1, y1 = line['bbox']
        col = bisect_right(xs, (x0+x1)/2) - 1
        row = bisect_right(ys, (y0+y1)/2) - 1
        if 0 <= col < len(xs)-1 and 0 <= row < len(ys)-1:
            cells.setdefault((row, col), []).append(line)
    rows=[]
    for i,(top,bottom) in enumerate(zip(ys,ys[1:])):
        row=[]
        for j,(left,right) in enumerate(zip(xs,xs[1:])):
            matching = sorted(cells.get((i, j), []), key=lambda l: (l['bbox'][1], l['bbox'][0]))
            row.append({'text':' '.join(l['text'] for l in matching), 'bbox':[left,top,right,bottom], 'page_number':page_number, 'row':i, 'column':j, 'ocr_line_ids':[l['id'] for l in matching], 'confidence':min((l['confidence'] for l in matching),default=None)})
        rows.append(row)
    headers,units=_metadata(rows)
    return {'id':table_id,'bbox':grid['bbox'],'rows':rows,'header_rows':headers,'unit_evidence':units,'footnotes':[],'method':'ocr_ruled_grid','status':'review_required','topic':None,'continuation':'unresolved'}


def detect_corrupted_table(table) -> str | None:
    """Detect when PyMuPDF table extraction lost label columns, merged side-by-side tables, or broke decimals."""
    rows = table.get("rows", [])
    if len(rows) < 2 or not rows[0]:
        return "empty_or_too_small"
    ncols = len(rows[0])
    if any(len(row) != ncols for row in rows):
        return "irregular_column_count"
    if sum(any((cell.get("text") or "").strip() for cell in row) for row in rows) < 2:
        return "empty_or_too_small"
    # 1) Check wrapped/spaced decimal artifacts or multi-value stacked cells (e.g. "3046\n3082\n3045" inside one grid cell)
    wrapped = 0
    stacked_multi_val = 0
    numeric_cells = 0
    for row in rows:
        for cell in row:
            txt = (cell.get("text") or "").strip() if isinstance(cell, dict) else ""
            if re.search(r"\d", txt):
                numeric_cells += 1
                if re.search(r"\n\s*[.\-+]|[.\-+]\s*\n|\d\s+\.\s*\d|\d\s+\.\s*$", txt):
                    wrapped += 1
                num_lines = [ln.strip() for ln in txt.splitlines() if re.search(r"\d", ln)]
                if len(num_lines) >= 2:
                    stacked_multi_val += 1
    if numeric_cells >= 4 and wrapped / numeric_cells > 0.15:
        return "wrapped_decimal_artifacts"
    if stacked_multi_val >= 2:
        return "multi_value_stacked_cells"

    # 2) Check if leading columns are mostly empty (vector-outlined Chinese row labels missing from text)
    if ncols >= 3:
        col0_nonempty = sum(1 for r in rows if (r[0].get("text") or "").strip())
        if col0_nonempty <= max(1, len(rows) // 4):
            return "missing_leading_label_column"

    # 3) Check for merged side-by-side tables (an interior column completely empty across data rows while cols on both sides have numbers)
    if ncols >= 6:
        for c in range(1, ncols - 1):
            col_nonempty = sum(1 for r in rows if c < len(r) and (r[c].get("text") or "").strip())
            if col_nonempty == 0:
                left_nums = sum(1 for r in rows for j in range(c) if j < len(r) and re.search(r"\d", r[j].get("text") or ""))
                right_nums = sum(1 for r in rows for j in range(c + 1, ncols) if j < len(r) and re.search(r"\d", r[j].get("text") or ""))
                if left_nums >= 3 and right_nums >= 3:
                    return "merged_side_by_side_tables"
    return None
