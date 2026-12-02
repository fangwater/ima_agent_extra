"""Preserve source bytes, split pages, and prepare native and visual evidence."""
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
import multiprocessing as mp
import os
from pathlib import Path
import re
import sys
from threading import Lock
from weakref import WeakValueDictionary

from PIL import Image
import pymupdf

from .layout import (box_area, classify_ocr_roi, intersection_area, regions,
                     sort_reading_order, visual_ocr_rois)
from .ocr import OCR, _resolve_backend
from .paths import ROOT, local_path, read_json, relative, sanitize_utf8_text, sha256, write_bytes_atomic, write_json
from .tables import aligned_ocr_zones, detect_corrupted_table, extract as extract_tables, from_grid, from_ocr

PARSER_VERSION = 'pymupdf-ocr-layout-4'
MAX_RENDER_PIXELS = 80_000_000
VALID_PREPARE_MODES = ('full', 'text_fast', 'views_fast')
PYMUPDF_LOCK = Lock()
_CACHE_LOCKS = WeakValueDictionary()
_CACHE_LOCKS_GUARD = Lock()
_TEMP_DIR = ROOT / 'tmp'

_VF_BOILERPLATE_HEADING = re.compile(
    r'(?:^|\n)\s*[【\[]?\s*(?:免责声明|免责条款|重要声明|重要提示|重要事项|特别声明|注意事项|分析师声明|作者声明'
    r'|分析师承诺|分析师简介|研究员简介|法律声明|投资评级说明|评级说明|投资评级的说明|版权声明|联系我们|机构销售)\s*[】\]]?\s*(?:[:：]|(?=\s*(?:\n|$)))'
)
_VF_BOILERPLATE_BODY = re.compile(
    r'拥有本报告的版权|未经.{1,20}事先书面许可|准确性及完[整备]性不作任何保证|不承担任何法律责任'
    r'|仅供.{1,20}(?:客户|内部参考)|不构成.{0,12}(?:投资建议|个人推荐|出价或询价)'
    r'|本报告所载的意见、评估及预测|投资者应当自行|版权所有并保留一切权利|不构成给予客户个人咨询建议'
    r'|股票投资评级|行业投资评级|从业资格|投资咨询业务资格'
)
_VF_MARKET_GUARD = re.compile(r'策略建议|操作建议|核心观点|交易策略|逢低做多|逢高做空|区间操作')
_VF_HEADER_NOISE = re.compile(
    r'^(?:每日报告|期货研究报告|.{0,12}(?:研究发展部|研究所)|.*@.*|\d{3,4}-\d{7,8}|.*[|｜].*)$'
    r'|团队\s*\d{3,4}-\d{7,8}|咨询热线|公司地址|从业资格|投资咨询'
)
_VF_TOC_HEADING = re.compile(r'(?:^|\n)\s*(?:内容目录|目\s*录|图表目录|contents)\s*(?:\n|$)', re.I)
_VF_TOC_LINE = re.compile(r'(?:\.{4,}|…{2,}|·{4,})\s*\d+\s*$', re.M)
_VF_VIEW_HEADING = re.compile(
    r'核心观点|策略建议|操作建议|品种观点|观点摘要|观点总结|市场逻辑|近期市场逻辑|核心逻辑|后市展望|行情展望'
    r'|投资建议|策略参考|关注要点|交易思路|展望示意图|板块及观点|多空方向|方向判断|单边\s*[:：]|套利\s*[:：]'
    r'|表\s*\d*\s*[：:][^。\n]{0,28}(?:观点|策略|展望|逻辑|建议|调研|汇总)'
)
_VF_CHART_CAPTION = re.compile(
    r'(?:^|\n)\s*(?:图\s*\d+|图表\s*\d+|figure\s*\d+|资料来源\s*[:：]|数据来源\s*[:：]|source\s*[:：])',
    re.I,
)


def _init_prepare_worker():
    for key in (
        'OMP_NUM_THREADS', 'MKL_NUM_THREADS', 'OPENBLAS_NUM_THREADS',
        'VECLIB_MAXIMUM_THREADS', 'NUMEXPR_NUM_THREADS',
    ):
        os.environ.setdefault(key, '1')


def _can_spawn_workers():
    main_mod = sys.modules.get('__main__')
    if getattr(main_mod, '__spec__', None) is not None:
        return True
    main_file = getattr(main_mod, '__file__', None)
    if main_file is None:
        return True
    return main_file != '<stdin>' and Path(main_file).is_file()


