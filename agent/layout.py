"""Layout candidates, reading order and visual OCR classification."""
import re

from .tables import aligned_ocr_zones, detect_corrupted_table, from_ocr


def regions(page, blocks, bbox):
    result = [{'id': f'text-{i}', 'kind': 'text', 'bbox': b['bbox'], 'method': 'native_block', 'status': 'candidate'} for i,b in enumerate(blocks) if b['bbox'][0] < b['bbox'][2] and b['bbox'][1] < b['bbox'][3]]
    for image in page.get_images(full=True):
        for rect in page.get_image_rects(image[0]):
            box = bbox(rect, page)
            if box[0] < box[2] and box[1] < box[3]:
                result.append({'id': f'image-{len(result)}', 'kind': 'image_or_chart', 'bbox': box, 'method': 'embedded_image', 'status': 'candidate'})
    # Drawing clusters are visual candidates, not a complete chart detector.
    try:
        for rect in page.cluster_drawings():
            box = bbox(rect, page)
            if box[0] < box[2] and box[1] < box[3] and (box[2]-box[0])*(box[3]-box[1]) >= .01:
                result.append({'id': f'drawing-{len(result)}', 'kind': 'visual_candidate', 'bbox': box, 'method': 'vector_cluster', 'status': 'candidate'})
    except (AttributeError, ValueError):
        pass
    result.append({'id': 'whole-page', 'kind': 'uncovered_possible', 'bbox': [0,0,1,1], 'method': 'full_page_fallback', 'status': 'review_required'})
    return result


def box_area(box):
    return max(0, box[2]-box[0]) * max(0, box[3]-box[1])


def intersection_area(a, b):
    return box_area([max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])])


def union_box(boxes):
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]


def sort_reading_order(items, bbox_key='bbox'):
    """Recursively cut along clear gutters, then read overlapping rows left to right."""
    def box(item):
        return item[bbox_key]

    def cuts(group, axis):
        ordered = sorted(group, key=lambda item: box(item)[axis])
        edge = box(ordered[0])[axis+2]
        for i in range(1, len(ordered)):
            bounds = box(ordered[i])
            if bounds[axis] > edge:
                yield bounds[axis] - edge, i, ordered
            edge = max(edge, bounds[axis+2])

    def column_gutter(left, right):
        a, b = union_box([box(item) for item in left]), union_box([box(item) for item in right])
        height = min(a[3]-a[1], b[3]-b[1])
        overlap = min(a[3], b[3]) - max(a[1], b[1])
        return overlap >= height*.20 and all(len(group) >= 2 or bounds[3]-bounds[1] >= .09
                                              for group, bounds in ((left, a), (right, b)))

    def vertical_cut(group):
        for gap, i, ordered in sorted(cuts(group, 0), key=lambda cut: -cut[0]):
            if gap >= .02 and column_gutter(ordered[:i], ordered[i:]):
                return i, ordered
        return None

    def horizontal_cut(group):
        gaps = [cut for cut in cuts(group, 1) if cut[0] >= .004]
        if not gaps:
            return None
        bounds = union_box([box(item) for item in group])
        width = bounds[2] - bounds[0]
        wide = {id(item) for item in group if box(item)[2] - box(item)[0] >= width*.65}
        narrow = [item for item in group if id(item) not in wide]
        if wide and len(narrow) > 1 and vertical_cut(narrow):
            # Separate spanning headings and footers before cutting across columns.
            edges = [cut for cut in gaps if id(cut[2][cut[1]-1]) in wide or id(cut[2][cut[1]]) in wide]
            gaps = edges or gaps
        _, i, ordered = max(gaps, key=lambda cut: (cut[0], -abs(cut[1] - len(group)/2)))
        return i, ordered

    def rows_in_order(group):
        rows = []
        for item in sorted(group, key=lambda item: (box(item)[1], box(item)[0])):
            current = box(item)
            if rows:
                first = box(rows[-1][0])
                overlap = min(first[3], current[3]) - max(first[1], current[1])
                if overlap >= .4 * min(first[3]-first[1], current[3]-current[1]):
                    rows[-1].append(item)
                    continue
            rows.append([item])
        return [item for row in rows for item in sorted(row, key=lambda item: box(item)[0])]

    ordered = []
    pending = [list(items)]
    while pending:
        group = pending.pop()
        cut = (vertical_cut(group) or horizontal_cut(group)) if len(group) > 1 else None
        if cut:
            i, sorted_group = cut
            pending.extend((sorted_group[i:], sorted_group[:i]))
        else:
            ordered.extend(rows_in_order(group))
    return ordered


