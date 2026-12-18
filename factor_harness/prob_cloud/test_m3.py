from __future__ import annotations

import unittest

import numpy as np
import pandas as pd

from factor_harness.prob_cloud.m3 import (
    build_fixed, dgp_fits, make_design, month_schedule, restricted_sim, run_rolling, shape_stats,
)
from factor_harness.prob_cloud.stats import fit_full


def synthetic_dataset(n_days: int = 260, n_sym: int = 12, seed: int = 0) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    days = pd.bdate_range("2025-03-20", periods=n_days).strftime("%Y-%m-%d")
    rows = []
    XS = rng.normal(size=(n_days, n_sym)) * 0.5
    XM = rng.normal(size=(n_days, n_sym)) * 0.5
    for t in range(n_days):
        for j in range(n_sym):
            rows.append({
                "symbol": f"S{j}", "d": t, "trading_day": days[t], "sector": "A" if j % 2 else "B",
                "X_S": XS[t, j], "X_M": XM[t, j], "X_U": rng.normal() * 0.3, "X_blind": XS[t, j] * 0.5,
                **{f"blind_lag_{l}": rng.normal() * 0.2 for l in (0, 5, 10, 20)},
                "sigma": 0.01, "r5_prev_z": rng.normal(), "r20_prev_z": rng.normal(),
                "log_N_blind": 1.0, "daily_share": 0.5, "hedged_share": 0.1, "N_blind": 3,
                "disp_blind": abs(rng.normal()), "range_share": 0.1, "two_sided_share": 0.0,
                "S_prod": rng.normal(), "n_fresh_src_conflict": 0,
                "mature_d_k2": t + 20, "mature_d_k1": t + 5,
            })
    df = pd.DataFrame(rows)
    M = np.array([[0.20, 0.05], [0.05, 0.20]])
    eps = rng.normal(size=(len(df), 2))
    Z = df[["X_S", "X_M"]].to_numpy() @ M + eps
    df["z_k1"], df["z_k2"] = Z[:, 0], Z[:, 1]
    df["q_k1"], df["q_k2"] = Z[:, 0] / np.sqrt(5), Z[:, 1] / np.sqrt(15)
    # right-censoring like real labels
    df.loc[df["d"] > n_days - 21, ["z_k1", "z_k2"]] = np.nan
    return df


class M3PipelineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.D = make_design(synthetic_dataset())
        cls.months, cls.scores = run_rolling(cls.D)

    def test_purge_every_boundary(self) -> None:
        for m, c, tr, sc in month_schedule(self.D):
            self.assertTrue((self.D.mat_k2[tr] < c).all())
            self.assertTrue((self.D.d[sc] >= c).all())
            self.assertTrue(np.all(self.D.df["trading_day"].to_numpy()[sc].astype(str) >= m))
            self.assertGreaterEqual(len(np.unique(self.D.d[tr])), 60)

    def test_scores_complete(self) -> None:
        s = self.scores
        for c in ("mse_Clim", "mse_Wonly", "mse_B0", "mse_B1", "mse_B2", "mse_B3", "mse_C1", "crps_C1cal", "crps_C2"):
            self.assertTrue(np.isfinite(s[c]).all(), c)
        # C1 recovers the shape on a strong synthetic signal
        self.assertGreater(shape_stats(self.months)["Q_bar"], 0)

    def test_fixed_design_reproduces_fit(self) -> None:
        fx = build_fixed(self.D, self.months)
        m = self.months[-1]
        M_fx = (fx.K[-1] @ self.D.Y[m.train_rows])[fx.p_c:]
        np.testing.assert_allclose(M_fx, m.fits["C1"].M, atol=1e-8)

    def test_restricted_sim_runs_and_centres(self) -> None:
        fx = build_fixed(self.D, self.months)
        dg = dgp_fits(self.D, self.months)
        rows, base, resid = dg["Q"]
        dist = restricted_sim(self.D, fx, base, rows, resid, "Q", 49, 20, seed=1)
        obs = shape_stats(self.months)["Q_bar"]
        self.assertLess(dist.mean(), obs)   # rank-1 null sits below a strong true shape


if __name__ == "__main__":
    unittest.main()
