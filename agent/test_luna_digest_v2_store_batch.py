"""Tests for luna_digest_v2 PostgreSQL storage and deterministic batch scheduling."""
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from agent.luna_digest_v2_batch import build_queue, report_cadence_rank, run_batch
from agent.luna_digest_v2_store import _parse_date, _parse_decimal, compute_run_id
from agent.paths import ROOT


class LunaDigestV2BatchTests(unittest.TestCase):
    def test_parse_decimal_and_date_ignore_invalid_blocked_values(self):
        self.assertEqual(_parse_decimal("123.45"), Decimal("123.45"))
        self.assertIsNone(_parse_decimal("2026-11-18"))
        self.assertIsNone(_parse_decimal("NaN"))
        self.assertIsNone(_parse_decimal(""))
        self.assertIsNone(_parse_date("bad-date"))
        self.assertEqual(str(_parse_date("2026-11-18")), "2026-11-18")
    def test_cadence_and_queue_prioritizes_short_daily_newest_first(self):
        self.assertEqual(report_cadence_rank("20261119_螺纹钢日评.pdf"), 0)
        self.assertEqual(report_cadence_rank("20261115_纯碱周报.pdf"), 1)
        self.assertEqual(report_cadence_rank("20261110_铜月报.pdf"), 3)

        candidates = [
            {"pdf_sha256": "a" * 64, "title": "20261118_纯碱周报.pdf", "report_date": "2026-11-18", "products": ["纯碱"], "pdf_path": "x"},
            {"pdf_sha256": "b" * 64, "title": "20261119_螺纹日评.pdf", "report_date": "2026-11-19", "products": ["螺纹钢"], "pdf_path": "y"},
            {"pdf_sha256": "c" * 64, "title": "20261117_铜早报.pdf", "report_date": "2026-11-17", "products": ["铜"], "pdf_path": "z"},
            {"pdf_sha256": "d" * 64, "title": "20261119_太长月报.pdf", "report_date": "2026-11-19", "products": ["铜"], "pdf_path": "w"},
            {"pdf_sha256": "e" * 64, "title": "20261119_已完成日评.pdf", "report_date": "2026-11-19", "products": ["铝"], "pdf_path": "v"},
        ]
        page_counts = {
            "a" * 64: 6,
            "b" * 64: 4,  # 2-8 page daily (tier 0)
            "c" * 64: 1,  # 1-page daily dashboard (tier 1)
            "d" * 64: 25,  # Exceeds max_pages=12
            "e" * 64: 3,
        }
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            q = build_queue(
                candidates,
                already_done_shas={"e" * 64},
                page_counts=page_counts,
                max_pages=12,
                jobs_dir=Path(td),
            )
        self.assertEqual([x["pdf_sha256"] for x in q], ["b" * 64, "c" * 64, "a" * 64])

        # Diversify interleaves distinct (product, date) buckets instead of clustering on one product-date.
        div_cands = [
            {"pdf_sha256": "1" * 64, "title": "20261119_铜早报A.pdf", "report_date": "2026-11-19", "products": ["铜"], "pdf_path": "p1"},
            {"pdf_sha256": "2" * 64, "title": "20261119_铜早报B.pdf", "report_date": "2026-11-19", "products": ["铜"], "pdf_path": "p2"},
            {"pdf_sha256": "3" * 64, "title": "20261119_铝早报A.pdf", "report_date": "2026-11-19", "products": ["铝"], "pdf_path": "p3"},
        ]
        div_pc = {"1" * 64: 2, "2" * 64: 2, "3" * 64: 2}
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            qd = build_queue(div_cands, already_done_shas=set(), page_counts=div_pc, max_pages=8, jobs_dir=Path(td), diversify=True)
        self.assertEqual([x["pdf_sha256"] for x in qd], ["1" * 64, "3" * 64, "2" * 64])

    def test_compute_run_id_is_deterministic(self):
        b = {"pdf_sha256": "f" * 64, "version": "luna-digest-v2-runner-v1", "model": "gpt-6-luna"}
        self.assertEqual(compute_run_id(b), compute_run_id(dict(b)))
        self.assertTrue(compute_run_id(b).startswith("v2-"))

    def test_batch_stops_at_max_calls_budget(self):
        import pymupdf

        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as td:
            td_p = Path(td)
            pdfs = []
            for idx in range(3):
                p = td_p / f"r{idx}.pdf"
                with pymupdf.open() as doc:
                    pg = doc.new_page()
                    pg.insert_text((40, 50), f"2026-11-19 螺纹钢日评{idx}\n短期价格偏强运行。", fontname="china-s")
                    doc.save(p)
                pdfs.append(p)

            from agent.paths import sha256
            fake_cands = [
                {
                    "pdf_sha256": sha256(p),
                    "title": p.name,
                    "report_date": "2026-11-19",
                    "products": ["螺纹钢"],
                    "exchange_folder": "01_上期所",
                    "pdf_path": str(p.relative_to(ROOT)),
                }
                for p in pdfs
            ]

            class FakeStore:
                def migrate(self): return {"status": "ok"}
                def existing_shas(self, **kw): return set()
                def import_bundle(self, path, dry_run=False): return {"imported": True}

            def fake_transport(prompt, schema, model, **kwargs):
                if "Independent review pass" in prompt:
                    import re
                    return {
                        "decisions": [
                            {"item_id": i, "decision": "verified", "reason": "ok"}
                            for i in re.findall(r'"item_id":\s*"([^"]+)"', prompt)
                        ],
                        "omissions": [],
                    }, {"usage": {"input_tokens": 100, "output_tokens": 20}}
                return {
                    "page_role": "viewpoint_summary",
                    "facts": [],
                    "views": [],
                    "visual_gaps": [],
                }, {"usage": {"input_tokens": 100, "output_tokens": 20}}

            # Patch fetch_catalog_candidates cleanly via monkeypatch-style swap in test
            import agent.luna_digest_v2_batch as batch_mod
            orig_fetch = batch_mod.fetch_catalog_candidates
            batch_mod.fetch_catalog_candidates = lambda *a, **kw: fake_cands
            try:
                # 1 call per doc (no facts/views -> no review call); conservative guard (calls_used + 2 > max_calls) stops after 2 docs when max_calls=3.
                res = run_batch(
                    work_dir=td_p / "work",
                    max_docs=5,
                    max_calls=3,
                    apply_db=False,
                    transport=fake_transport,
                    store=FakeStore(),
                )
                # Parallel workers=2 processes all 3 docs cleanly when budget allows.
                res_par = run_batch(
                    work_dir=td_p / "work_par",
                    max_docs=5,
                    max_calls=12,
                    workers=2,
                    apply_db=False,
                    transport=fake_transport,
                    store=FakeStore(),
                )
            finally:
                batch_mod.fetch_catalog_candidates = orig_fetch

            self.assertEqual(res["docs_processed"], 2)
            self.assertEqual(res["calls_used"], 2)
            self.assertEqual(res_par["docs_processed"], 3)
            self.assertEqual(res_par["calls_used"], 3)


if __name__ == "__main__":
    unittest.main()