class PreparePool:
    """Process pool for parallel, GIL-free and PYMUPDF_LOCK-free PDF staging."""

    def __init__(self, size=4, max_tasks_per_child=200):
        if size < 1:
            raise ValueError('Prepare pool size must be positive')
        self.size = size
        self.max_tasks_per_child = max_tasks_per_child
        self._guard = Lock()
        self._executor = None

    def __enter__(self):
        return self

    def _get_executor(self):
        with self._guard:
            if self._executor is None:
                self._executor = ProcessPoolExecutor(
                    max_workers=self.size,
                    mp_context=mp.get_context('spawn'),
                    initializer=_init_prepare_worker,
                    max_tasks_per_child=self.max_tasks_per_child,
                )
            return self._executor

    def _reset_executor(self, broken):
        with self._guard:
            if self._executor is broken:
                try:
                    broken.shutdown(wait=False, cancel_futures=True)
                except Exception:
                    pass
                self._executor = None

    def stage_document(self, source, directory, root, dpi, ocr_enabled, prepare_mode, *, in_memory_ocr=False):
        if not _can_spawn_workers():
            return _stage_document_pages(
                Path(source), Path(directory), Path(root), dpi, ocr_enabled, prepare_mode,
                lock=PYMUPDF_LOCK, in_memory_ocr=in_memory_ocr,
            )
        ex = self._get_executor()
        try:
            fut = ex.submit(
                _stage_document_worker,
                str(source), str(directory), str(root), dpi, ocr_enabled, prepare_mode, in_memory_ocr,
            )
            return fut.result()
        except BrokenProcessPool as exc:
            self._reset_executor(ex)
            raise RuntimeError(f'Prepare worker crashed while staging {Path(source).name}: {exc}') from exc

    def crop_regions(self, source, crops):
        if not crops:
            return {}, ''
        if not _can_spawn_workers():
            return _crop_regions_worker(str(source), [(idx, str(p), d, b) for idx, p, d, b in crops])
        ex = self._get_executor()
        try:
            fut = ex.submit(_crop_regions_worker, str(source), [(idx, str(p), d, b) for idx, p, d, b in crops])
            return fut.result()
        except BrokenProcessPool as exc:
            self._reset_executor(ex)
            raise RuntimeError(f'Prepare worker crashed while cropping {Path(source).name}: {exc}') from exc

    def close(self):
        with self._guard:
            ex, self._executor = self._executor, None
        if ex is not None:
            ex.shutdown(wait=True, cancel_futures=False)

    def __exit__(self, *args):
        self.close()


def _bounded_dpi(page, target_dpi, box=None, max_pixels=MAX_RENDER_PIXELS):
    width, height = page.rect.width, page.rect.height
    if box is not None:
        x0, y0, x1, y1 = box
        width, height = max(1.0, (x1 - x0) * width), max(1.0, (y1 - y0) * height)
    sq_in = max((width / 72.0) * (height / 72.0), 1e-6)
    if sq_in * target_dpi * target_dpi <= max_pixels:
        return target_dpi
    return max(36, int((max_pixels / sq_in) ** 0.5))


def _bbox(rect, page):
    rect = pymupdf.Rect(rect) * page.rotation_matrix
    display = page.rect
    return [round(max(0, min(1, rect.x0/display.width)), 6),
            round(max(0, min(1, rect.y0/display.height)), 6),
            round(max(0, min(1, rect.x1/display.width)), 6),
            round(max(0, min(1, rect.y1/display.height)), 6)]


def _pixels(page, dpi, box=None):
    clip = None
    if box is not None:
        width, height = page.rect.width, page.rect.height
        x0, y0, x1, y1 = box
        clip = pymupdf.Rect(x0*width, y0*height, x1*width, y1*height)
    pixmap = page.get_pixmap(dpi=dpi, alpha=False, colorspace=pymupdf.csRGB, clip=clip)
    return (pixmap.width, pixmap.height), pixmap.samples


def _encode_png_with_sha(pixels, dpi):
    size, samples = pixels
    with Image.frombytes('RGB', size, samples) as image, BytesIO() as encoded:
        image.save(encoded, format='PNG', dpi=(dpi, dpi))
        raw = encoded.getvalue()
    return raw, hashlib.sha256(raw).hexdigest(), size


def _save_png_with_sha(path, pixels, dpi, temp_dir=None):
    size, samples = pixels
    with Image.frombytes('RGB', size, samples) as image, BytesIO() as encoded:
        image.save(encoded, format='PNG', dpi=(dpi, dpi))
        with encoded.getbuffer() as buf:
            digest = hashlib.sha256(buf).hexdigest()
            write_bytes_atomic(path, buf, temp_dir=temp_dir or _TEMP_DIR)
        return digest


def _save_png(path, pixels, dpi):
    _save_png_with_sha(path, pixels, dpi)


def _write_bytes_with_sha(path, raw_bytes, temp_dir=None):
    digest = hashlib.sha256(raw_bytes).hexdigest()
    write_bytes_atomic(path, raw_bytes, temp_dir=temp_dir or _TEMP_DIR)
    return digest


