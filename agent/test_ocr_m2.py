from concurrent.futures import ThreadPoolExecutor
import hashlib
from io import BytesIO
import json
from pathlib import Path
import tempfile
from threading import Barrier, Lock
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont
import pymupdf

from agent.layout import classify_ocr_roi, sort_reading_order, visual_ocr_rois
from agent.luna_digest_v2_router import bind_quote_to_page, route_document
from agent.luna_digest_v2_runner import _PYMUPDF_LOCK, run_document_v2
from agent.ocr import OCR, OCRPool
from agent.paths import ROOT, sha256
from agent.prepare import prepare_document
from agent.tables import from_ocr


def line(text, box, identifier=None):
    return {'text': text, 'bbox': box, 'id': identifier or text, 'confidence': .95}


def ocr_result(image_hash, lines, *, grids=None, h_tables=None):
    return {'status': 'complete', 'engine': 'fixture', 'render_sha256': image_hash,
            'lines': lines, 'grids': grids or [], 'h_tables': h_tables or []}


def three_line_image():
    image = Image.new('RGB', (900, 450), 'white')
    draw = ImageDraw.Draw(image)
    for y in (40, 135, 410):
        draw.line((70, y, 835, y), fill='black', width=3)
    font = ImageFont.load_default(size=40)
    cells = [('Product', [112, 62, 265, 115]), ('Price', [510, 62, 650, 115]),
             ('Copper', [112, 171, 270, 224]), ('-123.5', [510, 171, 650, 224]),
             ('Aluminum', [112, 291, 315, 344]), ('+456.7', [510, 291, 670, 344])]
    for text, (x, y, _, _) in cells:
        draw.text((x, y), text, fill='black', font=font)
    return image, cells


class OCRMilestoneTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT / 'tmp')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def make_pdf(self, name, *, native=True, populate=None):
        path = self.root / name
        with pymupdf.open() as doc:
            page = doc.new_page(width=600, height=720)
            if populate:
                populate(page)
            if native:
                page.insert_text((42, 62), 'Native prose stays as PDF text. This report contains a clear market outlook.')
            doc.save(path)
        return path

    def assert_dpi(self, path, dpi):
        with Image.open(path) as image:
            self.assertAlmostEqual(image.info['dpi'][0], dpi, delta=.1)
            self.assertAlmostEqual(image.info['dpi'][1], dpi, delta=.1)
            return image.size

    def test_native_page_ocr_only_high_dpi_clips_and_no_duplicate_native_prose(self):
        table_image, cells = three_line_image()
        with BytesIO() as table_png, BytesIO() as callout_png:
            table_image.save(table_png, format='PNG')
            callout = Image.new('RGB', (800, 180), '#e2eef1')
            ImageDraw.Draw(callout).text(
                (30, 58), 'Viewpoint: inventory remains low.', fill='black', font=ImageFont.load_default(size=38))
            callout.save(callout_png, format='PNG')

            def populate(page):
                page.insert_image((60, 170, 530, 405), stream=table_png.getvalue())
                page.insert_image((65, 480, 520, 570), stream=callout_png.getvalue())
                page.insert_text((95, 180), 'Native overlay')

            pdf = self.make_pdf('native.pdf', populate=populate)

        table_roi = [.09, 170/720-.01, 530/600+.01, 405/720+.01]

        def uncrop(box):
            return [(box[i]-table_roi[i%2])/(table_roi[i%2+2]-table_roi[i%2]) for i in range(4)]

        def recognize(path, image_hash, number):
            self.assertEqual(number, 1)
            self.assertEqual(image_hash, sha256(path))
            self.assertEqual(path.parent.name, 'regions')
            width, height = self.assert_dpi(path, 240)
            self.assertLess(width, 600*240/72)
            self.assertLess(height, 720*240/72)
            if path.stem.endswith('roi0'):
                # The fake OCR worker returns crop coordinates just like the subprocess.
                table_lines = [line(t, uncrop([(.1 + x/900*(470/600)) if i%2 == 0
                                              else (170/720 + x/450*(235/720))
                                              for i, x in enumerate(box)])) for t, box in cells]
                table_lines.append(line('Native overlay', uncrop([.165, .24, .28, .248])))
                h_tables = [{'bbox': [.07, .11, .93, .88], 'ys': [.11, .32, .88]}]
                return ocr_result(image_hash, table_lines, h_tables=h_tables)
            return ocr_result(image_hash, [line('Viewpoint: inventory remains low.', [.04, .25, .9, .43])])

        pool = Mock()
        pool.recognize.side_effect = recognize
        prepared, _, reused = prepare_document(pdf, root=self.root, ocr_pool=pool)
        self.assertFalse(reused)
        self.assertEqual(prepared['parser_version'], 'pymupdf-ocr-layout-4')
        page = prepared['pages'][0]
        self.assertIn('Native overlay', page['text'])
        self.assertEqual(self.assert_dpi(self.root / page['image_path'], 120), (1000, 1200))
        self.assertEqual(pool.recognize.call_count, 2)
        self.assertEqual([r['kind'] for r in page['ocr']['rois']], ['raster_table', 'text_callout'])
        self.assertNotIn('Native overlay', [l['text'] for l in page['ocr']['lines']])
        self.assertEqual([l['id'] for l in page['ocr']['lines']], [f'p1-ocr{i}' for i in range(7)])
        callout_line = page['ocr']['lines'][-1]
        self.assertEqual(callout_line['roi_kind'], 'text_callout')
        self.assertGreater(callout_line['bbox'][1], 480/720)
        table, = page['tables']
        self.assertEqual(table['rows'][1][1]['text'], '-123.5')
        self.assertEqual(table['rows'][2][1]['text'], '+456.7')
        self.assert_dpi(self.root / table['crop_image_path'], 240)
        self.assertEqual({a['kind'] for a in page['assets']} & {'table_crop', 'ocr_roi_image'},
                         {'table_crop', 'ocr_roi_image'})

        _, _, reused = prepare_document(pdf, root=self.root, ocr_pool=pool)
        self.assertTrue(reused)
        self.assertEqual(pool.recognize.call_count, 2)
        (self.root / table['crop_image_path']).unlink()
        _, _, reused = prepare_document(pdf, root=self.root, ocr_pool=pool)
        self.assertFalse(reused)
        self.assertEqual(pool.recognize.call_count, 4)

    def test_native_no_roi_cache_history_and_logo_filtering(self):
        pdf = self.make_pdf('no-visual.pdf')
        old_config = {'ocr_enabled': True, 'parser_version': 'pymupdf-ocr-layout-3',
                      'pymupdf_version': pymupdf.VersionBind, 'dpi': 120,
                      'ocr': 'rapidocr_onnxruntime-1.4.4', 'layout': 1, 'tables': 1}
        key = hashlib.sha256(json.dumps(old_config, sort_keys=True).encode()).hexdigest()[:12]
        old = self.root / 'artifacts' / sha256(pdf) / 'parse' / key / 'prepared.json'
        old.parent.mkdir(parents=True)
        old.write_text(json.dumps({'parse_config': old_config, 'historical': True}))
        old_bytes, old_mtime = old.read_bytes(), old.stat().st_mtime_ns
        pool = Mock()
        prepared, output, _ = prepare_document(pdf, root=self.root, ocr_pool=pool)
        self.assertEqual(prepared['pages'][0]['ocr_status'], 'not_needed')
        pool.recognize.assert_not_called()
        self.assertNotEqual(output.parent, old.parent)
        self.assertEqual((old.read_bytes(), old.stat().st_mtime_ns), (old_bytes, old_mtime))

        cell = {'text': '品种'}
        tables = [{'method': 'pymupdf_find_tables', 'rows': [[cell, cell], [cell, cell]],
                   'bbox': [.05, .3, .5, .52]}]
        candidates = [
            {'kind': 'image_or_chart', 'bbox': [.01, .01, .33, .08]},
            {'kind': 'image_or_chart', 'bbox': [.05, .3, .51, .52]},
            {'kind': 'image_or_chart', 'bbox': [.60, .60, .85, .75]},
            {'kind': 'visual_candidate', 'bbox': [.84, .68, .99, .87]},
        ]
        self.assertEqual(visual_ocr_rois(candidates, [], tables), [[.59, .59, 1, .88]])
        banner = {'kind': 'image_or_chart', 'bbox': [.04, .05, .95, .08]}
        self.assertEqual(visual_ocr_rois([banner], [], []), [[.03, .04, .96, .09]])
        wide = [{'kind': 'image_or_chart', 'bbox': box} for box in
                [[0, .1, .95, .45], [0, .50, .95, .96]]]
        merged, = visual_ocr_rois(wide, [], [])
        for actual, expected in zip(merged, [0, .09, .96, .97]):
            self.assertAlmostEqual(actual, expected)

    def test_merged_crop_distinguishes_chart_ticks_from_raster_cells(self):
        with BytesIO() as png:
            Image.new('RGB', (100, 140), '#e2eef1').save(png, format='PNG')

            def populate(page):
                page.insert_image((60, 150, 330, 450), stream=png.getvalue(), keep_proportion=False)
                page.insert_image((324, 155, 540, 445), stream=png.getvalue(), keep_proportion=False)

            pdf = self.make_pdf('merged.pdf', populate=populate)
        grid = {'bbox': [.04, .15, .50, .77], 'xs': [.04, .26, .50], 'ys': [.15, .37, .58, .77]}
        lines = [
            line('Product', [.07, .21, .20, .27]), line('Price', [.28, .21, .44, .27]),
            line('Copper', [.07, .43, .20, .49]), line('-30.5', [.28, .43, .44, .49]),
            line('Zinc', [.07, .63, .20, .69]), line('24.0', [.28, .63, .44, .69]),
            line('图1 库存', [.70, .12, .87, .17]),
            line('120', [.56, .24, .60, .27]), line('100', [.56, .41, .60, .44]), line('80', [.56, .64, .60, .67]),
        ]
        pool = Mock()
        pool.recognize.side_effect = lambda path, image_hash, number: ocr_result(image_hash, lines, grids=[grid])
        prepared, _, _ = prepare_document(pdf, root=self.root, ocr_pool=pool)
        pool.recognize.assert_called_once()
        page = prepared['pages'][0]
        by_text = {ln['text']: ln for ln in page['ocr']['lines']}
        self.assertEqual(by_text['-30.5']['roi_kind'], 'raster_table')
        self.assertEqual(by_text['120']['roi_kind'], 'chart_panel')
        self.assertTrue(by_text['120']['is_axis_tick'])
        self.assertFalse(by_text['图1 库存']['is_axis_tick'])

    def test_worker_detects_three_line_zones_and_dense_grid_in_regions(self):
        image = Image.new('RGB', (1200, 1000), 'white')
        table, _ = three_line_image()
        image.paste(table, (120, 40))
        path = self.root / 'three-line.png'
        image.save(path)
        with OCR(ROOT, timeout_seconds=30) as worker:
            full = worker.recognize(path, sha256(path), 1)
            cropped = worker.recognize(path, sha256(path), 1, [.1, .04, .85, .49])
            self.assertEqual(full['status'], 'complete')
            self.assertEqual(cropped['status'], 'complete')
            self.assertFalse(full['grids'])
            self.assertFalse(cropped['grids'])
            zone, = cropped['h_tables']
            self.assertEqual(set(zone), {'bbox', 'ys'})
            self.assertEqual(len(zone['ys']), 3)
            for actual, reference in zip(zone['bbox'], full['h_tables'][0]['bbox']):
                self.assertAlmostEqual(actual, reference, delta=.003)
            table = from_ocr(cropped['lines'], 1, zone['bbox'], 'table', h_ys=zone['ys'])
            self.assertEqual([r[1]['text'] for r in table['rows']], ['Price', '-123.5', '+456.7'])

            grid = Image.new('RGB', (1200, 1000), 'white')
            draw = ImageDraw.Draw(grid)
            for y in range(110, 831, 9):
                draw.line((140, y, 970, y), fill='black', width=2)
            for x in (140, 340, 590, 800, 970):
                draw.line((x, 110, x, 830), fill='black', width=2)
            grid_path = self.root / 'dense-grid.png'
            grid.save(grid_path)
            result = worker.recognize(grid_path, sha256(grid_path), 1, [.1, .1, .9, .9])
            detected, = result['grids']
            self.assertEqual(set(detected), {'bbox', 'xs', 'ys'})
            self.assertEqual(len(detected['ys']), 81)
            self.assertAlmostEqual(detected['xs'][0], 140/1200, delta=.003)
            self.assertAlmostEqual(detected['ys'][-1], .83, delta=.003)
            self.assertFalse(result['h_tables'])

    def test_alignment_preserves_jitter_sparse_cells_and_wrapped_evidence(self):
        rows = [
            line('品种', [.10, .12, .18, .14]), line('价格(元/吨)', [.50, .12, .64, .14]),
            line('铜', [.10, .30, .18, .32]), line('-100.5', [.59, .30, .73, .32]),
            line('精炼品', [.10, .327, .18, .347]), line('铝', [.10, .40, .18, .42]),
            line('锌', [.10, .47, .18, .49]), line('+28.2', [.50, .47, .64, .49]),
        ]
        for rules in ([.10, .20, .53], None):
            with self.subTest(rules=rules):
                table = from_ocr(rows, 1, [0, 0, 1, 1], 'example', h_ys=rules)
                self.assertEqual(table['rows'][1][0]['text'], '铜 精炼品')
                self.assertEqual(table['rows'][1][0]['ocr_line_ids'], ['铜', '精炼品'])
                self.assertEqual(table['rows'][1][0]['bbox'], [.10, .30, .18, .347])
                self.assertEqual(table['rows'][1][1]['text'], '-100.5')
                self.assertEqual(table['rows'][2][1]['text'], '')
                self.assertEqual(table['rows'][3][1]['text'], '+28.2')
        self.assertFalse(from_ocr(rows[:5], 1, [0, 0, 1, 1], 'insufficient')['rows'])

        sparse = []
        for r, values in enumerate((('Copper', '100', None), ('Zinc', None, '-20'), (None, '95', '+12'))):
            for c, value in enumerate(values):
                if value is not None:
                    x, y = .08 + c*.28, .15 + r*.11
                    sparse.append(line(value, [x, y, x+.10, y+.03]))
        reconstructed = from_ocr(sparse, 1, [0, 0, 1, 1], 'sparse', h_ys=[.10, .22, .44])
        self.assertEqual([[c['text'] for c in row] for row in reconstructed['rows']],
                         [['Copper', '100', ''], ['Zinc', '', '-20'], ['', '95', '+12']])

    def test_chart_classification_and_quote_binding(self):
        bounds = [.1, .1, .9, .85]
        chart = [
            line('图 1 库存走势', [.4, .12, .7, .16]),
            line('120', [.13, .25, .19, .28]), line('80', [.15, .43, .19, .46]),
            line('-20.5', [.12, .61, .19, .64]),
            line('22', [.25, .73, .28, .76]), line('23', [.45, .73, .48, .76]),
            line('24', [.65, .73, .68, .76]),
            line('2025', [.60, .20, .66, .23]), line('单位：万吨', [.23, .18, .33, .22]),
            line('数据来源：公开统计', [.28, .81, .54, .84]),
        ]
        self.assertEqual(classify_ocr_roi(bounds, chart, [], []), 'chart_panel')
        self.assertEqual([l['text'] for l in chart if l['is_axis_tick']],
                         ['120', '80', '-20.5', '22', '23', '24'])
        self.assertTrue(all(l['roi_kind'] == 'chart_panel' for l in chart))

        callout = [line('继续跟踪供给变化。', [.12, .42, .66, .46], 'after'),
                   line('短期偏弱', [.12, .32, .62, .36], 'before')]
        self.assertEqual(classify_ocr_roi(bounds, callout, [], []), 'text_callout')
        self.assertTrue(all(not l['is_axis_tick'] for l in callout))
        for item in callout:
            item['roi_id'] = 'roi-a'
        page = {'page_number': 1, 'ocr': {'lines': callout}}
        match = bind_quote_to_page('短期偏弱，\n继续跟踪供给变化。', page)
        self.assertEqual(match['block_ids'], ['before', 'after'])
        self.assertEqual(match['bboxes'], [callout[1]['bbox'], callout[0]['bbox']])
        self.assertEqual(match['matched_text'], '短期偏弱\n继续跟踪供给变化。')
        self.assertIsNone(bind_quote_to_page('长期偏弱，继续跟踪供给变化', page))
        callout[1]['roi_id'] = 'roi-b'
        self.assertIsNone(bind_quote_to_page('短期偏弱，继续跟踪供给变化', page))
        page['ocr']['lines'] = [line('变化-12.5', [.1, .1, .3, .2])]
        self.assertIsNone(bind_quote_to_page('变化12.5', page))
        self.assertIsNone(bind_quote_to_page('变化-125', page))

    def test_text_modes_keep_callout_and_raster_exclude_chart_and_unclassified(self):
        pdf = self.make_pdf('modes.pdf')
        prepared, _, _ = prepare_document(pdf, root=self.root)
        page = prepared['pages'][0]
        page['ocr']['lines'] = [
            {**line('m2 axis number', [.1, .3, .2, .32]), 'roi_kind': 'chart_panel', 'is_axis_tick': True},
            {**line('m2 chart title', [.1, .2, .3, .22]), 'roi_kind': 'chart_panel', 'is_axis_tick': False},
            {**line('m2 callout prose', [.1, .4, .3, .42], 'stable-callout'),
             'roi_kind': 'text_callout', 'is_axis_tick': False},
            {**line('m2 raster row', [.1, .5, .3, .52]), 'roi_kind': 'raster_table', 'is_axis_tick': False},
            line('m2 unclassified fragment', [.1, .55, .3, .57]),
        ]
        seen = route_document(prepared)['page_tasks'][0]['ocr_lines']
        self.assertEqual([l['text'] for l in seen[:2]], ['m2 chart title', 'm2 axis number'])
        self.assertEqual(seen[2]['ocr_id'], 'stable-callout')
        self.assertFalse(seen[2]['is_axis_tick'])

        for mode in ('text_only', 'views_only'):
            with self.subTest(mode=mode):
                transport = Mock(return_value=({'pages': []}, {'usage': {}}))
                run_document_v2(pdf, self.root / mode, prepared=prepared, transport=transport,
                                run_review=False, **{mode: True})
                transport.assert_called_once()
                prompt = transport.call_args.args[0]
                self.assertIn('m2 callout prose', prompt)
                self.assertIn('m2 raster row', prompt)
                self.assertNotIn('m2 axis number', prompt)
                self.assertNotIn('m2 chart title', prompt)
                self.assertNotIn('m2 unclassified fragment', prompt)
                self.assertIsNone(transport.call_args.kwargs['image_paths'])

    def test_corrupted_native_table_routes_high_dpi_crop(self):
        def populate(page):
            x_coords, y_coords = (90, 190, 300, 440), (220, 265, 310, 355)
            for y in y_coords:
                page.draw_line((x_coords[0], y), (x_coords[-1], y))
            for x in x_coords:
                page.draw_line((x, y_coords[0]), (x, y_coords[-1]))
            page.insert_text((98, 209), 'Inventories by contract (tonnes)')
            for y, values in zip((245, 290, 335), [('Cash', 'Change'), ('3046', '-12.5'), ('3060', '+1.0')]):
                for x, text in zip((206, 322), values):
                    page.insert_text((x, y), text)

        pdf = self.make_pdf('corrupt.pdf', populate=populate)
        prepared, _, _ = prepare_document(pdf, root=self.root, ocr_enabled=False)
        page = prepared['pages'][0]
        table, = page['tables']
        task, = route_document(prepared)['table_tasks']
        self.assertEqual(task['mode'], 'visual_table')
        self.assertEqual(task['corrupt_reason'], 'missing_leading_label_column')
        self.assertEqual(task['image_path'], table['crop_image_path'])
        width, height = self.assert_dpi(self.root / task['image_path'], 240)
        self.assertLess(width, 600*240/72)
        self.assertGreater(height, (355-220)*240/72)
        self.assertIn('Inventories by contract (tonnes)', [b['text'] for b in task['payload']['context_blocks']])

        same_table = {**table, 'id': 'ocr-copy', 'method': 'ocr_ruled_grid', 'roi_kind': 'raster_table',
                      'error': 'insufficient OCR in ruled cells'}
        another = {**same_table, 'id': 'other-table', 'bbox': [.15, .67, .72, .80]}
        page['tables'].extend([same_table, another])
        tasks = route_document(prepared)['table_tasks']
        self.assertEqual([t['table_id'] for t in tasks], [table['id'], another['id']])

    def test_xy_cut_with_spanning_header_and_footer(self):
        items = [
            line('right 2', [.6, .52, .94, .56]), line('left 2', [.07, .50, .44, .54]),
            line('title', [.07, .05, .94, .10]), line('right 1', [.6, .19, .92, .23]),
            line('left 1', [.07, .17, .43, .21]), line('footer', [.05, .87, .95, .92]),
        ]
        self.assertEqual([l['text'] for l in sort_reading_order(items)],
                         ['title', 'left 1', 'left 2', 'right 1', 'right 2', 'footer'])
        self.assertEqual(sort_reading_order([], 'box'), [])
        row = [{'box': [.6, .1, .9, .13]}, {'box': [.1, .11, .4, .15]}]
        self.assertEqual(sort_reading_order(row, 'box'), row[::-1])

    def test_concurrent_scanned_prepare_uses_three_ocr_workers_with_fine_lock(self):
        pdfs = [self.make_pdf(f'scan{i}.pdf', native=False,
                              populate=lambda page, i=i: page.draw_circle((100+i*5, 120), 15)) for i in range(3)]
        barrier = Barrier(3, timeout=8)
        state_lock = Lock()
        workers = set()

        def recognize(worker, path, image_hash, number):
            self.assertTrue(_PYMUPDF_LOCK.acquire(timeout=5), 'OCR ran inside the PyMuPDF lock')
            _PYMUPDF_LOCK.release()
            self.assertEqual(path.parent.name, 'pages')
            self.assertEqual(self.assert_dpi(path, 200), (1667, 2000))
            with state_lock:
                self.assertNotIn(worker, workers)
                workers.add(worker)
            barrier.wait()
            lines = [
                line('right second', [.60, .27, .90, .31]), line('left second', [.07, .24, .36, .28]),
                line('right first', [.60, .17, .92, .21]), line('left first', [.07, .14, .38, .18]),
                line('Inventory readings from the previous month', [.10, .51, .91, .55]),
            ]
            for j, (product, price) in enumerate((('Product', 'Price'), ('Copper', '-14.5'), ('Zinc', '+22.0'))):
                y = .59 + j*.046
                lines += [line(product, [.2, y, .33, y+.02]), line(price, [.56, y, .68, y+.02])]
            return ocr_result(image_hash, lines)

        with OCRPool(self.root, size=3) as pool, patch.object(OCR, 'recognize', new=recognize):
            with ThreadPoolExecutor(max_workers=3) as executor:
                outcomes = list(executor.map(lambda pdf: prepare_document(pdf, root=self.root, ocr_pool=pool,
                                                                         pymupdf_lock=_PYMUPDF_LOCK), pdfs))
        self.assertEqual(len(workers), 3)
        for prepared, _, reused in outcomes:
            self.assertFalse(reused)
            page = prepared['pages'][0]
            self.assertEqual(page['ocr_status'], 'complete')
            self.assertEqual([ln['text'] for ln in page['ocr']['lines'][:4]],
                             ['left first', 'left second', 'right first', 'right second'])
            self.assertEqual([ln['id'] for ln in page['ocr']['lines']], [f'p1-ocr{i}' for i in range(11)])
            table, = page['tables']
            self.assertEqual(table['rows'][1][1]['text'], '-14.5')

    def test_same_source_builds_one_concurrent_cache_entry(self):
        pdf = self.make_pdf('duplicate.pdf', native=False)
        with OCRPool(self.root, size=3) as pool, patch.object(OCR, 'recognize') as recognize:
            recognize.side_effect = lambda path, image_hash, number: ocr_result(image_hash, [])
            with ThreadPoolExecutor(max_workers=3) as executor:
                outcomes = list(executor.map(lambda _: prepare_document(pdf, root=self.root, ocr_pool=pool,
                                                                       pymupdf_lock=_PYMUPDF_LOCK), range(3)))
        self.assertEqual(sum(reused for _, _, reused in outcomes), 2)
        self.assertEqual(len({output for _, output, _ in outcomes}), 1)
        self.assertEqual(recognize.call_count, 1)


if __name__ == '__main__':
    unittest.main()
