"""Isolated OCR worker with a JSON-lines request and response protocol."""
import json
import os
import sys

_INTRA_THREADS = max(1, int(os.environ.get('OCR_INTRA_OP_THREADS', '2')))
for _var, _val in (
    ('OMP_NUM_THREADS', str(_INTRA_THREADS)),
    ('MKL_NUM_THREADS', str(_INTRA_THREADS)),
    ('OPENBLAS_NUM_THREADS', '1'),
    ('VECLIB_MAXIMUM_THREADS', '1'),
    ('NUMEXPR_NUM_THREADS', '1'),
    ('OMP_WAIT_POLICY', 'PASSIVE'),
):
    os.environ.setdefault(_var, _val)

import cv2
import numpy as np
from PIL import Image
from rapidocr_onnxruntime import RapidOCR

from grid_ocr import detect_tables


def _detect_crop(crop, left, top, width, height):
    grids, h_tables = detect_tables(cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY))
    crop_h, crop_w = crop.shape[:2]

    def x(value):
        return (left + value * crop_w) / width

    def y(value):
        return (top + value * crop_h) / height

    for table in grids + h_tables:
        x0, y0, x1, y1 = table['bbox']
        table['bbox'] = [x(x0), y(y0), x(x1), y(y1)]
        table['ys'] = [y(value) for value in table['ys']]
        if 'xs' in table:
            table['xs'] = [x(value) for value in table['xs']]
    return grids, h_tables


def _poly_bounds(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def _dedup_seam_lines(items):
    """Deduplicate OCR lines that fell inside an overlapping horizontal tile seam."""
    kept = []
    for item in items:
        bx0, by0, bx1, by1 = _poly_bounds(item[0])
        bw, bh = max(1.0, bx1 - bx0), max(1.0, by1 - by0)
        dup_idx = None
        for idx, prev in enumerate(kept):
            px0, py0, px1, py1 = _poly_bounds(prev[0])
            pw, ph = max(1.0, px1 - px0), max(1.0, py1 - py0)
            y_ov = min(by1, py1) - max(by0, py0)
            x_ov = min(bx1, px1) - max(bx0, px0)
            if y_ov >= 0.55 * min(bh, ph) and x_ov >= 0.5 * min(bw, pw):
                dup_idx = idx
                break
        if dup_idx is None:
            kept.append(item)
        else:
            prev = kept[dup_idx]
            if (len(item[1]), float(item[2])) > (len(prev[1]), float(prev[2])):
                kept[dup_idx] = item
    return kept


def recognize(engine, request):
    path = request['path']
    region = request.get('region')
    if region is None:
        with Image.open(path) as image:
            width, height = image.size
            if height > max(int(2.6 * width), 4200):
                rgb = np.array(image.convert('RGB'))
            else:
                rgb = None
        if rgb is None:
            result, _ = engine(path)
            grids, h_tables = detect_tables(path)
        else:
            tile_h = min(max(int(width * 1.8), 2800), 4200)
            overlap = min(240, tile_h // 10)
            step = max(1, tile_h - overlap)
            raw_lines, grids, h_tables = [], [], []
            top = 0
            while top < height:
                bottom = min(height, top + tile_h)
                if height - bottom < overlap and bottom < height:
                    bottom = height
                strip = rgb[top:bottom, :, :]
                sub_res, _ = engine(strip)
                for item in sub_res or []:
                    shifted = [[point[0], point[1] + top] for point in item[0]]
                    raw_lines.append([shifted, item[1], item[2]])
                g_sub, h_sub = _detect_crop(strip, 0, top, width, height)
                grids.extend(g_sub)
                h_tables.extend(h_sub)
                if bottom >= height:
                    break
                top += step
            result = _dedup_seam_lines(raw_lines)
    else:
        with Image.open(path) as image:
            width, height = image.size
            x0, y0, x1, y1 = region
            left, top = int(x0 * width), int(y0 * height)
            right = max(left+1, int(x1 * width))
            bottom = max(top+1, int(y1 * height))
            crop = np.array(image.convert('RGB').crop((left, top, right, bottom)))
        result, _ = engine(crop)
        for item in result or []:
            item[0] = [[point[0] + left, point[1] + top] for point in item[0]]
        grids, h_tables = _detect_crop(crop, left, top, width, height)
    return {'lines': result or [], 'grids': grids, 'h_tables': h_tables}


if __name__ == '__main__':
    cv2.setNumThreads(1)
    engine = RapidOCR(intra_op_num_threads=_INTRA_THREADS, inter_op_num_threads=1,
                      max_side_len=3200, det_max_candidates=2000)
    for line in sys.stdin:
        try:
            response = recognize(engine, json.loads(line))
        except Exception as exc:
            response = {'error': str(exc)}
        print(json.dumps(response, ensure_ascii=False), flush=True)
