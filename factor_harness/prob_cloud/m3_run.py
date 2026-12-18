"""M3 orchestration under the locked PLAN v1.0. Writes research/view-prob-cloud-v1/m3_*.json."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import pickle
from typing import Any

import numpy as np
import pandas as pd

from .events import DATA_DIR, LOCAL_TZ
from .m3 import (
    B_START, WLEN, build_fixed, dgp_fits, make_design, restricted_sim, run_rolling, shape_stats, test_diff,
)
from .m3_data import build_dataset
from .stats import daily_mean, holm, intersection_union_p

OUT = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-prob-cloud-v1")
STATE_PKL = DATA_DIR / "m3_state_v1.pkl"


def _diff_test(scores: pd.DataFrame, a: str, b: str, seed: int, sel=None) -> dict[str, Any]:
    s = scores if sel is None else scores[sel]
    _, dd = daily_mean((s[a] - s[b]).to_numpy(), s["d"].to_numpy())
    return test_diff(dd, seed)


def e2_conflict(D, months, scores: pd.DataFrame) -> dict[str, Any]:
    df = D.df
    out: dict[str, Any] = {}
    recs = []
    for m in months:
        sc = m.score_rows
        xs, xm = D.X_main[sc, 0], D.X_main[sc, 1]
        conf = (xs != 0) & (xm != 0) & (np.sign(xs) != np.sign(xm))
        if not conf.any():
            continue
        rows = sc[conf]
        c1 = m.fits["C1"]
        mu_match = c1.predict(D.C_main[rows], D.X_main[rows])
        mu_swap = c1.predict(D.C_main[rows], D.X_main[rows][:, ::-1])
        mu_b0 = D.C_b0[rows] @ m.fits["B0"]
        tr_abs = np.abs(D.C_b0[m.train_rows, 1])
        near0 = np.abs(D.C_b0[rows, 1]) <= np.quantile(tr_abs, 0.2)
        recs.append(pd.DataFrame({
            "row": rows, "d": D.d[rows], "symbol": D.sym[rows],
            "q1": df["q_k1"].to_numpy()[rows], "q2": df["q_k2"].to_numpy()[rows],
            "z1": D.Y[rows, 0], "z2": D.Y[rows, 1],
            "m1": mu_match[:, 0], "m2": mu_match[:, 1], "s1": mu_swap[:, 0], "s2": mu_swap[:, 1],
            "b1": mu_b0[:, 0], "b2": mu_b0[:, 1], "near0": near0,
            "fresh_same_src": df["n_fresh_src_conflict"].to_numpy()[rows] > 0,
        }))
    if not recs:
        return {"n": 0}
    e = pd.concat(recs, ignore_index=True).sort_values(["symbol", "d"])
    prev_d = e.groupby("symbol")["d"].shift(1)
    e["first_day"] = ~(prev_d == e["d"] - 1)

    def summarise(x: pd.DataFrame) -> dict[str, Any]:
        r: dict[str, Any] = {"n_symbol_days": int(len(x)), "n_days": int(x["d"].nunique()),
                             "n_symbols": int(x["symbol"].nunique())}
        for k, (zc, qc) in enumerate((("z1", "q1"), ("z2", "q2")), start=1):
            for tag, mc in (("matched", f"m{k}"), ("swapped", f"s{k}"), ("B0", f"b{k}")):
                sgn = np.sign(x[mc])
                r[f"k{k}_{tag}_hit"] = float((sgn == np.sign(x[zc]))[sgn != 0].mean()) if (sgn != 0).any() else None
                r[f"k{k}_{tag}_signed_q"] = float((sgn * x[qc]).mean())
                r[f"k{k}_{tag}_mse"] = float(((x[zc] - x[mc]) ** 2).mean())
        return r

    out["all"] = summarise(e)
    out["near_zero_B0"] = summarise(e[e["near0"]])
    out["first_conflict_day"] = summarise(e[e["first_day"]])
    out["fresh_same_source"] = summarise(e[e["fresh_same_src"]])
    out["cross_source_only"] = summarise(e[~e["fresh_same_src"]])
    # date-level paired difference matched vs swapped (MSE), all conflicts
    _, dd = daily_mean(((e["z1"] - e["s1"]) ** 2 + (e["z2"] - e["s2"]) ** 2
                        - (e["z1"] - e["m1"]) ** 2 - (e["z2"] - e["m2"]) ** 2).to_numpy(), e["d"].to_numpy())
    out["matched_vs_swapped_mse_test"] = test_diff(dd, seed=77)
    return out


def main_eval(n_restricted: int = 999) -> dict[str, Any]:
    df = build_dataset()
    D = make_design(df)
    months, scores = run_rolling(D)
    with open(STATE_PKL, "wb") as f:
        pickle.dump({"months": months}, f)
    scores = scores.merge(df[["trading_day"]].reset_index().rename(columns={"index": "row"}), on="row", how="left")
    scores.to_parquet(DATA_DIR / "m3_scores_v1.parquet", index=False)

    res: dict[str, Any] = {"generated_at": datetime.now(LOCAL_TZ).isoformat()}
    res["schedule"] = [{
        "month": m.month, "n_train_dates": m.n_train_dates, "n_train_rows": int(len(m.train_rows)),
        "n_score_dates": m.n_score_dates, "n_score_rows": int(len(m.score_rows)), "lam_mult": m.lam_mult,
        "M_C1": m.fits["C1"].M.round(6).tolist(), "M_B3": m.fits["B3"].M.round(6).tolist(),
        "M_B2": m.fits["B2"].M.round(6).tolist(),
    } for m in months]
    res["coverage"] = {
        "score_rows": int(len(scores)), "score_days": int(scores["d"].nunique()),
        "first_score_day": str(scores["trading_day"].min()), "last_score_day": str(scores["trading_day"].max()),
        "rows_with_any_view": float((D.df.loc[scores["row"], "N_blind"] > 0).mean()),
    }

    # --- hypotheses (MSE in z space, k1 + k2) ---------------------------------
    H: dict[str, Any] = {}
    H["H0_B1_vs_Wonly"] = _diff_test(scores, "mse_Wonly", "mse_B1", 1)
    H["H1_B3_vs_B2"] = _diff_test(scores, "mse_B2", "mse_B3", 2)
    H["H2_gain_C1_vs_B3"] = _diff_test(scores, "mse_B3", "mse_C1", 3)
    H["H3_C2_vs_C1cal_crps"] = _diff_test(scores, "crps_C1cal", "crps_C2", 4)
    desc = {}
    for a, b in [("mse_Clim", "mse_Wonly"), ("mse_Clim", "mse_B0"), ("mse_Clim", "mse_B1"),
                 ("mse_B0", "mse_B1"), ("mse_B1", "mse_B2"), ("mse_Clim", "mse_C1"),
                 ("crps_B2", "crps_B3"), ("crps_B3", "crps_C1"), ("crps_Wonly", "crps_B1")]:
        desc[f"{b}_better_than_{a}"] = _diff_test(scores, a, b, 10)
    res["descriptive_pairs"] = desc
    # --- shape statistics and restricted simulations ---------------------------
    sh = shape_stats(months)
    fx = build_fixed(D, months)
    dg = dgp_fits(D, months)
    sims = {}
    for stat, key in (("Q", "Q_bar"), ("P_S", "P_S_bar"), ("P_M", "P_M_bar")):
        rows, base, resid = dg[stat]
        dist = restricted_sim(D, fx, base, rows, resid, stat, n_restricted, 20, seed={"Q": 101, "P_S": 202, "P_M": 303}[stat])
        sims[stat] = {"obs": sh[key], "p": float(((dist >= sh[key]).sum() + 1) / (len(dist) + 1)),
                      "null_mean": float(dist.mean()), "null_q95": float(np.quantile(dist, 0.95))}
    res["shape"] = sh | {"restricted": sims}

    p_gain = H["H2_gain_C1_vs_B3"]["p_block20"]
    p_h2 = intersection_union_p(p_gain, sims["Q"]["p"], sims["P_S"]["p"], sims["P_M"]["p"])
    holm_adj = holm([H["H1_B3_vs_B2"]["p_block20"], H["H3_C2_vs_C1cal_crps"]["p_block20"]])
    res["decision"] = {
        "p_gain": p_gain, "p_dir": sims["Q"]["p"], "p_S+": sims["P_S"]["p"], "p_M+": sims["P_M"]["p"],
        "p_H2": p_h2, "H2_reject_at_5pct": p_h2 < 0.05,
        "H1_p_holm": float(holm_adj[0]), "H3_p_holm": float(holm_adj[1]),
        "H0_p": H["H0_B1_vs_Wonly"]["p_block20"],
    }
    res["hypotheses"] = H

    # --- B layer stability ------------------------------------------------------
    selB = (scores["trading_day"] >= B_START).to_numpy()
    shB = shape_stats(months, subset={m.month for m in months if m.month >= B_START[:7]})
    res["B_layer"] = {
        "H2_gain": _diff_test(scores, "mse_B3", "mse_C1", 30, selB),
        "H1": _diff_test(scores, "mse_B2", "mse_B3", 31, selB),
        "H3": _diff_test(scores, "crps_C1cal", "crps_C2", 32, selB),
        "H0": _diff_test(scores, "mse_Wonly", "mse_B1", 33, selB),
        "shape": shB,
    }
    gA, gB = H["H2_gain_C1_vs_B3"]["mean"], res["B_layer"]["H2_gain"]["mean"]
    res["B_layer"]["checks"] = {
        "gain_same_sign": bool(np.sign(gA) == np.sign(gB)),
        "Q_same_sign": bool(np.sign(sh["Q_bar"]) == np.sign(shB["Q_bar"])),
        "deterioration_within_tolerance": bool(gB >= -abs(gA)),
    }

    # --- E2 ---------------------------------------------------------------------
    res["E2"] = e2_conflict(D, months, scores)

    # --- H3 auxiliary: dispersion vs |residual| ---------------------------------
    sc = scores.merge(D.df[["disp_blind", "sigma"]].reset_index().rename(columns={"index": "row"}), on="row")
    res["H3_aux_disp_vs_absres"] = {
        "spearman_k1": float(sc[["disp_blind", "abs_res_C1_k1"]].corr("spearman").iloc[0, 1]),
        "spearman_k2": float(sc[["disp_blind", "abs_res_C1_k2"]].corr("spearman").iloc[0, 1]),
    }

    (OUT / "m3_results.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    _ledger(res)
    return res


def _ledger(res: dict[str, Any]) -> None:
    t = res["generated_at"]
    with open(OUT / "trials.jsonl", "a") as f:
        for name, v in list(res["hypotheses"].items()) + [("H2_joint", res["decision"])]:
            f.write(json.dumps({
                "time": t, "trial_type": "preregistered_test", "hypothesis_family": name.split("_")[0],
                "selection_eligible": False, "economic_strategy_id": None, "parent_config_id": "plan-v1.0",
                "config_hash": hashlib.sha256(name.encode()).hexdigest()[:16], "data_segment": "A_rolling_oos",
                "metrics": {k: v[k] for k in v if isinstance(v[k], (int, float, bool))},
            }, ensure_ascii=False, default=str) + "\n")


def size_eval(n_outer: int, n_inner: int, n_boot: int, workers: int, only: list[str] | None = None) -> dict[str, Any]:
    from . import m3_size

    df = build_dataset()
    D = make_design(df)
    months = pickle.load(open(STATE_PKL, "rb"))["months"]
    fx = build_fixed(D, months)
    dg = dgp_fits(D, months)
    rows, _, resid = dg["Q"]
    b3 = dg["_b3"]
    m3_size._setup(D, months, fx, rows, b3.gamma, b3.M, resid,
                   None, None, dg["P_S"][1], dg["P_M"][1], dg["P_S"][2], dg["P_M"][2])
    return m3_size.run_size(n_outer, n_inner, n_boot, workers, out=OUT / "m3_size.json", only=only)


if __name__ == "__main__":  # pragma: no cover
    ap = argparse.ArgumentParser()
    ap.add_argument("stage", choices=["main", "size"])
    ap.add_argument("--n-outer", type=int, default=2000)
    ap.add_argument("--n-inner", type=int, default=199)
    ap.add_argument("--n-boot", type=int, default=499)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--only", nargs="*", default=None)
    a = ap.parse_args()
    if a.stage == "main":
        main_eval()
        print("main stage written (results intentionally not printed before size calibration)")
    else:
        size_eval(a.n_outer, a.n_inner, a.n_boot, a.workers, a.only)