def is_header_footer_logo(bbox):
    if not bbox or len(bbox) != 4:
        return False
    area = box_area(bbox)
    in_header_or_footer = bbox[3] <= .12 or bbox[1] >= .89
    return area < .01 or (in_header_or_footer and area < .04 and bbox[2]-bbox[0] < .38)


def visual_ocr_rois(page_regions, blocks, tables):
    """Select, deduplicate and pad substantive visual regions on native pages."""
    clean_tables = [t['bbox'] for t in tables if t.get('bbox') and not t.get('error')
                    and not t.get('method', '').startswith('ocr_') and not detect_corrupted_table(t)]
    padded = []
    for region in page_regions:
        bounds = region['bbox']
        area = box_area(bounds)
        if region['kind'] not in {'image_or_chart', 'visual_candidate'} or area < .015 or is_header_footer_logo(bounds):
            continue
        if any(intersection_area(bounds, table) >= .85 * area for table in clean_tables):
            continue
        x0, y0, x1, y1 = bounds
        padded.append([max(0, x0-.01), max(0, y0-.01), min(1, x1+.01), min(1, y1+.01)])
    merged = []
    for box in padded:
        while overlapping := [b for b in merged if intersection_area(b, box) > 0]:
            box = union_box([box] + overlapping)
            merged = [b for b in merged if b not in overlapping]
        merged.append(box)
    if sum(map(box_area, merged)) > .70:
        return [union_box(merged)]
    return sorted(merged, key=lambda box: (box[1], box[0]))


_AXIS_NUMBER = re.compile(r'[+\-−－＋]?(?:\d+(?:[,，]\d{3})*(?:[.．]\d+)?|[.．]\d+)[%％]?')
_CHART_MARKER = re.compile(r'^\s*(?:图\s*\d+|数据来源)')


def _axis_ticks(roi, lines, minimum, marked):
    x0, y0, x1, y1 = roi
    width, height = x1-x0, y1-y0
    numeric = [(i, line['bbox']) for i, line in enumerate(lines)
               if len(line['text'].strip()) <= 14 and _AXIS_NUMBER.fullmatch(line['text'].strip())]
    ticks = set()
    near_left = lambda b: b[0] <= x0+width*.24
    near_right = lambda b: b[2] >= x1-width*.24
    for alignment, progression, tolerance, distance, eligible in (
        (0, 1, width*.045, height*.08, near_left),
        (2, 1, width*.045, height*.08, near_left),
        (0, 1, width*.045, height*.08, near_right),
        (2, 1, width*.045, height*.08, near_right),
        (3, 0, height*.05, width*.10, lambda b: b[1] >= y1-height*.24),
    ):
        edge = [(i, b) for i, b in numeric if eligible(b)]
        for _, anchor in edge:
            aligned = [(i, b[progression]) for i, b in edge if abs(b[alignment]-anchor[alignment]) <= tolerance]
            if len(aligned) >= minimum and max(v for _, v in aligned)-min(v for _, v in aligned) >= distance:
                ticks.update(i for i, _ in aligned)
    if marked and not ticks and len(numeric) == 1:
        i, b = numeric[0]
        if b[0] <= x0+width*.15 or b[2] >= x1-width*.15 or b[1] >= y1-height*.15:
            ticks.add(i)
    return ticks


def classify_ocr_roi(roi_bbox, roi_lines, grids_in_roi, h_tables_in_roi):
    """Classify a visual crop and annotate its lines with chart tick provenance."""
    selected = [line for line in roi_lines if not line.get('overlaps_native')]
    kind = 'text_callout'
    ticks = set()
    zones = [roi_bbox, *aligned_ocr_zones(selected, roi_bbox, min_rows=2)] if not (grids_in_roi or h_tables_in_roi) else []
    if grids_in_roi or h_tables_in_roi or any(from_ocr(selected, 0, zone, '')['rows'] for zone in zones):
        kind = 'raster_table'
    else:
        marked = any(_CHART_MARKER.search(line['text']) for line in selected)
        prose = sum(len(re.findall(r'[\u4e00-\u9fff]', line['text'])) >= 20
                    and not _CHART_MARKER.search(line['text']) for line in selected)
        if prose < 2:
            ticks = _axis_ticks(roi_bbox, selected, 2 if marked else 3, marked)
        if ticks:
            kind = 'chart_panel'

    tick_lines = {id(selected[i]) for i in ticks}
    for line in roi_lines:
        line['roi_kind'] = kind
        line['is_axis_tick'] = id(line) in tick_lines
    return kind
