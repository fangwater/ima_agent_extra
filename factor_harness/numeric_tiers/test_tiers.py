from __future__ import annotations

import math
import unittest

import numpy as np
import pandas as pd

from factor_harness.numeric_tiers.tiers import (
    centred, containment, fama_macbeth, studentized_block_bootstrap, v1_frame, v2_frame, width_tiers,
    within_symbol,
)


def _event_frame(paths: np.ndarray, lo, hi, sigma=0.01) -> pd.DataFrame:
    df = pd.DataFrame({f"p{o}": paths[:, i] for i, o in enumerate(range(-6, 21))})
    df["T"] = np.arange(len(paths)) // 3
    df["symbol"] = [f"S{i % 3}" for i in range(len(paths))]
    df["lo"], df["hi"], df["sigma"] = lo, hi, sigma
    df["price_implication"] = "range"
    return df


class ContainmentTest(unittest.TestCase):
    def test_fraction_and_missing(self) -> None:
        P = np.array([[100, 101, 102, 103, 104], [100, np.nan, 100, 100, 100]], dtype=float)
        c = containment(P, np.array([100.5, 99.0]), np.array([103.5, 101.0]))
        self.assertAlmostEqual(c[0], 3 / 5)
        self.assertTrue(np.isnan(c[1]))

    def test_centred_geometry(self) -> None:
        lo, hi = centred(np.array([100.0]), np.array([math.log(1.1)]))
        self.assertAlmostEqual(math.log(hi[0] / lo[0]), math.log(1.1))
        self.assertAlmostEqual(math.sqrt(lo[0] * hi[0]), 100.0)

    def test_v1_analyst_equals_centred_when_centred(self) -> None:
        rng = np.random.default_rng(0)
        paths = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, (30, 27)), axis=1))
        PT = paths[:, 6]
        w = math.log(1.04)
        lo, hi = PT * math.exp(-w / 2), PT * math.exp(w / 2)
        f = v1_frame(_event_frame(paths, lo, hi))
        np.testing.assert_allclose(f["C_analyst"], f["C_centred"])


class V2WindowTest(unittest.TestCase):
    def test_windows_exclude_day_T_return(self) -> None:
        # flat path except a jump on day T (offset 0): neither past nor future RV may see it
        p = np.full((1, 27), 100.0)
        p[0, 6:] = 110.0                       # jump between offset -1 and 0
        p[0, 7:] *= np.exp(np.r_[0.01, 0, 0, 0, 0, np.zeros(15)]).cumprod()   # T+1 return 1%
        p[0, 0:6] *= np.exp(np.r_[0, 0.02, 0, 0, 0, 0]).cumprod()             # a return at offset -5
        df = _event_frame(p, 100.0, 105.0)
        a = v2_frame(df)
        self.assertAlmostEqual(math.exp(a["log_RV"].iloc[0]), math.sqrt(0.01 ** 2 / 5), places=10)
        self.assertAlmostEqual(math.exp(a["log_RVp"].iloc[0]), math.sqrt(0.02 ** 2 / 5), places=10)


class FamaMacBethTest(unittest.TestCase):
    def test_recovers_slope(self) -> None:
        rng = np.random.default_rng(1)
        rows = []
        for T in range(100):
            x = rng.normal(size=30)
            z1, z2 = rng.normal(size=30), rng.normal(size=30)
            y = 0.4 * x + 0.3 * z1 - 0.2 * z2 + rng.normal(0, 0.5, 30)
            rows += [{"T": T, "symbol": f"S{j}", "log_w": x[j], "log_RVp": z1[j], "log_sigma": z2[j], "log_RV": y[j]} for j in range(30)]
        fm = fama_macbeth(pd.DataFrame(rows), ["log_w", "log_RVp", "log_sigma"])
        self.assertAlmostEqual(fm["b"].mean(), 0.4, delta=0.03)

    def test_skips_small_cross_sections(self) -> None:
        df = pd.DataFrame({"T": [0] * 5, "symbol": list("abcde"), "log_w": range(5), "log_RVp": range(5),
                           "log_sigma": range(5), "log_RV": range(5)})
        self.assertEqual(len(fama_macbeth(df, ["log_w", "log_RVp", "log_sigma"])), 0)


class BootstrapTest(unittest.TestCase):
    def test_size_and_power(self) -> None:
        rng = np.random.default_rng(2)
        rej = sum(studentized_block_bootstrap(rng.normal(size=300), 20, 499, s)["p_one_sided"] < 0.05 for s in range(200))
        self.assertLess(rej / 200, 0.10)
        self.assertLess(studentized_block_bootstrap(rng.normal(0.4, 1, 300), 20, 999, 0)["p_one_sided"], 0.01)


class PitTest(unittest.TestCase):
    def test_within_symbol_uses_past_only(self) -> None:
        df = pd.DataFrame({"T": range(30), "symbol": "A", "log_w": np.arange(30.0), "log_RV": 0.0,
                           "log_RVp": 0.0, "log_sigma": 0.0})
        w = within_symbol(df, min_hist=20)
        # at T=20 the expanding mean of T=0..19 is 9.5
        self.assertAlmostEqual(w.loc[w["T"] == 20, "log_w"].iloc[0], 20 - 9.5)

    def test_tiers_use_past_cutpoints(self) -> None:
        rows = [{"T": T, "symbol": f"S{j}", "log_w": float(j), "log_sigma": 0.0, "log_RV": float(j)} for T in range(80) for j in range(9)]
        t = width_tiers(pd.DataFrame(rows), warmup_days=60)
        self.assertEqual(set(t), {"narrow", "mid", "wide"})
        self.assertLess(t["narrow"]["mean_log_RV_over_sigma"], t["wide"]["mean_log_RV_over_sigma"])


if __name__ == "__main__":
    unittest.main()
