from __future__ import annotations

from datetime import datetime, timedelta
import math
import unittest

import numpy as np
import pandas as pd

from factor_harness.prob_cloud.events import (
    LOCAL_TZ, TradingCalendar, classify_report_type, resolve_available_at,
)
from factor_harness.prob_cloud.kernel import (
    GROUP_KEY, StateConfig, aggregate_groups, build_batches, build_state_rows, innovation_split,
)
from factor_harness.prob_cloud.labels import (
    build_labels, common_mask, ewma_sigma_prev, forward_window_sum,
)

# Mon 2026-03-02 .. with a holiday gap (no 03-06)
DAYS = ["2026-03-02", "2026-03-03", "2026-03-04", "2026-03-05", "2026-03-09", "2026-03-10"]


def _ts(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=LOCAL_TZ)


class PitClockTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cal = TradingCalendar(DAYS)

    def test_before_and_after_cutoff(self) -> None:
        # before 03-03 20:55 -> usable on 03-04 (cutoff of 03-04 is 03-03 20:55)
        self.assertEqual(DAYS[self.cal.signal_day_index(_ts("2026-03-03T20:54:59"))], "2026-03-04")
        # exactly at the cutoff is excluded (strict <)
        self.assertEqual(DAYS[self.cal.signal_day_index(_ts("2026-03-03T20:55:00"))], "2026-03-05")

    def test_holiday_gap(self) -> None:
        # Thu 03-05 21:00 -> cutoff of 03-09 is 03-05 20:55 (missed) -> 03-10
        self.assertEqual(DAYS[self.cal.signal_day_index(_ts("2026-03-05T21:00:00"))], "2026-03-10")
        # Sat 03-07 -> still 03-10
        self.assertEqual(DAYS[self.cal.signal_day_index(_ts("2026-03-07T10:00:00"))], "2026-03-10")

    def test_beyond_calendar(self) -> None:
        self.assertIsNone(self.cal.signal_day_index(_ts("2026-03-10T10:00:00")))

    def test_tiers(self) -> None:
        sa = _ts("2026-03-03T09:00:00")
        self.assertEqual(resolve_available_at(sa, None, None, None, None, None)[1], "A_source_available_at")
        pc, fs = _ts("2026-03-10T09:00:00"), _ts("2026-03-03T09:00:00")
        t, tier = resolve_available_at(None, pc, fs, None, None, None)
        self.assertEqual(tier, "C_first_seen_at_clamped")
        self.assertEqual(t, fs)
        t, tier = resolve_available_at(None, None, None, None, "2026-03-03", None)
        self.assertEqual(tier, "D_date_only_eod")
        # date-only is conservative: misses the same evening's cutoff
        self.assertEqual(DAYS[self.cal.signal_day_index(t)], "2026-03-05")

    def test_report_type(self) -> None:
        self.assertEqual(classify_report_type("铜期货晨报20260303"), "daily")
        self.assertEqual(classify_report_type("油脂周报：库存回落"), "weekly")
        self.assertEqual(classify_report_type(None), "unknown")