def _views_fast_needs_roi_ocr(page, page_count):
    """Keep ROI OCR where raster viewpoint tables/callouts live; skip interior Wind/Mysteel chart grids."""
    text = (page.get('text') or '').strip()
    hd = _VF_BOILERPLATE_HEADING.search(text)
    bd = _VF_BOILERPLATE_BODY.search(text)
    if (hd or bd) and not _VF_MARKET_GUARD.search(text):
        cut = min(m.start() for m in (hd, bd) if m is not None)
        prefix = [ln.strip() for ln in text[:cut].splitlines()
                  if ln.strip() and not _VF_HEADER_NOISE.search(ln.strip())]
        if len(''.join(prefix)) < 30:
            return False
    if _VF_TOC_HEADING.search(text) or len(_VF_TOC_LINE.findall(text)) >= 3:
        return False
    if page['page_number'] <= 3 or page_count <= 6:
        return True
    if _VF_VIEW_HEADING.search(text):
        return True
    blocks = page.get('blocks') or []
    if not _VF_CHART_CAPTION.search(text):
        native_chars = sum(len((b.get('text') or '').strip()) for b in blocks)
        if native_chars < 260 or len(blocks) <= 6:
            return True
    return False


def _page_source(doc, index, dpi, ocr_enabled, *, render_full_png=True, split_page_pdf=True):
    page = doc[index]
    number = index + 1
    text = sanitize_utf8_text(page.get_text('text', sort=True))
    scanned = len(text.strip()) < 50
    effective_dpi = _bounded_dpi(page, max(dpi, 200) if scanned and ocr_enabled else dpi)
    blocks = [{'id': f'p{number}-b{i}', 'bbox': _bbox(b[:4], page), 'text': sanitize_utf8_text(b[4])}
              for i, b in enumerate(page.get_text('blocks', sort=True)) if len(b) > 6 and b[6] == 0]
    page_regions = regions(page, blocks, _bbox)
    tables, table_status = extract_tables(page, number, _bbox)
    page_pdf = None
    if split_page_pdf:
        with pymupdf.open() as single:
            single.insert_pdf(doc, from_page=index, to_page=index)
            page_pdf = single.tobytes()
    need_png = render_full_png or (scanned and ocr_enabled)
    pixels = _pixels(page, effective_dpi) if need_png else None
    data = {'page_number': number, 'width': page.rect.width, 'height': page.rect.height,
            'rotation': page.rotation, 'text': text, 'blocks': blocks,
            'status': 'ocr_required' if scanned else 'native_text', 'regions': page_regions,
            'tables': tables, 'table_detection_status': table_status, 'visual_review_status': 'pending',
            'image_object_count': len(page.get_images()), 'drawing_count': len(page.get_drawings())}
    return data, page_pdf, pixels, effective_dpi


def _crop_page(doc, index, lock, path, dpi, bounds, warnings, temp_dir=None):
    guard = lock if lock is not None else nullcontext()
    with guard:
        page = doc[index]
        eff_dpi = _bounded_dpi(page, dpi, bounds)
        pixels = _pixels(page, eff_dpi, bounds)
        warnings.append(pymupdf.TOOLS.mupdf_warnings(reset=True))
    return _save_png_with_sha(path, pixels, eff_dpi, temp_dir=temp_dir)


def _crop_page_bytes(doc, index, lock, dpi, bounds, warnings):
    guard = lock if lock is not None else nullcontext()
    with guard:
        page = doc[index]
        eff_dpi = _bounded_dpi(page, dpi, bounds)
        pixels = _pixels(page, eff_dpi, bounds)
        warnings.append(pymupdf.TOOLS.mupdf_warnings(reset=True))
    return _encode_png_with_sha(pixels, eff_dpi)


def _remap_ocr(result, roi):
    x0, y0, x1, y1 = roi

    def x(value):
        return x0 + value*(x1-x0)

    def y(value):
        return y0 + value*(y1-y0)

    for item in result['lines'] + result.get('grids', []) + result.get('h_tables', []):
        a, b, c, d = item['bbox']
        item['bbox'] = [x(a), y(b), x(c), y(d)]
        if 'xs' in item:
            item['xs'] = [x(value) for value in item['xs']]
        if 'ys' in item:
            item['ys'] = [y(value) for value in item['ys']]


def _mark_native_overlap(lines, blocks):
    for line in lines:
        box = line['bbox']
        line['overlaps_native'] = any(intersection_area(box, block['bbox']) > .5 * box_area(box)
                                      for block in blocks)


def _mostly_covered(box, candidates):
    return any(intersection_area(box, b) >= .85 * box_area(box) for b in candidates)


