"""M17 Plan A front-end throughput turbo tests (PreparePool + text_fast / views_fast).

Verifies:
1. `text_fast` produces bit-for-bit identical `route_document` payloads and `request_sha256`s
   to `full` on short native+ROI+scanned PDFs while omitting unused `page-XXXX.pdf`, native
   `page-XXXX.png`, and `table_crop` renders.
2. `views_fast` preserves scanned pages, p1-3 raster viewpoint tables, sparse raster summary
   divider pages, and strategy-heading pages while skipping interior Wind/Mysteel chart ROI
   crops/OCR and boilerplate disclaimer pages (with axis-tick stripping preserved).
3. Superset parse cache reuse (`full -> text_fast -> views_fast`) never pollutes `full` caches.
4. `PreparePool` (`ProcessPoolExecutor`, `spawn`) runs concurrent documents deterministically
   with zero `PYMUPDF_LOCK` contention and recovers cleanly after a worker crash.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from io import BytesIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw, ImageFont
import pymupdf

from agent.luna_digest_v2_router import route_document
from agent.luna_digest_v2_runner import run_document_v2
from agent.ocr import OCR, OCRPool
from agent.paths import ROOT, read_json, sha256
from agent.prepare import PYMUPDF_LOCK, PreparePool, prepare_document


def _make_box_png(text: str, size=(700, 180)) -> bytes:
    img = Image.new("RGB", size, "#eef4f8")
    draw = ImageDraw.Draw(img)
    draw.line((20, 30, size[0] - 20, 30), fill="black", width=2)
    draw.line((20, 90, size[0] - 20, 90), fill="black", width=2)
    draw.line((20, 150, size[0] - 20, 150), fill="black", width=2)
    draw.text((35, 45), text, fill="black", font=ImageFont.load_default(size=28))
    with BytesIO() as buf:
        img.save(buf, format="PNG")
        return buf.getvalue()


def _fake_ocr_line(text: str, box=(0.1, 0.25, 0.85, 0.45)):
    return {"id": "x0", "text": text, "confidence": 0.96, "bbox": list(box)}


class M17PrepareTurboTests(unittest.TestCase):
    def setUp(self):
        (ROOT / "tmp").mkdir(parents=True, exist_ok=True)
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="m17-turbo-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def _build_short_mixed_pdf(self, name="short_mixed.pdf") -> Path:
        path = self.root / name
        roi_png = _make_box_png("核心策略：逢低做多RB2701")
        with pymupdf.open() as doc:
            # P1: native prose + embedded callout ROI + corrupted native table
            p1 = doc.new_page(width=600, height=760)
            p1.insert_text(
                (42, 55),
                "螺纹钢日报：今日盘面震荡偏强，现货成交尚可，钢厂维持低库存运行，短期预计偏强震荡。",
                fontname="china-s",
            )
            p1.insert_image((50, 120, 540, 260), stream=roi_png)
            xs, ys = (80, 200, 340, 480), (320, 360, 400, 440)
            for y in ys:
                p1.draw_line((xs[0], y), (xs[-1], y))
            for x in xs:
                p1.draw_line((x, ys[0]), (x, ys[-1]))
            for y, vals in zip((345, 385, 425), [("Price", "Chg"), ("3120", "+15"), ("3150", "+20")]):
                for x, t in zip((220, 360), vals):
                    p1.insert_text((x, y), t)
            # P2: scanned page (<50 native chars)
            p2 = doc.new_page(width=600, height=760)
            p2.draw_rect((40, 80, 550, 300))
            doc.save(path)
        return path

    def _build_long_weekly_pdf(self, name="weekly_16p.pdf") -> Path:
        path = self.root / name
        roi_png = _make_box_png("Summary")
        with pymupdf.open() as doc:
            for pno in range(1, 17):
                pg = doc.new_page(width=600, height=780)
                pg.insert_image((50, 140, 540, 320), stream=roi_png)
                if pno <= 2:
                    # Front executive summary pages -> MUST keep ROI OCR
                    pg.insert_text(
                        (42, 60),
                        f"第{pno}页 周度品种核心摘要与行情回顾：整体黑色板块维持震荡分化格局，关注冬储节奏与原料负反馈风险。",
                        fontname="china-s",
                    )
                elif pno == 5:
                    # Scanned page (<50 chars) -> MUST keep full-page OCR + page PNG
                    pg.insert_text((42, 60), "扫描图表页", fontname="china-s")
                elif pno == 8:
                    # Sparse native header + full-page raster viewpoint table (0 chart captions, <260 chars) -> MUST keep ROI OCR
                    pg.insert_text(
                        (42, 55),
                        "第二部分：双焦周度逻辑与策略汇总（详见下表）————国泰君安期货研究所黑色团队周报，供机构客户参考研究使用。",
                        fontname="china-s",
                    )
                elif pno == 12:
                    # Explicit strategy heading on interior page -> MUST keep ROI OCR
                    pg.insert_text(
                        (42, 55),
                        ("后市展望：焦煤供应恢复逻辑仍在，短期宽幅震荡运行，操作建议逢高套保为主，关注蒙煤通关及铁水产量变化。\n") * 6,
                        fontname="china-s",
                    )
                elif pno == 16:
                    # Legal disclaimer tail page with QR/logo image -> MUST skip ROI OCR
                    pg.insert_text(
                        (42, 55),
                        "免责声明：\n本报告所载的意见、评估及预测仅为本公司的观点，仅供客户参考，不构成任何投资建议，本公司不承担任何法律责任，版权所有并保留一切权利。",
                        fontname="china-s",
                    )
                else:
                    # Interior/tail Wind/Mysteel chart grid pages (p3 kept as front <=3; p4,6,7,9,10,11,13,14,15 skipped!)
                    pg.insert_text(
                        (42, 55),
                        f"图{pno*2-1}：247家钢厂日均铁水产量走势\n资料来源：Mysteel，Wind，研究所整理\n"
                        + ("本周铁水产量小幅回落，高炉开工率窄幅波动，原料端按需补库为主，港口库存延续季节性累积趋势，区域间价差保持平稳。\n") * 5,
                        fontname="china-s",
                    )
                    for tick_i in range(18):
                        pg.insert_text((45, 360 + tick_i * 18), f"{200 + tick_i * 5}.0")
            doc.save(path)
        return path

    def test_invalid_prepare_mode_rejected(self):
        pdf = self._build_short_mixed_pdf()
        with self.assertRaises(ValueError):
            prepare_document(pdf, root=self.root, prepare_mode="bogus_mode")

    def test_text_fast_matches_full_route_and_request_sha256_while_skipping_unused_assets(self):
        r_full = self.root / "r_full"
        r_fast = self.root / "r_fast"
        r_full.mkdir()
        r_fast.mkdir()
        src = self._build_short_mixed_pdf()
        (r_full / src.name).write_bytes(src.read_bytes())
        (r_fast / src.name).write_bytes(src.read_bytes())

        def fake_rec(path, image_hash, number):
            if number == 1:
                return {
                    "status": "complete", "engine": "fixture", "render_sha256": image_hash,
                    "lines": [_fake_ocr_line("单边：逢低试多RB2701合约")], "grids": [], "h_tables": [],
                }
            return {
                "status": "complete", "engine": "fixture", "render_sha256": image_hash,
                "lines": [_fake_ocr_line("扫描页核心结论：铁矿短期承压运行")], "grids": [], "h_tables": [],
            }

        pool_full = Mock(size=2)
        pool_full.recognize.side_effect = fake_rec
        pool_fast = Mock(size=2)
        pool_fast.recognize.side_effect = fake_rec

        prep_full, _, _ = prepare_document(r_full / src.name, root=r_full, ocr_pool=pool_full, prepare_mode="full")
        with PreparePool(size=2) as p_pool:
            prep_fast, _, _ = prepare_document(
                r_fast / src.name, root=r_fast, ocr_pool=pool_fast, prepare_mode="text_fast", prepare_pool=p_pool,
            )

        # Both modes run identical OCR calls (2 ROIs on P1 + 1 full-page scan on P2).
        self.assertEqual(pool_full.recognize.call_count, 3)
        self.assertEqual(pool_fast.recognize.call_count, 3)

        # Asset savings on P1 (native_text) vs P2 (scanned):
        p1_fast, p2_fast = prep_fast["pages"]
        self.assertIsNone(p1_fast["image_path"])
        self.assertIsNone(p1_fast["page_pdf_path"])
        self.assertNotIn("page_image", {a["kind"] for a in p1_fast["assets"]})
        self.assertNotIn("page_pdf", {a["kind"] for a in p1_fast["assets"]})
        self.assertNotIn("table_crop", {a["kind"] for a in p1_fast["assets"]})
        # Scanned P2 still gets page_image for OCR, but no page_pdf!
        self.assertIsNotNone(p2_fast["image_path"])
        self.assertTrue((r_fast / p2_fast["image_path"]).is_file())
        self.assertIsNone(p2_fast["page_pdf_path"])

        # Route blocks, ocr_lines, inline_view_tables, section_hints, page_products, send_image are 100% identical!
        rt_full = route_document(prep_full)
        rt_fast = route_document(prep_fast)
        for tf, tx in zip(rt_full["page_tasks"], rt_fast["page_tasks"]):
            for k in ("task_id", "page_number", "send_image", "image_reason", "blocks", "ocr_lines",
                      "has_tables", "inline_view_tables", "section_hints", "page_products"):
                self.assertEqual(tf.get(k), tx.get(k), f"Mismatch on {k}")

        # `run_document_v2(..., text_only=True)` produces the EXACT same request_sha256!
        tx_full = Mock(return_value=({"pages": [{"page_number": 1, "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []},
                                                {"page_number": 2, "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []}]}, {"usage": {}}))
        tx_fast = Mock(return_value=({"pages": [{"page_number": 1, "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []},
                                                {"page_number": 2, "page_role": "mixed", "facts": [], "views": [], "visual_gaps": []}]}, {"usage": {}}))
        run_document_v2(r_full / src.name, r_full / "out", prepared=prep_full, text_only=True, run_review=False, transport=tx_full)
        run_document_v2(r_fast / src.name, r_fast / "out", prepared=prep_fast, text_only=True, run_review=False, transport=tx_fast)
        req_full = read_json(r_full / "out/stages/text-chunk-0/request.json")
        req_fast = read_json(r_fast / "out/stages/text-chunk-0/request.json")
        self.assertEqual(req_full["request_sha256"], req_fast["request_sha256"])

    def test_views_fast_preserves_summary_and_scanned_pages_while_skipping_chart_and_disclaimer_rois(self):
        pdf = self._build_long_weekly_pdf()
        ocr_pages_called = []

        def fake_rec(path, image_hash, number):
            ocr_pages_called.append(number)
            return {
                "status": "complete", "engine": "fixture", "render_sha256": image_hash,
                "lines": [_fake_ocr_line(f"P{number} 建议逢高套保")], "grids": [], "h_tables": [],
            }

        ocr_mock = Mock(size=4)
        ocr_mock.recognize.side_effect = fake_rec

        with PreparePool(size=2) as p_pool:
            prepared, _, reused = prepare_document(
                pdf, root=self.root, ocr_pool=ocr_mock, prepare_mode="views_fast", prepare_pool=p_pool,
            )
        self.assertFalse(reused)
        # Kept: p1, p2, p3 (front <=3), p5 (scanned), p8 (sparse summary divider), p12 (后市展望/操作建议).
        # Skipped: p4, p6, p7, p9, p10, p11, p13, p14, p15 (Wind/Mysteel charts) & p16 (免责声明) -> 10/16 pages skipped!
        self.assertEqual(sorted(ocr_pages_called), [1, 2, 3, 5, 8, 12])

        by_no = {p["page_number"]: p for p in prepared["pages"]}
        for skipped_pno in (4, 6, 7, 9, 10, 11, 13, 14, 15, 16):
            self.assertEqual(by_no[skipped_pno]["ocr_status"], "skipped_views_fast")
            self.assertIsNone(by_no[skipped_pno]["image_path"])
        self.assertIsNotNone(by_no[5]["image_path"])  # scanned page retains full-page PNG

        # Verify skipped chart pages still get send_image=True so filter_text_mode_blocks strips native axis ticks!
        plan = route_document(prepared)
        pt_by_no = {pt["page_number"]: pt for pt in plan["page_tasks"]}
        self.assertTrue(pt_by_no[10]["send_image"])
        from agent.luna_digest_v2_router import filter_text_mode_blocks
        filtered_p10 = filter_text_mode_blocks(pt_by_no[10]["blocks"], is_chart_page=pt_by_no[10]["send_image"])
        self.assertEqual(len(filtered_p10), 1)  # 18 numeric axis ticks stripped, 1 prose block kept!

        # Cache isolation: calling `prepare_mode="full"` afterwards MUST NOT reuse the `views_fast` subset cache!
        full_ocr = Mock(size=4)
        full_ocr.recognize.side_effect = lambda p, h, n: {
            "status": "complete", "engine": "fixture", "render_sha256": h, "lines": [], "grids": [], "h_tables": [],
        }
        prep_full, _, full_reused = prepare_document(pdf, root=self.root, ocr_pool=full_ocr, prepare_mode="full")
        self.assertFalse(full_reused)
        self.assertEqual(full_ocr.recognize.call_count, 16)
        self.assertIsNotNone(prep_full["pages"][0]["image_path"])

        # Conversely, a new `text_fast` call on a PDF that ALREADY has a valid `full` cache reuses `full` with 0 OCR calls!
        fast_after_full = Mock(size=2)
        _, _, reused_superset = prepare_document(pdf, root=self.root, ocr_pool=fast_after_full, prepare_mode="text_fast")
        self.assertTrue(reused_superset)
        fast_after_full.recognize.assert_not_called()

    def test_prepare_pool_parallel_determinism_lock_freedom_and_crash_recovery(self):
        pdfs = []
        for i in range(4):
            p = self.root / f"doc_{i}.pdf"
            with pymupdf.open() as doc:
                for pno in range(3):
                    pg = doc.new_page(width=595, height=842)
                    pg.insert_text((45, 70), f"Doc {i} Page {pno+1}: 铁矿石港口库存维持高位，短期预计震荡偏弱运行。")
                doc.save(p)
            pdfs.append(p)

        # Hold PYMUPDF_LOCK in main thread: `PreparePool` workers MUST NOT block on parent's PYMUPDF_LOCK!
        with PreparePool(size=3) as pool:
            PYMUPDF_LOCK.acquire()
            try:
                with ThreadPoolExecutor(max_workers=4) as ex:
                    par_results = list(ex.map(
                        lambda p: prepare_document(p, root=self.root, ocr_enabled=False,
                                                   prepare_mode="text_fast", prepare_pool=pool)[0],
                        pdfs,
                    ))
            finally:
                PYMUPDF_LOCK.release()

            # Crash recovery: simulate BrokenProcessPool on one call, then confirm next call auto-recovers!
            broken_ex = pool._get_executor()
            with patch.object(broken_ex, "submit", side_effect=BrokenProcessPool("simulated worker crash")):
                with self.assertRaises(RuntimeError):
                    pool.stage_document(pdfs[0], self.root / "crash_dir", self.root, 120, False, "text_fast")

            # Subsequent call spins up a fresh executor cleanly!
            rec_pdf = self.root / "after_crash.pdf"
            with pymupdf.open() as doc:
                pg = doc.new_page(width=595, height=842)
                pg.insert_text((45, 70), "Recovered worker test: 焦炭供需偏宽松，建议观望为主。")
                doc.save(rec_pdf)
            rec_prep, _, rec_reused = prepare_document(
                rec_pdf, root=self.root, ocr_enabled=False, prepare_mode="text_fast", prepare_pool=pool,
            )
            self.assertFalse(rec_reused)
            self.assertEqual(rec_prep["page_count"], 1)

        self.assertEqual([r["page_count"] for r in par_results], [3, 3, 3, 3])

    def test_rolling_daily_compilation_fast_mode_skips_tail_tables_and_ocr_with_identical_route(self):
        roi_png = _make_box_png("盘面观察图表")
        comp_pdf = self.root / "rolling_daily_5p.pdf"
        with pymupdf.open() as doc:
            dates = ["2026-11-20", "2026-11-19", "2026-11-18", "2026-11-17", "2026-11-16"]
            for dt in dates:
                pg = doc.new_page(width=600, height=780)
                pg.insert_text(
                    (42, 55),
                    f"银河期货早盘观察 {dt}\n【螺纹钢】操作建议：短期震荡偏强，关注冬储节奏；【铁矿石】港口疏港维持高位。",
                    fontname="china-s",
                )
                pg.insert_image((50, 150, 540, 320), stream=roi_png)
            doc.save(comp_pdf)

        r_full = self.root / "comp_full"
        r_fast = self.root / "comp_fast"
        r_full.mkdir()
        r_fast.mkdir()
        (r_full / comp_pdf.name).write_bytes(comp_pdf.read_bytes())
        (r_fast / comp_pdf.name).write_bytes(comp_pdf.read_bytes())

        ocr_full_pages, ocr_fast_pages = [], []
        mock_full = Mock(size=4)
        mock_full.recognize.side_effect = lambda p, h, n: (
            ocr_full_pages.append(n)
            or {"status": "complete", "engine": "fixture", "render_sha256": h,
                "lines": [_fake_ocr_line("逢低做多RB2701")], "grids": [], "h_tables": []}
        )
        mock_fast = Mock(size=4)
        mock_fast.recognize.side_effect = lambda p, h, n: (
            ocr_fast_pages.append(n)
            or {"status": "complete", "engine": "fixture", "render_sha256": h,
                "lines": [_fake_ocr_line("逢低做多RB2701")], "grids": [], "h_tables": []}
        )

        prep_full, _, _ = prepare_document(r_full / comp_pdf.name, root=r_full, ocr_pool=mock_full, prepare_mode="full")
        with PreparePool(size=2) as p_pool:
            prep_fast, _, _ = prepare_document(
                r_fast / comp_pdf.name, root=r_fast, ocr_pool=mock_fast, prepare_mode="views_fast", prepare_pool=p_pool,
            )

        self.assertEqual(sorted(ocr_full_pages), [1, 2, 3, 4, 5])
        self.assertEqual(ocr_fast_pages, [1])  # Pages 2..5 skipped before ROI crop/OCR!
        for pno in (2, 3, 4, 5):
            self.assertEqual(prep_fast["pages"][pno - 1]["ocr_status"], "skipped_rolloff_tail")

        rt_full = route_document(prep_full)
        rt_fast = route_document(prep_fast)
        self.assertEqual(rt_full["skipped_pages"], rt_fast["skipped_pages"])
        self.assertEqual([t["page_number"] for t in rt_fast["page_tasks"]], [1])
        self.assertEqual(rt_full["page_tasks"][0]["ocr_lines"], rt_fast["page_tasks"][0]["ocr_lines"])

        # Counterexample: multi-commodity morning brief where P2 switches to a disjoint commodity (豆粕) MUST NOT roll off!
        multi_pdf = self.root / "multi_comm_2p.pdf"
        with pymupdf.open() as doc:
            p1 = doc.new_page(width=600, height=780)
            p1.insert_text((42, 55), "商品早盘观察 2026-11-20\n【螺纹钢】操作建议：短期震荡运行。", fontname="china-s")
            p1.insert_image((50, 150, 540, 320), stream=roi_png)
            p2 = doc.new_page(width=600, height=780)
            p2.insert_text((42, 55), "商品早盘观察 2026-11-19\n【豆粕】操作建议：美豆天气炒作降温，区间操作。", fontname="china-s")
            p2.insert_image((50, 150, 540, 320), stream=roi_png)
            doc.save(multi_pdf)

        ocr_multi = []
        mock_multi = Mock(size=2)
        mock_multi.recognize.side_effect = lambda p, h, n: (
            ocr_multi.append(n)
            or {"status": "complete", "engine": "fixture", "render_sha256": h, "lines": [], "grids": [], "h_tables": []}
        )
        prep_multi, _, _ = prepare_document(multi_pdf, root=self.root, ocr_pool=mock_multi, prepare_mode="views_fast")
        self.assertEqual(sorted(ocr_multi), [1, 2])
        self.assertEqual([t["page_number"] for t in route_document(prep_multi)["page_tasks"]], [1, 2])


if __name__ == "__main__":
    unittest.main()