class LabelClockTest(unittest.TestCase):
    def test_end_day_labelling_and_windows(self) -> None:
        # close path 100,101,...: exec_ret_1d[d] = close(d)/close(d-1)-1 labelled at end day d
        days = [f"2026-01-{i:02d}" for i in range(1, 31)]
        close = 100.0 + np.arange(30)
        ret = np.r_[np.nan, close[1:] / close[:-1] - 1.0]
        panel = pd.DataFrame({"trading_day": days, "symbol": "CU", "exec_ret_1d": ret})
        lp = build_labels(panel, days)
        T = 3
        # k1 = T+1..T+5 -> log(close[T+5]/close[T])
        self.assertAlmostEqual(lp.r["k1"][T, 0], math.log(close[T + 5] / close[T]), places=12)
        self.assertAlmostEqual(lp.r["k2"][T, 0], math.log(close[T + 20] / close[T + 5]), places=12)
        # k1 + k2 == log return T -> T+20, windows do not overlap
        self.assertAlmostEqual(lp.r["k1"][T, 0] + lp.r["k2"][T, 0], math.log(close[T + 20] / close[T]), places=12)
        # right-censoring: last 20 signal days have no k2
        self.assertTrue(np.isnan(lp.r["k2"][len(days) - 20, 0]))
        self.assertTrue(np.isfinite(lp.r["k2"][len(days) - 21, 0]))

    def test_missing_row_is_nan_not_zero(self) -> None:
        lr = np.array([[0.01], [0.02], [np.nan], [0.03], [0.04], [0.05], [0.06]])
        s = forward_window_sum(lr, 1, 2)
        self.assertTrue(np.isnan(s[1, 0]))  # covers index 2 (missing)
        self.assertAlmostEqual(s[2, 0], 0.07)

    def test_sigma_uses_only_past(self) -> None:
        rng = np.random.default_rng(0)
        lr = rng.normal(0, 0.01, size=(80, 1))
        s1 = ewma_sigma_prev(lr)
        lr2 = lr.copy()
        lr2[50, 0] = 0.5  # shock on day 50 must not affect sigma[<=50]
        s2 = ewma_sigma_prev(lr2)
        np.testing.assert_allclose(s1[:51], s2[:51])
        self.assertGreater(s2[51, 0], s1[51, 0])

    def test_common_mask_maturity(self) -> None:
        long = pd.DataFrame({"z_k1": [0.1, 0.2, np.nan], "z_k2": [0.1, 0.2, 0.3],
                             "mature_d_k1": [5, 6, 7], "mature_d_k2": [20, 21, 22]})
        self.assertEqual(common_mask(long).tolist(), [True, True, False])
        self.assertEqual(common_mask(long, fit_cutoff_d=21).tolist(), [True, False, False])


def _events(rows: list[dict]) -> pd.DataFrame:
    base = {
        "main_eligible": True, "conv_value": 1.0, "conv_missing": False, "price_implication": "bullish",
        "horizon_end": None, "report_type": "daily", "pdf_sha256": "x", "symbol": "CU", "group": "S",
    }
    out = []
    for r in rows:
        e = {**base, **r}
        e["dir_value"] = {"bullish": 1.0, "bearish": -1.0, "range": 0.0, "two_sided": 0.0, "neutral": 0.0}[e["price_implication"]]
        out.append(e)
    return pd.DataFrame(out)


DAYS20 = [f"d{i:02d}" for i in range(40)]
DIDX = {d: i for i, d in enumerate(DAYS20)}