def _ocr_tables(page, recognized, bounds, *, scanned=False):
    lines = recognized['lines']
    number = page['page_number']
    tables = page['tables']
    covered = [table['bbox'] for table in tables if not detect_corrupted_table(table)]

    def add(table):
        table['roi_kind'] = 'raster_table'
        tables.append(table)
        covered.append(table['bbox'])

    def next_id():
        return f'p{number}-ocr-table{len(tables)}'

    for grid in recognized.get('grids', []):
        if not _mostly_covered(grid['bbox'], covered):
            table = from_grid(grid, lines, number, next_id())
            cells = [cell for row in table['rows'] for cell in row]
            if sum(bool(cell['text']) for cell in cells) < max(2, len(cells) // 4):
                table['error'] = 'insufficient OCR in ruled cells'
            add(table)
    for zone in recognized.get('h_tables', []):
        if not _mostly_covered(zone['bbox'], covered):
            add(from_ocr(lines, number, zone['bbox'], next_id(), h_ys=zone['ys']))

    # Only consider unclaimed OCR lines for borderless candidates.
    remaining = [line for line in lines
                 if not line.get('overlaps_native') and not _mostly_covered(line['bbox'], covered)]
    before = len(tables)
    for zone in aligned_ocr_zones(remaining, bounds, min_rows=3 if scanned else 2):
        table = from_ocr(remaining, number, zone, next_id())
        if table['rows']:
            add(table)
    if not scanned and len(tables) == before and not recognized.get('grids') and not recognized.get('h_tables'):
        table = from_ocr(remaining, number, bounds, next_id())
        if table['rows']:
            add(table)


def _table_crop_bounds(table, blocks):
    x0, y0, x1, y1 = table['bbox']
    left, top, right, bottom = x0-.012, y0-.02, x1+.012, y1+.02
    for block in blocks:
        a, b, c, d = block['bbox']
        text = block['text'].strip()
        if len(text) > 100 or text.count('\n') > 1 or min(c, x1) <= max(a, x0):
            continue
        if y0-.04 <= d <= y0+.003:
            left, top, right = min(left, a-.005), min(top, b-.005), max(right, c+.005)
        if y1-.003 <= b <= y1+.035:
            left, right, bottom = min(left, a-.005), max(right, c+.005), max(bottom, d+.005)
    return [max(0, left), max(0, top), min(1, right), min(1, bottom)]


def _classify_outside_tables(result, table_boxes, visual_boxes):
    """Keep independently identifiable chart lines out of a merged table crop's text."""
    remaining = [line for line in result['lines'] if not _mostly_covered(line['bbox'], table_boxes)]
    for box in [*visual_boxes, result['bbox']]:
        if not remaining:
            break
        lines = [line for line in remaining if intersection_area(line['bbox'], box) >= .5 * box_area(line['bbox'])]
        if lines:
            classify_ocr_roi(box, lines, [], [])
            used = {line['id'] for line in lines}
            remaining = [line for line in remaining if line['id'] not in used]


def _stage_page_ocr(doc, index, page, image, image_sha, directory, roi_boxes, lock, dpi, warnings,
                    temp_dir=None, *, in_memory_ocr=False, page_png_bytes=None, page_png_size=None):
    scanned = page['status'] == 'ocr_required'
    number = page['page_number']
    if scanned:
        key = ('scanned', number)
        if in_memory_ocr and page_png_bytes is not None:
            return 'scanned', key, [(key, None, image_sha, number, page_png_bytes, page_png_size)]
        return 'scanned', key, [(key, image, image_sha, number, None, None)]
    roi_dpi = max(dpi, 240)
    roi_specs = []
    jobs = []
    for i, bounds in enumerate(roi_boxes):
        roi_id = f'{image.stem}-roi{i}'
        key = ('roi', number, i)
        if in_memory_ocr:
            png_bytes, image_hash, size = _crop_page_bytes(doc, index, lock, roi_dpi, bounds, warnings)
            roi_specs.append((key, roi_id, bounds, None))
            jobs.append((key, None, image_hash, number, png_bytes, size))
        else:
            path = directory / 'regions' / (roi_id + '.png')
            image_hash = _crop_page(doc, index, lock, path, roi_dpi, bounds, warnings, temp_dir=temp_dir)
            roi_specs.append((key, roi_id, bounds, path))
            jobs.append((key, path, image_hash, number, None, None))
    return 'rois', roi_specs, jobs


def _finish_page_ocr(page, image_sha, directory, mode, payload, ocr_results):
    number = page['page_number']
    if mode == 'scanned':
        recognized = ocr_results[payload]
        _mark_native_overlap(recognized['lines'], page['blocks'])
        recognized['lines'] = sort_reading_order(recognized['lines'])
        for i, line in enumerate(recognized['lines']):
            line['id'] = f'p{number}-ocr{i}'
        _ocr_tables(page, recognized, [0, 0, 1, 1], scanned=True)
        recognized['reading_order'] = 'xy_cut'
        return recognized

    visual_boxes = sorted((r['bbox'] for r in page['regions']
                           if r['kind'] in {'image_or_chart', 'visual_candidate'} and box_area(r['bbox']) >= .015),
                          key=box_area)
    parts = []
    for key, roi_id, bounds, path in payload:
        result = ocr_results[key]
        _remap_ocr(result, bounds)
        _mark_native_overlap(result['lines'], page['blocks'])
        result['lines'] = [line for line in result['lines'] if not line['overlaps_native']]
        kind = classify_ocr_roi(bounds, result['lines'], result.get('grids', []), result.get('h_tables', [])) if result['status'] == 'complete' else None
        for line in result['lines']:
            line['roi_id'] = roi_id
        page['regions'].append({'id': roi_id, 'kind': kind or 'visual_candidate', 'bbox': bounds,
                                'method': 'ocr_roi', 'status': 'review_required'})
        result.update(roi_id=roi_id, bbox=bounds, kind=kind)
        parts.append((path, result))

    lines = sort_reading_order([line for _, result in parts for line in result['lines']])
    for i, line in enumerate(lines):
        line['id'] = f'p{number}-ocr{i}'
    for _, result in parts:
        if result['kind'] == 'raster_table':
            start = len(page['tables'])
            _ocr_tables(page, result, result['bbox'])
            table_boxes = [t['bbox'] for t in page['tables'][start:]]
            table_boxes.extend(t['bbox'] for t in result.get('grids', []) + result.get('h_tables', []))
            if table_boxes:
                _classify_outside_tables(result, table_boxes, visual_boxes)

    status = next((result['status'] for _, result in parts if result['status'] != 'complete'), 'complete')
    return {'status': status, 'engine': 'rapidocr_onnxruntime-1.4.4', 'render_sha256': image_sha,
            'reading_order': 'xy_cut', 'lines': lines, 'region': [0, 0, 1, 1],
            'grids': [grid for _, result in parts for grid in result.get('grids', [])],
            'h_tables': [zone for _, result in parts for zone in result.get('h_tables', [])],
            'rois': [{'id': result['roi_id'], 'bbox': result['bbox'], 'kind': result['kind'],
                      'status': result['status'],
                      'image_path': str(path.relative_to(directory)) if path is not None else None,
                      'render_sha256': result['render_sha256'],
                      **({'error': result['error']} if 'error' in result else {})}
                     for path, result in parts]}


def _prepare_page_ocr(doc, index, page, image, image_sha, directory, roi_boxes, ocr, lock, dpi, warnings):
    mode, payload, jobs = _stage_page_ocr(doc, index, page, image, image_sha, directory, roi_boxes, lock, dpi, warnings)
    ocr_results = {key: ocr.recognize(path, image_hash, number) for key, path, image_hash, number, _, _ in jobs}
    return _finish_page_ocr(page, image_sha, directory, mode, payload, ocr_results)


def _page_rolloff_source(doc, index):
    page = doc[index]
    number = index + 1
    text = sanitize_utf8_text(page.get_text('text', sort=True))
    scanned = len(text.strip()) < 50
    blocks = [{'id': f'p{number}-b{i}', 'bbox': _bbox(b[:4], page), 'text': sanitize_utf8_text(b[4])}
              for i, b in enumerate(page.get_text('blocks', sort=True)) if len(b) > 6 and b[6] == 0]
    return {
        'page_number': number, 'width': page.rect.width, 'height': page.rect.height,
        'rotation': page.rotation, 'text': text, 'blocks': blocks,
        'status': 'ocr_required' if scanned else 'native_text', 'regions': [],
        'tables': [], 'table_detection_status': 'skipped_rolloff_tail', 'visual_review_status': 'pending',
        'image_object_count': 0, 'drawing_count': 0,
    }


def _stage_document_pages(source, directory, root, dpi, ocr_enabled, prepare_mode, lock=None, *, in_memory_ocr=False):
    """Extract native text/blocks/regions/tables and write page/ROI assets (lock=None in worker proc)."""
    guard = lock if lock is not None else nullcontext()
    fast_mode = prepare_mode in ('text_fast', 'views_fast')
    use_mem_ocr = bool(in_memory_ocr and fast_mode)
    if fast_mode:
        from .luna_digest_v2_router import (
            _DAILY_MASTHEAD_CUE,
            _extract_header_date_and_masthead,
            _masthead_matches,
            detect_page_products,
        )
    temp_dir = root / 'tmp'
    temp_dir.mkdir(parents=True, exist_ok=True)
    with ExitStack() as stack:
        with guard:
            pymupdf.TOOLS.mupdf_warnings(reset=True)
            doc = pymupdf.open(source)
            stack.callback(_close_doc, doc, lock)
            open_warning = pymupdf.TOOLS.mupdf_warnings(reset=True)
            if doc.needs_pass:
                raise ValueError('Encrypted PDF requires a password; original retained')
            count = doc.page_count

        staged = []
        ocr_jobs = []
        rolloff_check_active = False
        rolloff_d1 = None
        rolloff_tpl1 = ''
        rolloff_p1_prods = set()
        rolloff_p1_needs_ocr = False
        rolloff_pno = None

        for index in range(count):
            page_warnings = []
            probe = None
            if rolloff_pno is None and rolloff_check_active and index >= 1:
                with guard:
                    probe = _page_rolloff_source(doc, index)
                    page_warnings.append(pymupdf.TOOLS.mupdf_warnings(reset=True))
                dp, tplp = _extract_header_date_and_masthead(probe)
                if dp is not None and dp < rolloff_d1 and _masthead_matches(rolloff_tpl1, tplp):
                    pk_prods = set(detect_page_products(probe))
                    if (rolloff_p1_prods and (rolloff_p1_prods & pk_prods)) or (
                        not rolloff_p1_needs_ocr and not rolloff_p1_prods
                    ):
                        rolloff_pno = index + 1
                    rolloff_check_active = False
                elif index >= 8:
                    rolloff_check_active = False

            skipped_rolloff_tail = rolloff_pno is not None and (index + 1) >= rolloff_pno
            if skipped_rolloff_tail:
                if probe is not None:
                    page = probe
                else:
                    with guard:
                        page = _page_rolloff_source(doc, index)
                        page_warnings.append(pymupdf.TOOLS.mupdf_warnings(reset=True))
                page_pdf, pixels, effective_dpi = None, None, dpi
            else:
                with guard:
                    page, page_pdf, pixels, effective_dpi = _page_source(
                        doc, index, dpi, ocr_enabled,
                        render_full_png=not fast_mode,
                        split_page_pdf=not fast_mode,
                    )
                    page_warnings.append(pymupdf.TOOLS.mupdf_warnings(reset=True))

            number = page['page_number']
            image = directory / 'pages' / f'page-{number:04d}.png'
            page['blocks'] = sort_reading_order(page['blocks'])
            text_path = image.with_suffix('.txt')
            page_pdf_path = image.with_suffix('.pdf')
            layout_path = image.with_suffix('.json')

            assets = []
            page_png_bytes = None
            page_png_size = None
            if pixels is not None:
                if use_mem_ocr:
                    page_png_bytes, image_sha, page_png_size = _encode_png_with_sha(pixels, effective_dpi)
                    image_rel = None
                else:
                    image_sha = _save_png_with_sha(image, pixels, effective_dpi, temp_dir=temp_dir)
                    image_rel = relative(image, root)
                    assets.append({'path': image_rel, 'sha256': image_sha, 'kind': 'page_image'})
            else:
                image_sha = None
                image_rel = None

            text_sha = _write_bytes_with_sha(text_path, page['text'].encode(), temp_dir=temp_dir)
            assets.append({'path': relative(text_path, root), 'sha256': text_sha, 'kind': 'native_text'})

            if page_pdf is not None:
                pdf_sha = _write_bytes_with_sha(page_pdf_path, page_pdf, temp_dir=temp_dir)
                page_pdf_rel = relative(page_pdf_path, root)
                assets.append({'path': page_pdf_rel, 'sha256': pdf_sha, 'kind': 'page_pdf'})
            else:
                page_pdf_rel = None

            layout_bytes = (json.dumps(
                {'page_number': number, 'blocks': page['blocks'], 'coordinate_space': 'display_normalized_top_left'},
                ensure_ascii=False, indent=2, sort_keys=True,
            ) + '\n').encode('utf-8')
            layout_sha = _write_bytes_with_sha(layout_path, layout_bytes, temp_dir=temp_dir)
            assets.append({'path': relative(layout_path, root), 'sha256': layout_sha, 'kind': 'layout'})

            if skipped_rolloff_tail:
                needs_ocr = False
                skipped_views_fast = False
                ocr_spec = None
            else:
                scanned = page['status'] == 'ocr_required'
                rois = [] if scanned else visual_ocr_rois(page['regions'], page['blocks'], page['tables'])
                skipped_views_fast = False
                if prepare_mode == 'views_fast' and not scanned and rois and not _views_fast_needs_roi_ocr(page, count):
                    rois = []
                    skipped_views_fast = True

                needs_ocr = scanned or bool(rois)
                ocr_spec = None
                if ocr_enabled and needs_ocr:
                    mode, payload, jobs = _stage_page_ocr(
                        doc, index, page, image, image_sha, directory, rois, lock, dpi, page_warnings,
                        temp_dir=temp_dir, in_memory_ocr=use_mem_ocr,
                        page_png_bytes=page_png_bytes, page_png_size=page_png_size,
                    )
                    ocr_spec = (mode, payload)
                    ocr_jobs.extend(jobs)

                if fast_mode and index == 0 and count >= 2:
                    d1, tpl1 = _extract_header_date_and_masthead(page)
                    if d1 is not None and tpl1 and _DAILY_MASTHEAD_CUE.search(tpl1):
                        rolloff_check_active = True
                        rolloff_d1 = d1
                        rolloff_tpl1 = tpl1
                        rolloff_p1_prods = set(detect_page_products(page))
                        rolloff_p1_needs_ocr = needs_ocr

            staged.append((
                index, page, image_rel, image_sha, relative(text_path, root), page_pdf_rel,
                assets, needs_ocr, skipped_views_fast, skipped_rolloff_tail, ocr_spec, page_warnings,
            ))
    return staged, ocr_jobs, open_warning


def _stage_document_worker(source_str, directory_str, root_str, dpi, ocr_enabled, prepare_mode, in_memory_ocr=False):
    return _stage_document_pages(
        Path(source_str), Path(directory_str), Path(root_str), dpi, ocr_enabled, prepare_mode,
        lock=None, in_memory_ocr=in_memory_ocr,
    )


def _crop_regions_worker(source_str, crops):
    source = Path(source_str)
    warnings = []
    pymupdf.TOOLS.mupdf_warnings(reset=True)
    with pymupdf.open(source) as doc:
        warnings.append(pymupdf.TOOLS.mupdf_warnings(reset=True))
        digests = {}
        for index, path_str, dpi, bounds in crops:
            path = Path(path_str)
            digests[path_str] = _crop_page(doc, index, None, path, dpi, bounds, warnings)
    return digests, '\n'.join(filter(None, warnings))


def _prepare_pages(source, directory, root, dpi, ocr_enabled, ocr_pool, lock, *,
                   prepare_mode='full', prepare_pool=None):
    fast_mode = prepare_mode in ('text_fast', 'views_fast')
    if ocr_pool is not None:
        in_memory_ocr = bool(fast_mode and getattr(ocr_pool, 'supports_memory_bytes', False) is True)
    else:
        in_memory_ocr = bool(fast_mode and ocr_enabled and _resolve_backend(None) == 'rust')
    with ExitStack() as resources:
        if prepare_pool is not None:
            staged, ocr_jobs, open_warning = prepare_pool.stage_document(
                source, directory, root, dpi, ocr_enabled, prepare_mode, in_memory_ocr=in_memory_ocr,
            )
        else:
            staged, ocr_jobs, open_warning = _stage_document_pages(
                source, directory, root, dpi, ocr_enabled, prepare_mode, lock=lock, in_memory_ocr=in_memory_ocr,
            )

        ocr_results = {}
        if ocr_jobs:
            ocr = ocr_pool if ocr_pool is not None else resources.enter_context(OCR(root, backend=None))
            raw_size = getattr(ocr_pool, 'size', 1) if ocr_pool is not None else 1
            pool_size = raw_size if isinstance(raw_size, int) and not isinstance(raw_size, bool) else 1
            max_parallel = min(
                len(ocr_jobs), pool_size, max(1, int(os.environ.get('DIGEST_DOC_OCR_PARALLELISM', '16'))),
            )

            def _run_job(job):
                key, path, image_hash, number, png_bytes, png_size = job
                if png_bytes is not None:
                    return key, ocr.recognize_bytes(png_bytes, image_hash, number, size=png_size)
                return key, ocr.recognize(path, image_hash, number)

            if max_parallel <= 1:
                ocr_results = dict(_run_job(job) for job in ocr_jobs)
            else:
                with ThreadPoolExecutor(max_workers=max_parallel) as executor:
                    ocr_results = dict(executor.map(_run_job, ocr_jobs))

        pages = []
        warnings = [open_warning]
        pending_table_crops = []
        for (index, page, image_rel, image_sha, text_rel, page_pdf_rel,
             assets, needs_ocr, skipped_views_fast, skipped_rolloff_tail, ocr_spec, page_warnings) in staged:
            if ocr_spec is not None:
                recognized = _finish_page_ocr(page, image_sha, directory, ocr_spec[0], ocr_spec[1], ocr_results)
            elif skipped_rolloff_tail and ocr_enabled:
                recognized = {'status': 'skipped_rolloff_tail', 'engine': 'rapidocr_onnxruntime-1.4.4',
                              'render_sha256': image_sha, 'lines': []}
            elif skipped_views_fast and ocr_enabled:
                recognized = {'status': 'skipped_views_fast', 'engine': 'rapidocr_onnxruntime-1.4.4',
                              'render_sha256': image_sha, 'lines': []}
            else:
                recognized = {'status': 'disabled' if (needs_ocr or skipped_views_fast or skipped_rolloff_tail) else 'not_needed',
                              'engine': 'rapidocr_onnxruntime-1.4.4', 'render_sha256': image_sha, 'lines': []}

            for roi in recognized.get('rois', []):
                if roi.get('image_path'):
                    roi['image_path'] = relative(directory / roi['image_path'], root)
                    assets.append({'path': roi['image_path'], 'sha256': roi['render_sha256'], 'kind': 'ocr_roi_image'})
            for table in page['tables']:
                page['regions'].append({'id': table['id'], 'kind': 'table', 'bbox': table['bbox'],
                                        'method': table['method'], 'status': 'review_required'})
                if not fast_mode and (table.get('roi_kind') == 'raster_table' or detect_corrupted_table(table)):
                    context = page['blocks'] + [line for line in recognized['lines']
                                                if not line.get('is_axis_tick') and not line.get('overlaps_native')]
                    bounds = _table_crop_bounds(table, context)
                    path = directory / 'regions' / (table['id'] + '.png')
                    pending_table_crops.append((index, path, 240, bounds, table, assets))

            warnings.extend(page_warnings)
            page.update(text_path=text_rel, page_pdf_path=page_pdf_rel,
                        image_path=image_rel, image_sha256=image_sha, assets=assets,
                        ocr_status=recognized['status'], ocr=recognized)
            pages.append(page)

        if pending_table_crops:
            if prepare_pool is not None:
                digests, crop_warn = prepare_pool.crop_regions(
                    source, [(idx, path, cdpi, b) for idx, path, cdpi, b, _, _ in pending_table_crops],
                )
                if crop_warn:
                    warnings.append(crop_warn)
                for _, path, _, _, table, assets in pending_table_crops:
                    table['crop_image_path'] = relative(path, root)
                    assets.append({'path': table['crop_image_path'], 'sha256': digests[str(path)], 'kind': 'table_crop'})
            else:
                guard = lock if lock is not None else nullcontext()
                with guard:
                    pymupdf.TOOLS.mupdf_warnings(reset=True)
                    doc = pymupdf.open(source)
                    resources.callback(_close_doc, doc, lock)
                    warnings.append(pymupdf.TOOLS.mupdf_warnings(reset=True))
                temp_dir = root / 'tmp'
                for idx, path, cdpi, bounds, table, assets in pending_table_crops:
                    crop_warnings = []
                    digest_val = _crop_page(doc, idx, lock, path, cdpi, bounds, crop_warnings, temp_dir=temp_dir)
                    warnings.extend(crop_warnings)
                    table['crop_image_path'] = relative(path, root)
                    assets.append({'path': table['crop_image_path'], 'sha256': digest_val, 'kind': 'table_crop'})

    return pages, '\n'.join(filter(None, warnings))


def _close_doc(doc, lock):
    guard = lock if lock is not None else nullcontext()
    with guard:
        doc.close()


def _cached_parse(output, root):
    if not output.exists():
        return None
    try:
        previous = read_json(output)
        if any(page.get('ocr_status') in ('failed', 'unavailable') for page in previous['pages']):
            return None
        if all(sha256(local_path(asset['path'], root)) == asset['sha256']
               for page in previous['pages'] for asset in page['assets']):
            return previous
    except (OSError, ValueError, KeyError):
        pass
    return None


def _parse_key(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True).encode()).hexdigest()[:12]


