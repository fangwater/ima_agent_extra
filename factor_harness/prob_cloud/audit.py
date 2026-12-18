"""M1 return-free audit (PLAN §13.3). Reads events, states and label *availability* only.

No return values, no model fits, no loss computations are touched here.
"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from .events import EVENTS_META, LOCAL_TZ, extract_events, load_trading_calendar
from .kernel import GROUPS, GROUP_KEY, StateConfig, UNIFORM_LIFESPAN, build_kernel
from .labels import build_labels, load_market_panel

OUT_DIR = Path("/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/research/view-prob-cloud-v1")


def _q(s: pd.Series, qs=(0.1, 0.25, 0.5, 0.75, 0.9)) -> dict[str, float]:
    if len(s) == 0:
        return {}
    return {f"p{int(q * 100)}": float(s.quantile(q)) for q in qs} | {"mean": float(s.mean())}


def _hhi(counts: pd.Series) -> float:
    p = counts / counts.sum()
    return float((p ** 2).sum())


def run_audit() -> dict[str, Any]:
    cal = load_trading_calendar()
    days = cal.days
    ev = extract_events()
    elig = ev[ev["main_eligible"]].copy()
    elig["month"] = elig["signal_day"].str.slice(0, 7)
    res: dict[str, Any] = {"generated_at": datetime.now(LOCAL_TZ).isoformat()}
    if EVENTS_META.exists():
        res["events_meta"] = json.loads(EVENTS_META.read_text(encoding="utf-8"))

    # --- PIT tiers and exclusions ------------------------------------------------
    res["pit_tiers"] = ev.groupby("pit_tier").size().sort_values(ascending=False).to_dict()
    res["pit_tiers_eligible"] = elig.groupby("pit_tier").size().sort_values(ascending=False).to_dict()
    res["exclusion_reasons"] = ev["exclusion_reason"].fillna("MAIN").value_counts().to_dict()
    res["horizon_group_vs_raw_bucket"] = (
        elig.groupby(["horizon_group", elig["horizon_bucket_raw"].fillna("NULL")]).size()
        .rename("n").reset_index().sort_values("n", ascending=False).head(30).to_dict("records")
    )
    res["signal_day_range"] = [elig["signal_day"].min(), elig["signal_day"].max()]

    kout = build_kernel(ev, days, StateConfig())
    sg, sb, panel = kout.state_group, kout.state_blind, kout.panel

    # 1. counts per group
    items: dict[str, Any] = {}
    g1 = {}
    for g in GROUPS:
        g1[g] = {
            "events_all_rows": int((ev["group"] == g).sum()),
            "events_eligible": int((elig["group"] == g).sum()),
            "batches_after_dedup": int((kout.batches_group["group"] == g).sum()),
            "state_days": int((sg["group"] == g).sum()),
        }
    g1["_blind"] = {"batches_after_dedup": int(len(kout.batches_blind)), "state_days": int(len(sb))}
    g1["_dropped_unknown_only_batches"] = int(kout.batches_group.attrs.get("dropped_unknown_only_batches", 0))
    items["1_counts_by_group"] = g1

    # 2. coverage per group
    items["2_coverage_by_group"] = {
        g: {
            "sources": int(sg.loc[sg["group"] == g, "src_key"].nunique()),
            "institutions_events": int(elig.loc[elig["group"] == g, "institution"].nunique()),
            "symbols": int(sg.loc[sg["group"] == g, "symbol"].nunique()),
            "signal_days_with_state": int(sg.loc[sg["group"] == g, "d"].nunique()),
            "symbol_days_with_state": int(sg.loc[sg["group"] == g, ["symbol", "d"]].drop_duplicates().shape[0]),
        }
        for g in GROUPS
    }

    # 3. institution x report type x group
    ct = pd.crosstab(elig["report_type"], elig["group"])
    items["3_report_type_by_group"] = ct.to_dict()
    items["3_report_type_share_within_group"] = (ct / ct.sum()).round(4).to_dict()
    inst_groups = elig.groupby("institution")["group"].nunique()
    items["3_institutions_by_n_groups"] = inst_groups.value_counts().sort_index().to_dict()

    # 4. state ages
    items["4_state_age"] = {
        g: {
            "age_obs": _q(sg.loc[sg["group"] == g, "age_obs"]),
            "age_changed": _q(sg.loc[sg["group"] == g, "age_changed"]),
            "age_first": _q(sg.loc[sg["group"] == g, "age_first"]),
        }
        for g in GROUPS
    }
    b = kout.batches_group.sort_values(list(GROUP_KEY) + ["d"])
    gap = b.groupby(list(GROUP_KEY))["d"].diff().dropna()
    items["4_update_gap_trading_days"] = _q(gap)

    # 5. concentration and cross-group overlap
    items["5_source_hhi_by_group"] = {
        g: _hhi(elig.loc[elig["group"] == g, "src_key"].value_counts()) for g in GROUPS
        if (elig["group"] == g).any()
    }
    items["5_top_source_share_by_group"] = {
        g: float(elig.loc[elig["group"] == g, "src_key"].value_counts(normalize=True).iloc[0]) for g in GROUPS
        if (elig["group"] == g).any()
    }
    per_src_day = sg.groupby(["src_key", "symbol", "d"])["group"].nunique()
    items["5_source_symbol_days_with_multi_groups_share"] = float((per_src_day >= 2).mean())
    sets = {g: set(sg.loc[sg["group"] == g, "src_key"].unique()) for g in ("S", "M", "L", "D")}
    items["5_jaccard_sources"] = {
        f"{a}-{c}": (len(sets[a] & sets[c]) / max(1, len(sets[a] | sets[c])))
        for a, c in [("S", "M"), ("S", "L"), ("M", "L"), ("S", "D")]
    }

    # 6. two-level vs within-group equal weight direction disagreement
    alt = sg.groupby(["symbol", "d", "group"])["V"].mean().unstack("group").fillna(0.0)
    pooled_alt = alt.sum(axis=1)
    p = panel.set_index(["symbol", "d"])
    pooled_two = p[[f"X_{g}" for g in GROUPS]].sum(axis=1).reindex(pooled_alt.index)
    both = (pooled_alt != 0) & (pooled_two != 0)
    items["6_opposite_sign_share_two_level_vs_group_equal"] = float(
        (np.sign(pooled_alt[both]) != np.sign(pooled_two[both])).mean()
    )

    # 7. L2 exchangeable cells (source x symbol x month x report type), explicit groups only
    ex = elig[elig["group"].isin(["S", "M", "L", "D"])]
    cell = ["src_key", "symbol", "month", "report_type"]
    ng = ex.groupby(cell)["group"].transform("nunique")
    pshare = ex.groupby(cell)["group"].value_counts(normalize=True).rename("p").reset_index()
    exp_change = pshare.assign(p2=lambda x: x["p"] ** 2).groupby(cell)["p2"].sum().rsub(1.0)
    w = ex.groupby(cell).size()
    items["7_L2"] = {
        "explicit_events": int(len(ex)),
        "events_in_exchangeable_cells_share": float((ng >= 2).mean()),
        "expected_label_change_share": float((exp_change * w).sum() / w.sum()),
        "exchangeable_cells": int((exp_change > 0).sum()),
        "S_M_only_events_in_cells_with_both": float(
            ex[ex["group"].isin(["S", "M"])].groupby(cell)["group"].transform(lambda s: s.nunique() == 2).mean()
        ),
    }

    # 8. L3 same report, same symbol, >=2 groups ; S/M conflicts
    rep = ex.groupby(["pdf_sha256", "symbol"])
    multi = rep["group"].nunique()
    sm = ex[ex["group"].isin(["S", "M"])].groupby(["pdf_sha256", "symbol", "group"])["dir_value"].mean().unstack("group")
    sm = sm.dropna()
    conflict = sm[(np.sign(sm["S"]) * np.sign(sm["M"])) < 0]
    items["8_L3"] = {
        "report_symbol_pairs": int(len(multi)),
        "pairs_with_multi_groups": int((multi >= 2).sum()),
        "pairs_with_S_and_M": int(len(sm)),
        "pairs_with_S_M_opposite_direction": int(len(conflict)),
        "reports_with_S_M_conflict": int(conflict.index.get_level_values(0).nunique()),
        "institutions_with_S_M_conflict": int(
            elig[elig["pdf_sha256"].isin(conflict.index.get_level_values(0))]["institution"].nunique()
        ),
    }

    # E2 coverage on the state panel
    Xs, Xm = p["X_S"], p["X_M"]
    opp = (Xs != 0) & (Xm != 0) & (np.sign(Xs) != np.sign(Xm))
    items["E2_conflict_symbol_days"] = {
        "symbol_days_with_S_and_M": int(((Xs != 0) & (Xm != 0)).sum()),
        "symbol_days_opposite": int(opp.sum()),
        "distinct_days_opposite": int(p[opp].index.get_level_values("d").nunique()),
        "symbols_opposite": int(p[opp].index.get_level_values("symbol").nunique()),
    }

    # 9. feature correlation / conditioning
    cols = [f"X_{g}" for g in GROUPS] + ["X_blind"]
    F = p[cols].fillna(0.0)
    F = F[(F != 0).any(axis=1)]
    corr = F.corr()
    Z = (F - F.mean()) / F.std(ddof=0).replace(0, 1)
    sv = np.linalg.svd(Z.to_numpy(), compute_uv=False)
    pr = sv ** 2 / (sv ** 2).sum()
    items["9_features"] = {
        "rows": int(len(F)),
        "corr": corr.round(3).to_dict(),
        "condition_number": float(sv[0] / sv[-1]) if sv[-1] > 0 else float("inf"),
        "effective_rank_entropy": float(np.exp(-(pr * np.log(pr + 1e-300)).sum())),
        "nonzero_share": (F != 0).mean().round(4).to_dict(),
    }

    # 10. label availability (existence only) and warm-up
    mkt, mdays = load_market_panel()
    lp = build_labels(mkt, mdays)
    avail = np.isfinite(lp.z["k1"]) & np.isfinite(lp.z["k2"])
    day_has = avail.any(axis=1)
    last_full = mdays[int(np.flatnonzero(day_has)[-1])] if day_has.any() else None
    first_state = days[int(sg["d"].min())] if len(sg) else None
    eligible_days = [d for d in mdays if d >= (elig["signal_day"].min() or "")]
    items["10_labels_and_warmup"] = {
        "market_calendar": [mdays[0], mdays[-1], len(mdays)],
        "last_signal_day_with_k1_k2": last_full,
        "signal_days_with_any_k1_k2_after_first_event": int(sum(day_has[mdays.index(d)] for d in eligible_days)),
        "symbol_days_with_k1_k2_after_first_event": int(avail[mdays.index(eligible_days[0]):].sum()) if eligible_days else 0,
        "first_state_day": first_state,
        "uniform_lifespan": UNIFORM_LIFESPAN,
        "state_warm_after": days[min(len(days) - 1, int(sg["d"].min()) + UNIFORM_LIFESPAN)] if len(sg) else None,
        "long_group_lifespan_ablation_warm_after": days[min(len(days) - 1, int(sg["d"].min()) + 120)] if len(sg) else None,
        "sigma_min_obs": 20,
    }
    res["items"] = items
    return res


def write_report(res: dict[str, Any]) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "audit_m1.json").write_text(json.dumps(res, ensure_ascii=False, indent=2, default=str), encoding="utf-8")


if __name__ == "__main__":  # pragma: no cover
    r = run_audit()
    write_report(r)
    print(json.dumps(r["items"]["1_counts_by_group"], ensure_ascii=False, indent=1))
