"""Layer A, steps 2-4: batches, state chains and per-(T, symbol) aggregation (PLAN §4.2-§4.5).

All functions are deterministic and order-independent: events sharing the exact same
`t_avail_ts` and key form one batch; within a signal day, later batches overwrite earlier
ones in `t_avail_ts` order.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

GROUPS = ("S", "M", "L", "D", "U")
UNIFORM_LIFESPAN = 20
GROUP_LIFESPAN_ABLATION = {"D": 3, "S": 10, "M": 40, "L": 120, "U": 20}
CHANGE_THRESHOLD = 0.25

GROUP_KEY = ("src_key", "symbol", "group")
BLIND_KEY = ("src_key", "symbol")


@dataclass(frozen=True)
class StateConfig:
    lifespan: int | Mapping[str, int] = UNIFORM_LIFESPAN
    change_threshold: float = CHANGE_THRESHOLD
    respect_horizon_end: bool = True

    def lifespan_of(self, group: str | None) -> int:
        if isinstance(self.lifespan, int):
            return self.lifespan
        return int(self.lifespan[group or "U"])


# ---------------------------------------------------------------------------
# Batches
# ---------------------------------------------------------------------------

def build_batches(events: pd.DataFrame, key: Sequence[str], day_index: Mapping[str, int]) -> pd.DataFrame:
    """Aggregate events with identical (key, t_avail_ts) into one state update.

    V = mean(dir_value * conv_value) over events with a known direction. Batches with no
    known direction are dropped (they do not refresh the state) and counted by the caller.
    """
    ev = events.loc[events["main_eligible"]].copy()
    ev["d"] = ev["signal_day"].map(day_index).astype("int64")
    known = ev["dir_value"].notna()
    ev["dv"] = np.where(known, ev["dir_value"] * ev["conv_value"], np.nan)
    ev["is_bull"] = (ev["dir_value"] > 0).astype("int64")
    ev["is_bear"] = (ev["dir_value"] < 0).astype("int64")
    ev["is_flat"] = (ev["dir_value"] == 0).astype("int64")
    ev["is_range"] = (ev["price_implication"] == "range").astype("int64")
    ev["is_two_sided"] = (ev["price_implication"] == "two_sided").astype("int64")
    ev["has_known"] = known.astype("int64")
    ev["h_end"] = ev["horizon_end"].fillna("")

    gb_keys = list(key) + ["t_avail_ts", "d"]
    agg = ev.groupby(gb_keys, sort=False).agg(
        V=("dv", "mean"),
        n_events=("dv", "size"),
        n_known=("has_known", "sum"),
        n_bull=("is_bull", "sum"),
        n_bear=("is_bear", "sum"),
        n_flat=("is_flat", "sum"),
        n_range=("is_range", "sum"),
        n_two_sided=("is_two_sided", "sum"),
        conv_missing=("conv_missing", "max"),
        h_end_min=("h_end", "min"),
        h_end_max=("h_end", "max"),
        report_type=("report_type", "first"),
        n_pdfs=("pdf_sha256", "nunique"),
    ).reset_index()
    # explicit end applies only when every event in the batch carried one
    agg["horizon_end"] = np.where(agg["h_end_min"] != "", agg["h_end_max"], None)
    agg = agg.drop(columns=["h_end_min", "h_end_max"])
    n_unknown_only = int((agg["n_known"] == 0).sum())
    agg = agg.loc[agg["n_known"] > 0].copy()
    agg.attrs["dropped_unknown_only_batches"] = n_unknown_only
    zero = agg["V"] == 0
    agg["zero_kind"] = np.where(
        zero & (agg["n_bull"] > 0) & (agg["n_bear"] > 0), "conflict",
        np.where(zero, "explicit_flat", ""),
    )
    return agg.sort_values(list(key) + ["t_avail_ts"], kind="mergesort").reset_index(drop=True)


# ---------------------------------------------------------------------------
# State chains
# ---------------------------------------------------------------------------

STATE_COLUMNS = [
    "d", "V", "age_obs", "age_changed", "age_first", "zero_kind",
    "range_share", "two_sided_share", "report_type",
]


def build_state_rows(
    batches: pd.DataFrame,
    key: Sequence[str],
    n_days: int,
    days: Sequence[str],
    cfg: StateConfig = StateConfig(),
) -> pd.DataFrame:
    """Expand batches into daily state rows (one row per key per valid signal day)."""
    if batches.empty:
        return pd.DataFrame(columns=list(key) + STATE_COLUMNS)
    key = list(key)
    b = batches.sort_values(key + ["t_avail_ts"], kind="mergesort")
    # within a signal day, the last batch (by t_avail) is the day's state
    b = b.groupby(key + ["d"], sort=False).tail(1).reset_index(drop=True)

    day_pos = {dd: i for i, dd in enumerate(days)}
    sorted_days = np.array(days)

    def _end_idx(h: object) -> int:
        if not isinstance(h, str) or not h:
            return n_days
        # valid through the last calendar day <= horizon_end
        return int(np.searchsorted(sorted_days, h, side="right"))

    keys_arr = b[key].astype(str).agg("\x1f".join, axis=1).to_numpy()
    d = b["d"].to_numpy(dtype=np.int64)
    V = b["V"].to_numpy(dtype=float)
    groups = b["group"].to_numpy() if "group" in b.columns else np.array([None] * len(b))
    life = np.array([cfg.lifespan_of(g) for g in groups], dtype=np.int64)
    hend = (
        np.array([_end_idx(h) for h in b["horizon_end"]], dtype=np.int64)
        if cfg.respect_horizon_end else np.full(len(b), n_days, dtype=np.int64)
    )
    n = len(b)
    same_next = np.zeros(n, dtype=bool)
    same_next[:-1] = keys_arr[1:] == keys_arr[:-1]
    next_d = np.where(same_next, np.roll(d, -1), n_days)
    end = np.minimum.reduce([next_d, d + life, hend, np.full(n, n_days)])
    end = np.maximum(end, d)  # past horizon_end -> zero-length

    # change / entry detection against the previous update of the same key.
    # The previous state is still alive on d[i] iff its natural window (lifespan / explicit end,
    # ignoring truncation by this very update) extends past d[i].
    natural_end = np.minimum(d + life, hend)
    last_changed = np.empty(n, dtype=np.int64)
    first_obs = np.empty(n, dtype=np.int64)
    for i in range(n):
        prev_valid = i > 0 and keys_arr[i - 1] == keys_arr[i] and natural_end[i - 1] > d[i]
        if not prev_valid:
            last_changed[i] = d[i]
            first_obs[i] = d[i]
            continue
        dv = V[i] - V[i - 1]
        changed = np.sign(V[i]) != np.sign(V[i - 1]) or abs(dv) >= cfg.change_threshold
        last_changed[i] = d[i] if changed else last_changed[i - 1]
        first_obs[i] = first_obs[i - 1]

    lens = (end - d).astype(np.int64)
    rep = np.repeat(np.arange(n), lens)
    offs = np.arange(lens.sum()) - np.repeat(np.cumsum(lens) - lens, lens)
    day_idx = d[rep] + offs
    n_known = b["n_known"].to_numpy(dtype=float)
    out = b.loc[rep, key].reset_index(drop=True)
    out["d"] = day_idx
    out["V"] = V[rep]
    out["age_obs"] = offs
    out["age_changed"] = day_idx - last_changed[rep]
    out["age_first"] = day_idx - first_obs[rep]
    out["zero_kind"] = b["zero_kind"].to_numpy()[rep]
    out["range_share"] = (b["n_range"].to_numpy(dtype=float) / n_known)[rep]
    out["two_sided_share"] = (b["n_two_sided"].to_numpy(dtype=float) / n_known)[rep]
    out["report_type"] = b["report_type"].to_numpy()[rep]
    out["last_changed_d"] = last_changed[rep]
    return out


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------

def aggregate_groups(state: pd.DataFrame) -> pd.DataFrame:
    """Two-level weights: each source has total weight 1, split equally over its active groups.

    X_g(T, sym) = (1/N) * sum_c w_{c,g} V_{c,g},  w_{c,g} = 1/|G_c(T)|, N = #sources active.
    """
    if state.empty:
        return pd.DataFrame()
    s = state[["src_key", "symbol", "group", "d", "V", "age_obs", "age_changed"]].copy()
    n_groups = s.groupby(["src_key", "symbol", "d"])["group"].transform("size")
    s["w"] = 1.0 / n_groups
    s["wV"] = s["w"] * s["V"]
    N = s.groupby(["symbol", "d"])["src_key"].nunique().rename("N")
    per = s.groupby(["symbol", "d", "group"]).agg(
        wV=("wV", "sum"), n=("V", "size"), disp=("V", lambda x: float(np.std(x)) if len(x) > 1 else 0.0),
        age=("age_obs", "mean"), age_changed=("age_changed", "mean"),
    ).reset_index()
    per = per.merge(N.reset_index(), on=["symbol", "d"], how="left")
    per["X"] = per["wV"] / per["N"]
    wide = per.pivot_table(index=["symbol", "d"], columns="group", values=["X", "n", "disp", "age", "age_changed"])
    wide.columns = [f"{a}_{g}" for a, g in wide.columns]
    wide = wide.reset_index().merge(N.reset_index(), on=["symbol", "d"], how="left")
    for g in GROUPS:
        for a in ("X", "n"):
            col = f"{a}_{g}"
            if col not in wide.columns:
                wide[col] = 0.0
            wide[col] = wide[col].fillna(0.0)
    return wide


def aggregate_blind(state_blind: pd.DataFrame) -> pd.DataFrame:
    """Horizon-blind scalar: equal-weight mean of (source, symbol) states; never reads horizon."""
    if state_blind.empty:
        return pd.DataFrame(columns=["symbol", "d", "X_blind", "N_blind", "disp_blind"])
    g = state_blind.groupby(["symbol", "d"])
    out = g.agg(
        X_blind=("V", "mean"), N_blind=("V", "size"),
        disp_blind=("V", lambda x: float(np.std(x)) if len(x) > 1 else 0.0),
        range_share=("range_share", "mean"), two_sided_share=("two_sided_share", "mean"),
    ).reset_index()
    return out


def innovation_split(state: pd.DataFrame, key: Sequence[str], lag: int = 5) -> pd.DataFrame:
    """E1 inputs: revisions among sources present at both T and T-lag, entries and exits.

    Natural expiry is an exit, never a negative revision (PLAN §4.5).
    """
    key = list(key)
    cur = state[key + ["d", "V"]]
    prev = cur.copy()
    prev["d"] = prev["d"] + lag
    m = cur.merge(prev, on=key + ["d"], how="outer", suffixes=("", "_prev"), indicator=True)
    by = [c for c in key if c != "src_key"] + ["d"]
    both = m[m["_merge"] == "both"].assign(dV=lambda x: x["V"] - x["V_prev"])
    rev = both.groupby(by).agg(I_rev=("dV", "mean"), n_rev=("dV", "size"))
    ent = m[m["_merge"] == "left_only"].groupby(by).agg(entry_mean=("V", "mean"), n_entry=("V", "size"))
    ext = m[m["_merge"] == "right_only"].groupby(by).agg(exit_mean=("V_prev", "mean"), n_exit=("V_prev", "size"))
    return rev.join(ent, how="outer").join(ext, how="outer").reset_index()


@dataclass
class KernelOutput:
    batches_group: pd.DataFrame
    batches_blind: pd.DataFrame
    state_group: pd.DataFrame
    state_blind: pd.DataFrame
    panel: pd.DataFrame
    dropped_unknown_batches: int = 0
    notes: dict = field(default_factory=dict)


def build_kernel(events: pd.DataFrame, days: Sequence[str], cfg: StateConfig = StateConfig()) -> KernelOutput:
    day_index = {d: i for i, d in enumerate(days)}
    n_days = len(days)
    bg = build_batches(events, GROUP_KEY, day_index)
    bb = build_batches(events.assign(group="ALL"), BLIND_KEY, day_index)
    bb["group"] = "ALL"
    sg = build_state_rows(bg, GROUP_KEY, n_days, days, cfg)
    blind_cfg = StateConfig(lifespan=UNIFORM_LIFESPAN, change_threshold=cfg.change_threshold,
                            respect_horizon_end=cfg.respect_horizon_end)
    sb = build_state_rows(bb, BLIND_KEY, n_days, days, blind_cfg)
    panel = aggregate_groups(sg).merge(aggregate_blind(sb), on=["symbol", "d"], how="outer")
    panel["trading_day"] = panel["d"].map(lambda i: days[int(i)])
    return KernelOutput(bg, bb, sg, sb, panel)
