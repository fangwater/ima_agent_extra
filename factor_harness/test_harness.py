"""Unit tests for causal PIT enforcement, zero-fill ban, roll-return math, and evaluator invariants."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import unittest
from zoneinfo import ZoneInfo

from factor_harness.evaluator import newey_west_tstat, spearman_ic
from factor_harness.market_data import DailyMarketPoint, MarketPanel, parse_contract_maturity_days
from factor_harness.report_data import resolve_pit_available_at
from factor_harness.state import (
    Block,
    CausalityViolationError,
    Definition,
    FactorState,
    Observation,
    SchemaViolationError,
)

LOCAL_TZ = ZoneInfo("Asia/Shanghai")


class TestFactorHarnessInvariants(unittest.TestCase):
    def _sample_def(self, key: str = "F_test") -> Definition:
        return Definition(
            key=key,
            title="测试因子",
            version="v1",
            family="test",
            category="supply_demand_inventory",
            scope="single_product",
            unit="score",
            source_types=("test",),
            direction_hypothesis=1,
        )

    def test_causality_rejects_same_or_future_timestamp(self) -> None:
        cutoff = datetime(2026, 10, 15, 20, 55, 0, tzinfo=LOCAL_TZ)
        st = FactorState("2026-10-16", "铜", "CU", "有色", cutoff)
        defn = self._sample_def()
        # Exactly at cutoff must raise
        with self.assertRaises(CausalityViolationError):
            st.append(Block((defn,), (Observation.known(0.5, cutoff),)))
        # Strictly after cutoff must raise
        with self.assertRaises(CausalityViolationError):
            st.append(Block((defn,), (Observation.known(0.5, cutoff + timedelta(seconds=1)),)))
        # Strictly before cutoff must succeed
        st.append(Block((defn,), (Observation.known(0.5, cutoff - timedelta(seconds=1)),)))
        self.assertEqual(st.observations["F_test"].value, 0.5)

    def test_zero_fill_ban_and_nan_rejection(self) -> None:
        cutoff = datetime(2026, 10, 15, 20, 55, 0, tzinfo=LOCAL_TZ)
        with self.assertRaises(SchemaViolationError):
            Observation.known(float("nan"), cutoff - timedelta(minutes=1))
        with self.assertRaises(SchemaViolationError):
            Observation.known(float("inf"), cutoff - timedelta(minutes=1))
        with self.assertRaises(SchemaViolationError):
            Observation.missing("")
        obs = Observation.missing("no_eligible_views")
        self.assertIsNone(obs.value)
        self.assertEqual(obs.missing_reason, "no_eligible_views")

    def test_duplicate_key_and_schema_sha(self) -> None:
        cutoff = datetime(2026, 10, 15, 20, 55, 0, tzinfo=LOCAL_TZ)
        d1 = self._sample_def("F_a")
        d2 = self._sample_def("F_b")
        st1 = FactorState("2026-10-16", "铜", "CU", "有色", cutoff)
        st2 = FactorState("2026-10-16", "铝", "AL", "有色", cutoff)
        st1.append(Block((d1, d2), (Observation.known(1.0, cutoff - timedelta(hours=1)), Observation.missing("m"))))
        st2.append(Block((d1, d2), (Observation.missing("m"), Observation.known(-1.0, cutoff - timedelta(hours=1)))))
        self.assertEqual(st1.schema_sha256(), st2.schema_sha256())
        with self.assertRaises(SchemaViolationError):
            st1.append(Block((d1,), (Observation.missing("dup"),)))

    def test_pit_resolution_conservative_eod(self) -> None:
        dt, src = resolve_pit_available_at(None, None, None, "2026-10-15", date(2026, 10, 15))
        self.assertEqual(src, "publish_date_conservative_eod")
        self.assertEqual(dt, datetime(2026, 10, 15, 23, 59, 59, tzinfo=LOCAL_TZ))
        # Must NOT be eligible before 2026-10-15 20:55 night session!
        cutoff = datetime(2026, 10, 15, 20, 55, 0, tzinfo=LOCAL_TZ)
        self.assertGreater(dt, cutoff)

    def test_forward_return_lag0_vs_lag1(self) -> None:
        days = ["2026-10-12", "2026-10-13", "2026-10-14", "2026-10-15"]
        pts = {
            "2026-10-12": DailyMarketPoint("2026-10-12", "CU", 100, 100, 0, None),
            "2026-10-13": DailyMarketPoint("2026-10-13", "CU", 102, 102, 0, 0.02),
            "2026-10-14": DailyMarketPoint("2026-10-14", "CU", 105.06, 105.06, 0, 0.03),
            "2026-10-15": DailyMarketPoint("2026-10-15", "CU", 104.0094, 104.0094, 0, -0.01),
        }
        panel = MarketPanel(
            trading_days=days,
            prev_day={days[i]: days[i - 1] for i in range(1, len(days))},
            day_index={d: i for i, d in enumerate(days)},
            by_sym_day={"CU": pts},
            symbols={"CU"},
        )
        # Signal for 2026-10-13, h=2, lag=0 -> compounds 10-13 (0.02) and 10-14 (0.03)
        r0 = panel.forward_return("CU", "2026-10-13", 2, lag=0)
        self.assertAlmostEqual(r0, 1.02 * 1.03 - 1.0, places=8)
        # Same signal, h=2, lag=1 -> compounds 10-14 (0.03) and 10-15 (-0.01)
        r1 = panel.forward_return("CU", "2026-10-13", 2, lag=1)
        self.assertAlmostEqual(r1, 1.03 * 0.99 - 1.0, places=8)

    def test_contract_maturity_parsing(self) -> None:
        self.assertEqual(parse_contract_maturity_days("cu2612", date(2026, 10, 15)), 61)
        self.assertEqual(parse_contract_maturity_days("SR701", date(2026, 10, 15)), 92)
        self.assertIsNone(parse_contract_maturity_days("cu2609", date(2026, 10, 15)))

    def test_spearman_and_newey_west(self) -> None:
        self.assertAlmostEqual(spearman_ic([1, 2, 3, 4, 5], [10, 20, 30, 40, 50]), 1.0, places=8)
        self.assertAlmostEqual(spearman_ic([1, 2, 3, 4, 5], [50, 40, 30, 20, 10]), -1.0, places=8)
        # Positively autocorrelated series should have smaller NW t-stat than IID t-stat (lag=0)
        ser = [0.05, 0.06, 0.04, 0.05, 0.07, 0.06, 0.04, 0.03, 0.02, 0.01, -0.01, -0.02, 0.01, 0.03, 0.05, 0.06]
        t_iid = newey_west_tstat(ser, lag=0)
        t_nw = newey_west_tstat(ser, lag=4)
        self.assertIsNotNone(t_iid)
        self.assertIsNotNone(t_nw)
        self.assertLess(abs(t_nw), abs(t_iid))

    def test_black76_iv_roundtrip_and_option_parsing(self) -> None:
        from factor_harness.options_flow_data import black76_iv, black76_price, parse_option_contract

        F, K, T, sigma = 80000.0, 82000.0, 0.25, 0.28
        c_px = black76_price(F, K, T, sigma, True)
        p_px = black76_price(F, K, T, sigma, False)
        self.assertAlmostEqual(black76_iv(c_px, F, K, T, True), sigma, places=4)
        self.assertAlmostEqual(black76_iv(p_px, F, K, T, False), sigma, places=4)
        # Below intrinsic value must return None (no arbitrage violation accepted)
        self.assertIsNone(black76_iv(10.0, 80000.0, 70000.0, 0.25, True))

        self.assertEqual(parse_option_contract("cu2701C100000"), ("cu2701", "2701", True, 100000.0))
        self.assertEqual(parse_option_contract("i2701-P-580"), ("i2701", "2701", False, 580.0))
        self.assertEqual(parse_option_contract("SR701C4600"), ("sr701", "701", True, 4600.0))
        self.assertEqual(parse_option_contract("lc2701-C-100000"), ("lc2701", "2701", True, 100000.0))
        self.assertEqual(parse_option_contract("sc2701P415.5"), ("sc2701", "2701", False, 415.5))

    def test_gate3_rejects_persistent_sticky_long_short_book(self) -> None:
        import numpy as np
        import pandas as pd
        from factor_harness.admission_gates import simulate_with_stickiness_audit

        # Synthetic 40-day x 10-symbol panel where first 5 symbols ALWAYS have factor=+1 & positive drift,
        # last 5 ALWAYS have factor=-1 & negative drift -> high total Sharpe, ZERO dynamic switching!
        rows = []
        rng = np.random.default_rng(7)
        for d in range(40):
            day = f"2026-01-{d + 1:02d}"
            for i in range(10):
                sgn = 1.0 if i < 5 else -1.0
                rows.append({
                    "trading_day": day, "symbol": f"S{i}", "sector": "A" if i < 5 else "B",
                    "vol_20d_prev": 0.015,
                    "exec_ret_1d": 0.004 * sgn + float(rng.normal(0, 0.005)),
                    "sticky_fac": sgn + float(rng.normal(0, 0.01)),
                })
        res = simulate_with_stickiness_audit(pd.DataFrame(rows), [("sticky_fac", 1.0)], sizing="ew_linear", horizon=1, lag=0, min_assets=8)
        self.assertGreater(res["pct_sticky_80"], 0.90)
        self.assertGreater(res["mean_stickiness"], 0.90)
        self.assertGreater(res["static_weight_energy"], 0.90)
        self.assertFalse(res["gate3_anti_sticky_pass"])

    def test_gate3_accepts_true_dynamic_switching_alpha(self) -> None:
        import numpy as np
        import pandas as pd
        from factor_harness.admission_gates import simulate_with_stickiness_audit

        # Synthetic 60-day x 10-symbol panel where signals dynamically flip every 5 days across ALL symbols
        # (zero average static position in every commodity, genuine dynamic timing alpha!)
        rows = []
        rng = np.random.default_rng(11)
        for d in range(60):
            day = f"2026-01-{d + 1:02d}"
            phase = 1.0 if ((d // 5) % 2 == 0) else -1.0
            for i in range(10):
                sgn = phase * (1.0 if (i % 2 == 0) else -1.0)
                rows.append({
                    "trading_day": day, "symbol": f"S{i}", "sector": "A" if i < 5 else "B",
                    "vol_20d_prev": 0.015,
                    "exec_ret_1d": 0.006 * sgn + float(rng.normal(0, 0.005)),
                    "dyn_fac": sgn + float(rng.normal(0, 0.05)),
                })
        res = simulate_with_stickiness_audit(pd.DataFrame(rows), [("dyn_fac", 1.0)], sizing="ew_linear", horizon=1, lag=0, min_assets=8)
        self.assertLess(res["mean_stickiness"], 0.25)
        self.assertLess(res["pct_sticky_80"], 0.10)
        self.assertGreater(res["dynamic_switching_sharpe"], 2.0)
        self.assertTrue(res["gate3_anti_sticky_pass"])

    def test_raw_signal_one_sidedness_detector(self) -> None:
        import pandas as pd
        from factor_harness.admission_gates import evaluate_raw_signal_one_sidedness

        rows = []
        for d in range(20):
            for i in range(12):
                rows.append({
                    "trading_day": f"2026-01-{d + 1:02d}",
                    "all_bull": 1.0 if i < 11 else -1.0,
                    "balanced": 1.0 if i < 6 else -1.0,
                })
        df = pd.DataFrame(rows)
        r_bull = evaluate_raw_signal_one_sidedness(df, "all_bull")
        r_bal = evaluate_raw_signal_one_sidedness(df, "balanced")
        self.assertEqual(r_bull["pct_days_broad_one_sided"], 1.0)
        self.assertEqual(r_bal["pct_days_broad_one_sided"], 0.0)


if __name__ == "__main__":
    unittest.main()
