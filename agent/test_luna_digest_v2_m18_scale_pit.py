"""M18 P0 + P1 unit tests: strict source_available_at 20:55 PIT cutoff, NHCI zero-leakage & O(1) author cache."""
from __future__ import annotations

import csv
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf

from agent import luna_digest_v2_labels as labels
from agent.luna_digest_v2_labels import (
    buckets_to_daily_factor_csv,
    compute_effective_trading_day,
    enrich_view_labels,
    extract_report_identity,
    reset_author_cache_memory,
    resolve_institution_from_cert,
    views_to_event_csv,
)
from agent.luna_digest_v2_web import group_views_by_product_date
from agent.nhci_backtest import compute_nhci_backtest, load_nhci_weights
from agent.paths import ROOT


class SourceAvailableAtPointInTimeTests(unittest.TestCase):
    def test_exact_2055_boundaries_delayed_and_weekend_uploads(self):
        # Thursday 2026-11-26 -> Friday 2026-11-27 -> Monday 2026-11-30 -> Tuesday 2026-12-01.
        # 1. Before 20:55 on Thu 2026-11-26 -> eligible for Fri 2026-11-27 (Thu 21:00 night session).
        before_cut = {
            "report_date": "2026-11-26",
            "doc_report_date": "2026-11-26",
            "pdf_created_at": "2026-11-26T16:00:00+08:00",
            "source_available_at": "2026-11-26T20:54:59+08:00",
            "target_product": "螺纹钢",
            "stance_type": "price_outlook",
        }
        e_before = enrich_view_labels(before_cut)
        self.assertEqual(e_before["effective_trading_day"], "2026-11-27")
        self.assertEqual(e_before["decision_ts"], "2026-11-26T20:54:59+08:00")
        self.assertEqual(e_before["available_at"], "2026-11-26T20:54:59+08:00")
        self.assertEqual(e_before["time_precision"], "source_available_utc8")
        self.assertTrue(e_before["before_2100_night_cutoff"])

        # 2. Exactly at 20:55:00 on Thu 2026-11-26 -> misses Thu 21:00 night session -> Mon 2026-11-30!
        at_cut = {**before_cut, "source_available_at": "2026-11-26T20:55:00+08:00"}
        e_at = enrich_view_labels(at_cut)
        self.assertEqual(e_at["effective_trading_day"], "2026-11-30")
        self.assertFalse(e_at["before_2100_night_cutoff"])

        # 3. After 20:55 (21:05+08:00) on Thu 2026-11-26 -> MUST NOT leak into 2026-11-26 or 2026-11-27!
        after_cut = {**before_cut, "source_available_at": "2026-11-26T21:05:00+08:00"}
        e_after = enrich_view_labels(after_cut)
        self.assertEqual(e_after["effective_trading_day"], "2026-11-30")
        self.assertFalse(e_after["before_2100_night_cutoff"])

        # 4. Delayed upload: titled 2026-11-26, PDF created 2026-11-26 16:00, uploaded 2026-11-27 09:30+08:00!
        # Must use authoritative source_available_at (2026-11-27 09:30), NEVER earlier title/PDF date!
        delayed = {
            **before_cut,
            "source_available_at": "2026-11-27T09:30:00+08:00",
            "run_updated_at": "2026-11-30T03:00:00+08:00",  # historical backfill time must not corrupt available_at!
        }
        e_delayed = enrich_view_labels(delayed)
        self.assertEqual(e_delayed["decision_ts"], "2026-11-27T09:30:00+08:00")
        self.assertEqual(e_delayed["available_at"], "2026-11-27T09:30:00+08:00")
        self.assertEqual(e_delayed["effective_trading_day"], "2026-11-30")

        # 5. Weekend uploads (Sat 2026-11-28, Sun 2026-11-29) -> Mon 2026-11-30 night already traded Fri night -> Tue 2026-12-01!
        for ts in ("2026-11-28T14:00:00+08:00", "2026-11-29T23:26:39+08:00"):
            self.assertEqual(
                compute_effective_trading_day({"report_date": "2026-11-27", "source_available_at": ts}),
                "2026-12-01",
            )

        # 6. UTC input converts accurately to Asia/Shanghai before checking 20:55!
        # 12:54:59Z == 20:54:59+08:00 (<20:55 -> Fri 2026-11-27); 12:55:00Z == 20:55:00+08:00 (>=20:55 -> Mon 2026-11-30).
        self.assertEqual(
            compute_effective_trading_day({"report_date": "2026-11-26", "source_available_at": "2026-11-26T12:54:59Z"}),
            "2026-11-27",
        )
        self.assertEqual(
            compute_effective_trading_day({"report_date": "2026-11-26", "source_available_at": "2026-11-26T12:55:00Z"}),
            "2026-11-30",
        )

        # 7. NULL fallback for IMA rows preserves exact existing pdf_created_at / doc_report_date behavior.
        ima_row = {
            "report_date": "2026-11-26",
            "doc_report_date": "2026-11-26",
            "pdf_created_at": "2026-11-26T17:30:00+08:00",
            "source_available_at": None,
            "target_product": "螺纹钢",
            "stance_type": "price_outlook",
        }
        e_ima = enrich_view_labels(ima_row)
        self.assertEqual(e_ima["effective_trading_day"], "2026-11-27")
        self.assertEqual(e_ima["time_precision"], "pdf_sec_utc8")
        self.assertIsNone(e_ima["source_available_at"])

    def test_nhci_backtest_zero_leakage_across_source_available_at_boundaries_and_holidays(self):
        days = ["2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]
        symbols = {c["symbol"] for c in load_nhci_weights()["constituents"]}
        prices = {s: {d: {"ret": 0.02 if s == "RB" else 0.0} for d in days} for s in symbols}

        def run_single_report(report_date: str, source_available_at: str) -> dict[str, dict]:
            mat = group_views_by_product_date([
                {
                    "item_id": "v1",
                    "pdf_sha256": "a" * 64,
                    "report_date": report_date,
                    "doc_report_date": report_date,
                    "pdf_created_at": f"{report_date}T15:00:00+08:00",
                    "source_available_at": source_available_at,
                    "institution": "永安期货",
                    "target_product": "螺纹钢",
                    "products": ["螺纹钢"],
                    "stance_type": "price_outlook",
                    "topic_slot": "price",
                    "price_implication": "bullish",
                    "conviction": "strong",
                    "horizon_bucket": "short_term",
                    "attribution_kind": "author",
                    "review_status": "code_validated",
                    "statement": "螺纹钢短期偏强",
                },
                # Add 2 prior days so EMA20 min_periods=3 activates strictly on the 3rd report!
                {
                    "item_id": "v_p1",
                    "pdf_sha256": "b" * 64,
                    "report_date": "2026-11-23",
                    "doc_report_date": "2026-11-23",
                    "source_available_at": "2026-11-23T16:00:00+08:00",
                    "institution": "永安期货",
                    "target_product": "螺纹钢",
                    "products": ["螺纹钢"],
                    "stance_type": "price_outlook",
                    "topic_slot": "price",
                    "price_implication": "bullish",
                    "conviction": "strong",
                    "horizon_bucket": "short_term",
                    "attribution_kind": "author",
                    "review_status": "code_validated",
                    "statement": "螺纹钢偏强",
                },
                {
                    "item_id": "v_p2",
                    "pdf_sha256": "c" * 64,
                    "report_date": "2026-11-24",
                    "doc_report_date": "2026-11-24",
                    "source_available_at": "2026-11-24T16:00:00+08:00",
                    "institution": "永安期货",
                    "target_product": "螺纹钢",
                    "products": ["螺纹钢"],
                    "stance_type": "price_outlook",
                    "topic_slot": "price",
                    "price_implication": "bullish",
                    "conviction": "strong",
                    "horizon_bucket": "short_term",
                    "attribution_kind": "author",
                    "review_status": "code_validated",
                    "statement": "螺纹钢偏强",
                },
            ])
            # Also confirm CSV exports carry PIT columns accurately.
            daily_csv = list(csv.DictReader(io.StringIO(buckets_to_daily_factor_csv(mat["buckets"]))))
            ev_csv = list(csv.DictReader(io.StringIO(views_to_event_csv(mat["views"]))))
            b26 = next(r for r in daily_csv if r["trade_date"] == report_date)
            self.assertEqual(b26["source_available_at_max"], source_available_at)
            self.assertTrue(any(r["source_available_at"] == source_available_at for r in ev_csv))

            with patch("agent.nhci_backtest.load_roll_adjusted_returns", return_value=(days, prices)):
                bt = compute_nhci_backtest(mat, {}, window_days=len(days))
            return {r["trading_day"]: r for r in bt["daily"]}

        # Case A: Report titled 2026-11-26, uploaded 2026-11-26 20:54:59+08:00 -> active starting 2026-11-27 (NOT 2026-11-26!).
        by_a = run_single_report("2026-11-26", "2026-11-26T20:54:59+08:00")
        self.assertEqual(by_a["2026-11-26"]["active_weight"], 0.0)
        self.assertGreater(by_a["2026-11-27"]["active_weight"], 0.0)

        # Case B: Report titled 2026-11-26, uploaded 2026-11-26 21:05:00+08:00 -> MUST NOT leak into 2026-11-26 OR 2026-11-27!
        by_b = run_single_report("2026-11-26", "2026-11-26T21:05:00+08:00")
        self.assertEqual(by_b["2026-11-26"]["active_weight"], 0.0)
        self.assertEqual(by_b["2026-11-27"]["active_weight"], 0.0)
        self.assertGreater(by_b["2026-11-30"]["active_weight"], 0.0)

        # Case C: Report titled 2026-11-26, delayed upload 2026-11-27 09:30:00+08:00 -> MUST NOT leak into 2026-11-26 OR 2026-11-27!
        by_c = run_single_report("2026-11-26", "2026-11-27T09:30:00+08:00")
        self.assertEqual(by_c["2026-11-26"]["active_weight"], 0.0)
        self.assertEqual(by_c["2026-11-27"]["active_weight"], 0.0)
        self.assertGreater(by_c["2026-11-30"]["active_weight"], 0.0)

        # Case D: Weekend upload 2026-11-28 14:00+08:00 -> MUST NOT leak into Mon 2026-11-30!
        by_d = run_single_report("2026-11-27", "2026-11-28T14:00:00+08:00")
        self.assertEqual(by_d["2026-11-27"]["active_weight"], 0.0)
        self.assertEqual(by_d["2026-11-30"]["active_weight"], 0.0)
        self.assertGreater(by_d["2026-12-01"]["active_weight"], 0.0)

        # Case E: Holiday gap (Sep 30 -> Oct 8) — report uploaded Sep 30 21:05+08:00 MUST NOT leak into Oct 8!
        hol_days = ["2026-09-30", "2026-10-08", "2026-10-09"]
        hol_prices = {s: {d: {"ret": 0.02 if s == "CU" else 0.0} for d in hol_days} for s in symbols}
        hol_pt = {
            "report_date": "2026-09-30",
            "effective_trading_day": compute_effective_trading_day({"source_available_at": "2026-09-30T21:05:00+08:00"}),
            "source_available_at_max": "2026-09-30T21:05:00+08:00",
            "norm_signal": 0.8,
            "gate_long": 1.4,
        }
        with patch("agent.nhci_backtest.load_roll_adjusted_returns", return_value=(hol_days, hol_prices)):
            bt_hol = compute_nhci_backtest({"factor_series": {"铜": [hol_pt]}}, {}, window_days=3)
        by_hol = {r["trading_day"]: r for r in bt_hol["daily"]}
        self.assertEqual(by_hol["2026-10-08"]["active_weight"], 0.0)
        self.assertGreater(by_hol["2026-10-09"]["active_weight"], 0.0)

    def test_nhci_mixed_hibor_ima_bucket_across_holiday_uses_max_timestamp(self):
        # Mixed Hibor (18:00 < 20:55) + IMA (21:15 > 20:55) in the same (螺纹钢, 2026-09-30) bucket:
        # source_available_at_max=18:00 while decision_ts_max=21:15 -> MUST NOT leak into post-holiday 2026-10-08!
        hol_days = ["2026-09-29", "2026-09-30", "2026-10-08", "2026-10-09"]
        symbols = {c["symbol"] for c in load_nhci_weights()["constituents"]}
        hol_prices = {s: {d: {"ret": 0.02 if s == "RB" else 0.0} for d in hol_days} for s in symbols}

        mat = group_views_by_product_date([
            # Two prior days so EMA20 activates on 2026-09-30's bucket.
            {
                "item_id": "m_p1", "pdf_sha256": "1" * 64, "report_date": "2026-09-28",
                "source_available_at": "2026-09-28T16:00:00+08:00",
                "institution": "永安期货", "target_product": "螺纹钢", "products": ["螺纹钢"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bullish",
                "conviction": "strong", "horizon_bucket": "short_term", "attribution_kind": "author",
                "review_status": "code_validated", "statement": "偏强",
            },
            {
                "item_id": "m_p2", "pdf_sha256": "2" * 64, "report_date": "2026-09-29",
                "source_available_at": "2026-09-29T16:00:00+08:00",
                "institution": "永安期货", "target_product": "螺纹钢", "products": ["螺纹钢"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bullish",
                "conviction": "strong", "horizon_bucket": "short_term", "attribution_kind": "author",
                "review_status": "code_validated", "statement": "偏强",
            },
            # Mixed 2026-09-30 bucket: Hibor at 18:00 + IMA at 21:15!
            {
                "item_id": "m_hib", "pdf_sha256": "3" * 64, "report_date": "2026-09-30",
                "doc_report_date": "2026-09-30", "source_available_at": "2026-09-30T18:00:00+08:00",
                "institution": "永安期货", "target_product": "螺纹钢", "products": ["螺纹钢"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bullish",
                "conviction": "strong", "horizon_bucket": "short_term", "attribution_kind": "author",
                "review_status": "code_validated", "statement": "偏强",
            },
            {
                "item_id": "m_ima", "pdf_sha256": "4" * 64, "report_date": "2026-09-30",
                "doc_report_date": "2026-09-30", "pdf_created_at": "2026-09-30T21:15:00+08:00",
                "source_available_at": None,
                "institution": "光大期货", "target_product": "螺纹钢", "products": ["螺纹钢"],
                "stance_type": "price_outlook", "topic_slot": "price", "price_implication": "bullish",
                "conviction": "strong", "horizon_bucket": "short_term", "attribution_kind": "author",
                "review_status": "verified", "statement": "偏强",
            },
        ])
        pt30 = next(p for p in mat["factor_series"]["螺纹钢"] if p["report_date"] == "2026-09-30")
        self.assertEqual(pt30["source_available_at_max"], "2026-09-30T18:00:00+08:00")
        self.assertEqual(pt30["decision_ts_max"], "2026-09-30T21:15:00+08:00")

        with patch("agent.nhci_backtest.load_roll_adjusted_returns", return_value=(hol_days, hol_prices)):
            bt = compute_nhci_backtest(mat, {}, window_days=4)
        by_day = {r["trading_day"]: r for r in bt["daily"]}
        # On 2026-10-08 (prev_td=2026-09-30), only 2 prior buckets are eligible (< min_periods=3) -> 0 active weight!
        self.assertEqual(by_day["2026-10-08"]["active_weight"], 0.0)
        # On 2026-10-09 (prev_td=2026-10-08), the 2026-09-30 21:15 bucket becomes legitimately eligible!
        self.assertGreater(by_day["2026-10-09"]["active_weight"], 0.0)

    def test_nhci_delayed_hibor_upload_never_leaks_via_prefolded_ema20(self):
        # On-time bullish reports on 2026-11-23, 2026-11-24, 2026-11-27 + a delayed bearish report
        # dated 2026-11-26 whose source_available_at is 2026-12-03 10:00+08:00.
        # Backtest on 2026-11-30 MUST be 100% identical to running WITHOUT the 2026-12-03 delayed report!
        days = ["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-03", "2026-12-04"]
        symbols = {c["symbol"] for c in load_nhci_weights()["constituents"]}
        prices = {s: {d: {"ret": 0.03 if s == "RB" else 0.0} for d in days} for s in symbols}

        def _row(iid: str, sha: str, rdate: str, sa: str, imp: str) -> dict:
            return {
                "item_id": iid, "pdf_sha256": sha, "report_date": rdate, "doc_report_date": rdate,
                "source_available_at": sa, "institution": "永安期货", "target_product": "螺纹钢",
                "products": ["螺纹钢"], "stance_type": "price_outlook", "topic_slot": "price",
                "price_implication": imp, "conviction": "strong", "horizon_bucket": "short_term",
                "attribution_kind": "author", "review_status": "code_validated", "statement": "观点",
            }

        on_time = [
            _row("v1", "a" * 64, "2026-11-23", "2026-11-23T16:00:00+08:00", "bullish"),
            _row("v2", "b" * 64, "2026-11-24", "2026-11-24T16:00:00+08:00", "bullish"),
            _row("v3", "c" * 64, "2026-11-27", "2026-11-27T16:00:00+08:00", "bullish"),
        ]
        delayed_future = _row("v_delay", "d" * 64, "2026-11-26", "2026-12-03T10:00:00+08:00", "bearish")

        mat_clean = group_views_by_product_date(on_time)
        mat_with_delayed = group_views_by_product_date([*on_time, delayed_future])

        with patch("agent.nhci_backtest.load_roll_adjusted_returns", return_value=(days, prices)):
            bt_clean = compute_nhci_backtest(mat_clean, {}, window_days=len(days))
            bt_delayed = compute_nhci_backtest(mat_with_delayed, {}, window_days=len(days))

        clean_by_day = {r["trading_day"]: r for r in bt_clean["daily"]}
        delayed_by_day = {r["trading_day"]: r for r in bt_delayed["daily"]}

        # Before 2026-12-04 (including 2026-11-30 and 2026-12-03), backtest MUST be 100% identical!
        for td in ("2026-11-27", "2026-11-30", "2026-12-03"):
            self.assertEqual(delayed_by_day[td]["raw_ret"], clean_by_day[td]["raw_ret"])
            self.assertEqual(delayed_by_day[td]["gross_exposure"], clean_by_day[td]["gross_exposure"])
        # On 2026-12-04 (after 2026-12-03 10:00 < 2026-12-03 20:55), the delayed bearish report reduces exposure!
        self.assertLess(delayed_by_day["2026-12-04"]["gross_exposure"], clean_by_day["2026-12-04"]["gross_exposure"])


class AuthorCacheNoFullFileRewriteTests(unittest.TestCase):
    def setUp(self):
        reset_author_cache_memory()
        self.addCleanup(reset_author_cache_memory)

    def test_default_author_cache_never_rewrites_json_file_on_miss(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="m18-ident-") as td:
            pdf = Path(td) / "20261127_永安期货_螺纹钢日报.pdf"
            with pymupdf.open() as doc:
                pg = doc.new_page()
                pg.insert_text(
                    (40, 50),
                    "2026年11月27日\n永安期货研究所 张三 （从业编号F3099999 投资咨询号Z0099999）",
                    fontname="china-s",
                )
                doc.save(pdf)

            with patch.object(labels, "write_json", side_effect=AssertionError("must not rewrite author-cache.json on default path!")):
                ident = extract_report_identity(
                    str(pdf),
                    "1" * 64,
                    title="20261127_永安期货_螺纹钢日报.pdf",
                    db_publishers=["永安期货"],
                    products=["螺纹钢"],
                )
            self.assertEqual(ident["institution"], "永安期货")
            self.assertEqual(ident["analyst_name"], "张三")
            self.assertEqual(ident["analyst_cert"], "F3099999/Z0099999")
            self.assertEqual(ident["doc_report_date"], "2026-11-27")
            # O(1) incremental cert index also resolves institution without rescanning full cache.
            self.assertEqual(resolve_institution_from_cert("Z0099999"), "永安期货")
            # Cached entry with institution=None + analyst_cert recovers institution without lock deadlock.
            with labels._AUTHOR_CACHE_LOCK:
                labels._ensure_author_cache_locked()["3" * 64] = {
                    "institution": None,
                    "analyst_name": "张三",
                    "analyst_cert": "Z0099999",
                    "author_display": "张三",
                    "doc_report_date": "2026-11-27",
                    "pdf_created_at": None,
                }
            rec = extract_report_identity(None, "3" * 64)
            self.assertEqual(rec["institution"], "永安期货")
            self.assertEqual(rec["author_display"], "永安期货 · 张三")

    def test_custom_cache_path_still_works_for_offline_mode(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="m18-ident-file-") as td:
            custom = Path(td) / "custom-cache.json"
            ident = extract_report_identity(
                None,
                "2" * 64,
                title="20261127_光大期货_铜日报.pdf",
                db_publishers=["光大期货"],
                cache_path=custom,
            )
            self.assertEqual(ident["institution"], "光大期货")
            self.assertTrue(custom.is_file())


if __name__ == "__main__":
    unittest.main()