class StateChainTest(unittest.TestCase):
    def _state(self, ev: pd.DataFrame, cfg: StateConfig = StateConfig()) -> pd.DataFrame:
        b = build_batches(ev, GROUP_KEY, DIDX)
        return build_state_rows(b, GROUP_KEY, len(DAYS20), DAYS20, cfg)

    def test_batch_conflict_is_order_independent(self) -> None:
        rows = [
            {"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d01", "price_implication": "bullish"},
            {"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d01", "price_implication": "bearish"},
        ]
        b1 = build_batches(_events(rows), GROUP_KEY, DIDX)
        b2 = build_batches(_events(rows[::-1]), GROUP_KEY, DIDX)
        self.assertEqual(b1["V"].tolist(), [0.0])
        self.assertEqual(b1["zero_kind"].tolist(), ["conflict"])
        self.assertEqual(b2["V"].tolist(), b1["V"].tolist())

    def test_explicit_flat_vs_conflict(self) -> None:
        b = build_batches(_events([{"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d01", "price_implication": "range"}]), GROUP_KEY, DIDX)
        self.assertEqual(b["zero_kind"].tolist(), ["explicit_flat"])
        self.assertEqual(b["n_range"].tolist(), [1])

    def test_uniform_lifespan_and_reiteration(self) -> None:
        ev = _events([
            {"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d00"},
            {"src_key": "inst:A", "t_avail_ts": 2.0, "signal_day": "d05"},  # reiteration
        ])
        st = self._state(ev)
        self.assertEqual(st["d"].min(), 0)
        self.assertEqual(st["d"].max(), 5 + 20 - 1)  # lifespan restarts from last observation
        row = st[st["d"] == 10].iloc[0]
        self.assertEqual(row["age_obs"], 5)
        self.assertEqual(row["age_changed"], 10)  # reiteration does not refresh last_changed
        self.assertEqual(row["age_first"], 10)

    def test_change_detection(self) -> None:
        ev = _events([
            {"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d00", "conv_value": 1.0},
            {"src_key": "inst:A", "t_avail_ts": 2.0, "signal_day": "d03", "conv_value": 0.5},  # |dV| = 0.5 -> change
        ])
        st = self._state(ev)
        self.assertEqual(st[st["d"] == 4].iloc[0]["age_changed"], 1)

    def test_expiry_then_reentry_resets_first(self) -> None:
        ev = _events([
            {"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d00"},
            {"src_key": "inst:A", "t_avail_ts": 2.0, "signal_day": "d25"},
        ])
        st = self._state(ev)
        self.assertFalse(((st["d"] >= 20) & (st["d"] < 25)).any())
        self.assertEqual(st[st["d"] == 26].iloc[0]["age_first"], 1)

    def test_group_lifespan_ablation(self) -> None:
        ev = _events([{"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d00", "group": "D"}])
        st = self._state(ev, StateConfig(lifespan={"D": 3, "S": 10, "M": 40, "L": 120, "U": 20}))
        self.assertEqual(st["d"].tolist(), [0, 1, 2])

    def test_horizon_end(self) -> None:
        ev = _events([{"src_key": "inst:A", "t_avail_ts": 1.0, "signal_day": "d00", "horizon_end": "d02"}])
        st = self._state(ev)
        self.assertEqual(st["d"].tolist(), [0, 1, 2])


class AggregationTest(unittest.TestCase):
    def test_two_level_weights(self) -> None:
        # source A has S and M states; source B has only S
        state = pd.DataFrame([
            {"src_key": "A", "symbol": "CU", "group": "S", "d": 0, "V": 1.0, "age_obs": 0, "age_changed": 0},
            {"src_key": "A", "symbol": "CU", "group": "M", "d": 0, "V": -1.0, "age_obs": 0, "age_changed": 0},
            {"src_key": "B", "symbol": "CU", "group": "S", "d": 0, "V": 1.0, "age_obs": 0, "age_changed": 0},
        ])
        w = aggregate_groups(state).iloc[0]
        self.assertEqual(w["N"], 2)
        self.assertAlmostEqual(w["X_S"], (0.5 * 1.0 + 1.0 * 1.0) / 2)
        self.assertAlmostEqual(w["X_M"], (0.5 * -1.0) / 2)
        # pooled sum equals per-source equal-weight mean of each source's within-source average
        self.assertAlmostEqual(w["X_S"] + w["X_M"], (0.0 + 1.0) / 2)


class InnovationTest(unittest.TestCase):
    def test_expiry_is_exit_not_negative_revision(self) -> None:
        state = pd.DataFrame([
            {"src_key": "A", "symbol": "CU", "group": "S", "d": 0, "V": 1.0},
            {"src_key": "B", "symbol": "CU", "group": "S", "d": 0, "V": 1.0},
            {"src_key": "B", "symbol": "CU", "group": "S", "d": 5, "V": -1.0},
            {"src_key": "C", "symbol": "CU", "group": "S", "d": 5, "V": 0.5},
        ])
        out = innovation_split(state, GROUP_KEY, lag=5)
        r = out[out["d"] == 5].iloc[0]
        self.assertEqual(r["n_rev"], 1)
        self.assertAlmostEqual(r["I_rev"], -2.0)
        self.assertEqual(r["n_entry"], 1)
        self.assertAlmostEqual(r["entry_mean"], 0.5)
        self.assertEqual(r["n_exit"], 1)
        self.assertAlmostEqual(r["exit_mean"], 1.0)


if __name__ == "__main__":
    unittest.main()