def prepare_document(pdf_path, reports=None, expected_sha256=None, dpi=120, root=ROOT, ocr_enabled=None,
                     ocr_pool=None, pymupdf_lock=None, *, prepare_mode='full', prepare_pool=None):
    if prepare_mode not in VALID_PREPARE_MODES:
        raise ValueError(f'Unsupported prepare_mode {prepare_mode!r}; expected one of {VALID_PREPARE_MODES}')
    root = Path(root).resolve()
    source = local_path(pdf_path, root)
    digest = sha256(source)
    if expected_sha256 and digest != expected_sha256:
        raise ValueError('Source SHA-256 mismatch')
    if not 72 <= dpi <= 300:
        raise ValueError('Render DPI must be between 72 and 300')
    if ocr_enabled is None:
        config_file = root / 'config/agent.json'
        ocr_enabled = read_json(config_file).get('ocr', {}).get('enabled', True) if config_file.exists() else True
    if not isinstance(ocr_enabled, bool):
        raise ValueError('ocr.enabled must be a boolean')

    base_config = {'ocr_enabled': ocr_enabled, 'parser_version': PARSER_VERSION, 'pymupdf_version': pymupdf.VersionBind,
                   'dpi': dpi, 'ocr': 'rapidocr_onnxruntime-1.4.4', 'layout': 2, 'tables': 2}
    config = base_config if prepare_mode == 'full' else {**base_config, 'prepare_mode': prepare_mode}
    key = _parse_key(config)
    parse_root = root / 'artifacts' / digest / 'parse'
    directory = parse_root / key
    output = directory / 'prepared.json'

    superset_keys = []
    if prepare_mode == 'text_fast':
        superset_keys = [_parse_key(base_config)]
    elif prepare_mode == 'views_fast':
        superset_keys = [_parse_key(base_config), _parse_key({**base_config, 'prepare_mode': 'text_fast'})]

    with _CACHE_LOCKS_GUARD:
        cache_lock = _CACHE_LOCKS.get(directory)
        if cache_lock is None:
            cache_lock = _CACHE_LOCKS[directory] = Lock()
    with cache_lock:
        for cand_key in [key, *superset_keys]:
            cand_out = parse_root / cand_key / 'prepared.json'
            previous = _cached_parse(cand_out, root)
            if previous is not None:
                if reports and reports != previous.get('reports'):
                    previous['reports'] = reports
                    write_json(cand_out, previous, temp_dir=root / 'tmp')
                return previous, cand_out, True

        pages, warnings = _prepare_pages(
            source, directory, root, dpi, ocr_enabled, ocr_pool,
            pymupdf_lock if pymupdf_lock is not None else PYMUPDF_LOCK,
            prepare_mode=prepare_mode,
            prepare_pool=prepare_pool if pymupdf_lock is None else None,
        )
        if sha256(source) != digest:
            raise ValueError('Source changed while preparing')
        prepared = {'schema_version': '1.0', 'sha256': digest, 'pdf_path': relative(source, root),
                    'parser_version': PARSER_VERSION, 'parse_config': config, 'parse_key': key,
                    'created_at': datetime.now(timezone.utc).isoformat(), 'reports': reports or [],
                    'page_count': len(pages), 'pages': pages, 'parser_warnings': warnings,
                    'status': 'prepared', 'limitations': ['OCR and table/region detection are candidates; full-page semantic review remains required.',
                                                         'Continuation, multi-level headers, units and footnotes require review.']}
        try:
            json.dumps(prepared, ensure_ascii=False).encode('utf-8')
        except UnicodeEncodeError:
            prepared = json.loads(json.dumps(prepared, ensure_ascii=False).encode('utf-8', 'replace').decode('utf-8'))
        write_json(output, prepared, temp_dir=root / 'tmp')
        return prepared, output, False
