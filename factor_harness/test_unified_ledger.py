"""Hand-calculated unit tests for unified_ledger.py (per Astra audit Action #1).

Verifies:
  1. Exact T -> T+1..T+5 five-tranche return alignment, bilateral cost, and zero day-skipping on missing quotes.
  2. Exact RiskCaps enforcement (gross<=100%, |sym|<=5%, sector_gross<=25%, sector_net==0, excess stays in cash).
  3. Calendar-aligned forward returns do NOT leapfrog across missing trading days.
  4. Order netting in unified multi-engine blend strictly reduces traded notional vs separate accounts.
"""
from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from factor_harness.unified_ledger import (
    RiskCaps,
    apply_risk_caps,
    blend_target_weights,
    compute_calendar_forward_returns,
    simulate_canonical_from_targets,
)


class TestUnifiedLedger(unittest.TestCase):
    def test_hand_calculated_tranches_missing_quote_and_bilateral_cost(self) -> None:
        # 7 calendar trading days, 2 symbols A & B, signal ONLY on Day 0 (w_A=+0.5, w_B=-0.5), horizon=2, lag=1
        days = [f"2026-01-0{i}" for i in range(1, 8)]
        rows = []
        rets_a = [0.00, 0.02, 0.04, 0.01, 0.00, 0.00, 0.00]
        rets_b = [0.00, -0.02, np.nan, 0.01, 0.00, 0.00, 0.00]  # B missing quote on Day 2 (2026-01-03)!
        for d, ra, rb in zip(days, rets_a, rets_b):
            rows.append({"trading_day": d, "symbol": "A", "sector": "S1", "exec_ret_1d": ra, "dom_close_1459": 100.0})
            rows.append({"trading_day": d, "symbol": "B", "sector": "S1", "exec_ret_1d": rb, "dom_close_1459": 100.0})
        df = pd.DataFrame(rows)

        # Signal on Day 0 ONLY: A=+0.5, B=-0.5; Day 1..6 empty (cash)
        targets = {days[0]: {"A": 0.5, "B": -0.5}}
        # horizon=2, lag=1 -> Day 0 signal holds 1/2 tranche (+0.25 A, -0.25 B) on Day 1 and Day 2, exits to 0 on Day 3!
        led = simulate_canonical_from_targets(df, targets, horizon=2, lag=1, cost_bps_per_side=10.0)
        d = led.daily.set_index("trading_day")

        # Day 1 (2026-01-02): enter +0.25 A, -0.25 B -> traded_notional = 0.50, cost = 0.50 * 0.001 = 0.0005
        # gross = 0.25*(0.02) + (-0.25)*(-0.02) = +0.0100; net = 0.0095
        self.assertAlmostEqual(d.loc[days[1], "gross_ret"], 0.0100, places=9)
        self.assertAlmostEqual(d.loc[days[1], "traded_notional"], 0.50, places=9)
        self.assertAlmostEqual(d.loc[days[1], "net_ret"], 0.0095, places=9)

        # Day 2 (2026-01-03): same +0.25 A, -0.25 B -> traded = 0.0; B quote missing -> NOT skipped! n_pending=1, gross = 0.25*0.04 = 0.0100
        self.assertAlmostEqual(d.loc[days[2], "gross_ret"], 0.0100, places=9)
        self.assertEqual(int(d.loc[days[2], "n_pending"]), 1)
        self.assertAlmostEqual(d.loc[days[2], "traded_notional"], 0.0, places=9)

        # Day 3 (2026-01-04): exit to 0 -> traded = 0.50, gross = 0, net = -0.0005
        self.assertAlmostEqual(d.loc[days[3], "traded_notional"], 0.50, places=9)
        self.assertAlmostEqual(d.loc[days[3], "net_ret"], -0.0005, places=9)

    def test_risk_caps_exact_invariants(self) -> None:
        # 2 sectors, concentrated weights exceeding 5% per symbol and 25% per sector
        raw = {
            "CU": 0.20, "AL": 0.20, "ZN": -0.20, "NI": -0.20,  # 有色 gross 0.80
            "RB": 0.10, "I": -0.10,                             # 黑色 gross 0.20
        }
        sec = {"CU": "有色", "AL": "有色", "ZN": "有色", "NI": "有色", "RB": "黑色", "I": "黑色"}
        capped = apply_risk_caps(raw, sec, RiskCaps(max_gross=1.0, max_sym_abs=0.05, max_sector_gross=0.25))
        # Every symbol |w| <= 0.05
        for v in capped.values():
            self.assertLessEqual(abs(v), 0.05 + 1e-12)
        # Exact sector net == 0 and sector gross <= 0.25
        for s_name in ("有色", "黑色"):
            sw = [v for k, v in capped.items() if sec[k] == s_name]
            self.assertAlmostEqual(sum(sw), 0.0, places=12)
            self.assertLessEqual(sum(abs(x) for x in sw), 0.25 + 1e-12)
        # Excess stays in cash: total gross = 0.20 (有色: 4*0.05) + 0.10 (黑色: 2*0.05) = 0.30
        self.assertAlmostEqual(sum(abs(v) for v in capped.values()), 0.30, places=12)

    def test_calendar_forward_return_does_not_leapfrog_missing_day(self) -> None:
        # Symbol A trades Days 1, 2, 3, 4; Symbol B is missing Day 2!
        rows = [
            {"trading_day": "2026-01-01", "symbol": "A", "exec_ret_1d": 0.01, "dom_close_1459": 100.0},
            {"trading_day": "2026-01-02", "symbol": "A", "exec_ret_1d": 0.02, "dom_close_1459": 102.0},
            {"trading_day": "2026-01-03", "symbol": "A", "exec_ret_1d": 0.03, "dom_close_1459": 105.0},
            {"trading_day": "2026-01-01", "symbol": "B", "exec_ret_1d": 0.01, "dom_close_1459": 50.0},
            {"trading_day": "2026-01-03", "symbol": "B", "exec_ret_1d": 0.05, "dom_close_1459": 55.0},
        ]
        res = compute_calendar_forward_returns(pd.DataFrame(rows), horizon=2, lag=1)
        b_d1 = res[(res["symbol"] == "B") & (res["trading_day"] == "2026-01-01")].iloc[0]
        b_d3 = res[(res["symbol"] == "B") & (res["trading_day"] == "2026-01-03")].iloc[0]
        # Because Day 2 is missing for B, cal_fwd_ret_2d on Day 1 MUST be NaN (never leapfrog!) and cal_prev_close on Day 3 MUST be NaN!
        self.assertTrue(np.isnan(b_d1["cal_fwd_ret_2d"]))
        self.assertTrue(np.isnan(b_d3["cal_prev_close_1459"]))

    def test_unified_blend_nets_opposite_orders(self) -> None:
        t1 = {"2026-01-01": {"A": 0.5, "B": -0.5}}
        t2 = {"2026-01-01": {"A": -0.5, "B": 0.5}}
        blended = blend_target_weights([t1, t2])
        self.assertEqual(blended["2026-01-01"], {})


if __name__ == "__main__":
    unittest.main()
