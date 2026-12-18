"""Pre-registered ablations (PLAN §8.3), descriptive only: point estimates and p_gain.

  round3_spec   : B2/B3/C1 also contain the current horizon-blind state X_blind(T)
  with_L        : long-term group added as a third row of M (Q still uses rows S, M)
  group_lifespan: state chains with S 10 / M 40 / L 120 / U 20 (kernel rebuilt)
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from .events import extract_events, load_trading_calendar
from .kernel import GROUP_LIFESPAN_ABLATION, StateConfig, build_kernel
from .m3 import make_design, run_rolling, shape_stats, test_diff
from .m3_data import build_dataset
from .stats import daily_mean

OUT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-prob-cloud-v1/m3_ablations.json")


def _summ(D, months, scores) -> dict:
    out = {}
    for name, (a, b) in {"H2_gain": ("mse_B3", "mse_C1"), "H1": ("mse_B2", "mse_B3"),
                         "H0": ("mse_Wonly", "mse_B1")}.items():
        _, dd = daily_mean((scores[a] - scores[b]).to_numpy(), scores["d"].to_numpy())
        t = test_diff(dd, seed=5, n_boot=999)
        out[name] = {"mean": t["mean"], "ci95": t["ci95_block20"], "p_block20": t["p_block20"]}
    sh = shape_stats(months)
    out["shape"] = {k: sh[k] for k in ("Q_bar", "P_S_bar", "P_M_bar", "Q_positive_months", "n_months")}
    return out


def run() -> dict:
    df = build_dataset()
    res = {}

    D = make_design(df)
    D.C_main = np.column_stack([D.C_main, df["X_blind"].to_numpy(dtype=float)])
    m, s = run_rolling(D)
    res["round3_spec"] = _summ(D, m, s)

    D = make_design(df)
    D.X_main = np.column_stack([D.X_main, df["X_L"].to_numpy(dtype=float)])
    m, s = run_rolling(D)
    res["with_L"] = _summ(D, m, s)

    cal = load_trading_calendar()
    k = build_kernel(extract_events(), cal.days, StateConfig(lifespan=GROUP_LIFESPAN_ABLATION))
    p = k.panel.set_index(["symbol", "d"])
    df2 = df.copy().set_index(["symbol", "d"])
    for g in ("S", "M", "L", "U"):
        df2[f"X_{g}"] = p[f"X_{g}"].reindex(df2.index).fillna(0.0)
    df2 = df2.reset_index()
    D = make_design(df2)
    m, s = run_rolling(D)
    res["group_lifespan"] = _summ(D, m, s)

    OUT.write_text(json.dumps(res, indent=2, ensure_ascii=False), encoding="utf-8")
    return res


if __name__ == "__main__":  # pragma: no cover
    r = run()
    for k, v in r.items():
        print(k, json.dumps(v))
