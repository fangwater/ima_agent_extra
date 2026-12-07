# Unified 21-Month (2025-03 ~ 2026-11) Multi-Engine Audit & Frozen VP 14M Blind OOS Truth Test

- **Full Eval Window**: `2025-03-20..2026-11-30` (~412 trading days, exceeds 250-day full-year production gate)
- **100% Never-Seen Blind OOS for Frozen VP Stars**: `2025-03-20..2026-05-22` (~283 trading days NEVER seen during v1–v5 discovery!)
- **Protocol**: True 14:59-to-14:59 executable returns, strict PIT (`< T-1 20:55 CST` / `effective_cn_day <= T`), `lag=1`, `h=5`, Double EW, 10bp & 20bp cost, zero weight fitting.

## 1. Frozen VP Stars — 14-Month NEVER-SEEN Blind OOS Truth Test (`2025-03..2026-05` vs Old 7M)

| Factor | Sign | Verdict (14M Blind) | Days | 21M IC(t) | 21M SN IC | 14M Blind IC | 14M Blind SN(t) | Old 7M IC | Resid IC(t) | 21M SN Sh | 21M Dyn Sh | 14M Blind Sh | Sticky80 | Breadth |
| --- | :---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| `F14b_risk_crowding_share__dyn` | - | `WEAK_POS_14M_BLIND` | 401 | -0.0073 (-0.68) | -0.0164 | +0.0091 | -0.0102 (-0.95) | -0.0439 | -0.0074 (-0.83) | -0.45 | -0.43 | -0.88 | +0.00 | 2/5 |
| `VP10_div_spec_beats_oversold` | + | `WEAK_POS_14M_BLIND` | 401 | +0.0043 (+0.28) | +0.0145 | -0.0164 | +0.0041 (+0.36) | +0.0507 | -0.0011 (-0.09) | -0.30 | -0.32 | -0.89 | +0.00 | 4/5 |
| `VP11_div_cite_beats_oversold` | + | `FAILED_14M_BLIND_OOS` | 0 | — | — | — | — | — | — | — | — | — | — | 0/0 |
| `VP12_chase_exhaustion_fade` | + | `WEAK_POS_14M_BLIND` | 397 | +0.0174 (+0.93) | +0.0236 | +0.0022 | +0.0151 (+0.90) | +0.0509 | +0.0099 (+0.71) | +0.45 | +0.42 | +0.15 | +0.00 | 1/5 |
| `VP15_risk_surge_x_rally_fade` | + | `WEAK_POS_14M_BLIND` | 401 | +0.0160 (+1.01) | +0.0282 | -0.0075 | +0.0141 (+1.07) | +0.0686 | +0.0123 (+1.10) | +0.06 | +0.04 | -0.93 | +0.00 | 3/5 |
| `VP18_risk_x_optskew_crowd` | + | `WEAK_POS_14M_BLIND` | 401 | +0.0127 (+0.87) | +0.0205 | -0.0062 | +0.0115 (+0.88) | +0.0550 | +0.0073 (+0.62) | -0.37 | -0.33 | -0.89 | +0.01 | 2/5 |
| `VP23_highsig_beats_mom20` | + | `WEAK_POS_14M_BLIND` | 401 | +0.0190 (+1.18) | +0.0335 | +0.0040 | +0.0252 (+1.68) | +0.0524 | +0.0102 (+0.89) | +0.47 | +0.48 | +0.15 | +0.00 | 3/5 |
| `VP24_horizon_slope_beats_dip` | + | `WEAK_POS_14M_BLIND` | 401 | +0.0276 (+1.52) | +0.0257 | +0.0100 | +0.0165 (+1.24) | +0.0670 | +0.0179 (+1.32) | +0.17 | +0.15 | -0.48 | +0.00 | 2/5 |

## 2. Live PostgreSQL 5433 `commodity_fundamentals` (LME 6 Metals + EIA Cushing) — 6-Year Audit (`2020–2026`)

| Factor | 6Y CS Days | 6Y Within-Group CS IC (t) | Mean TS IC | % Syms Pos TS | Yearly CS IC (2020..2026) |
| --- | ---: | --- | ---: | ---: | --- |
| `LME_destock_20d` | 1669 | -0.0066 (-0.40) | -0.0203 | +0.40 | 2020:+0.026, 2021:-0.002, 2022:-0.065, 2023:-0.005, 2024:+0.040, 2025:-0.028, 2026:-0.014 |
| `LME_cash3m_z60` | 1669 | +0.0173 (+1.09) | -0.0118 | +0.50 | 2020:+0.023, 2021:+0.085, 2022:+0.071, 2023:-0.035, 2024:-0.038, 2025:+0.017, 2026:-0.004 |
| `LME_tight_combo` | 1669 | +0.0015 (+0.09) | -0.0296 | +0.50 | 2020:-0.005, 2021:+0.026, 2022:+0.014, 2023:-0.049, 2024:+0.021, 2025:+0.015, 2026:-0.013 |
| `PG_EIA_cushing_tight` | 1664 | +0.0056 (+0.24) | -0.0016 | +0.64 | 2020:-0.010, 2021:+0.026, 2022:+0.068, 2023:-0.067, 2024:+0.057, 2025:-0.060, 2026:+0.027 |

## 3. Standalone Engines (21M Sector-Neutral EW, `lag=1`, 10bp / 20bp)

| Engine | Full 21M Sh(10/20bp) | 21M AnnRet / MDD | 21M Pure Dyn Sh | Sticky80 | DSR(50) | 14M Blind Sh | Old 7M Sh | 2025 Sh | 2026 H1Q3 Sh | 2026 Late Sh | Gate Status |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `E1_AF_4Core` | +2.07 / +1.14 | +0.071 / -0.014 | +1.92 | +0.00 | +0.65 | +2.23 | +1.66 | +1.90 | +2.89 | +0.84 | `PASS_MULTI_YEAR` |
| `E2a_VP_S1DivRev_Frozen` | +0.32 / -0.39 | +0.014 / -0.064 | +0.29 | +0.00 | +0.03 | -0.24 | +2.04 | -1.80 | +2.08 | +2.15 | `FAIL_STICKY_OR_WEAK` |
| `E2b_VP_Top5_Frozen` | +0.47 / -0.21 | +0.022 / -0.067 | +0.45 | +0.00 | +0.04 | -0.19 | +2.34 | -1.44 | +1.96 | +3.04 | `FAIL_STICKY_OR_WEAK` |
| `E3_OptDeep_3Core` | -0.04 / -0.50 | -0.002 / -0.051 | -1.31 | +0.29 | +0.01 | +0.65 | -1.78 | -0.47 | +1.03 | -3.04 | `FAIL_STICKY_OR_WEAK` |
| `E4_Obj_L0_LME_EIA` | +0.70 / +0.46 | +0.032 / -0.039 | -0.08 | +0.24 | +0.08 | +0.67 | +0.66 | +0.54 | +0.37 | +1.98 | `FAIL_STICKY_OR_WEAK` |

## 4. Pairwise Engine Daily Return Correlation Matrix (21M SN)

| Engine | `E1_AF_4Core` | `E2a_VP_S1DivRev_Frozen` | `E2b_VP_Top5_Frozen` | `E3_OptDeep_3Core` | `E4_Obj_L0_LME_EIA` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `E1_AF_4Core` | +1.000 | -0.082 | -0.067 | +0.062 | -0.026 |
| `E2a_VP_S1DivRev_Frozen` | -0.082 | +1.000 | +0.947 | -0.132 | +0.140 |
| `E2b_VP_Top5_Frozen` | -0.067 | +0.947 | +1.000 | -0.159 | +0.167 |
| `E3_OptDeep_3Core` | +0.062 | -0.132 | -0.159 | +1.000 | -0.381 |
| `E4_Obj_L0_LME_EIA` | -0.026 | +0.140 | +0.167 | -0.381 | +1.000 |

## 5. Equal-Weight (`1/E`) Unified Multi-Engine Blends (Zero Weight Optimization)

| Blend | Members | Full 21M Sh(10/20bp) | 21M AnnRet / MDD | 14M Blind Sh | Old 7M Sh | 2025 Sh | 2026 Sh | Pos Months |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | :---: |
| `Blend_AF_OptDeep` | E1_AF_4Core, E3_OptDeep_3Core | +1.46 / +0.44 | +0.034 / -0.019 | +2.09 | +0.38 | +0.99 | +1.77 | 14/21 |
| `Blend_AF_OptDeep_Obj` | E1_AF_4Core, E3_OptDeep_3Core, E4_Obj_L0_LME_EIA | +0.37 / -0.69 | +0.006 / -0.013 | +0.83 | -0.72 | +0.61 | +0.18 | 11/21 |
| `Blend_All4_AF_VP_Opt_Obj` | E1_AF_4Core, E2b_VP_Top5_Frozen, E3_OptDeep_3Core, E4_Obj_L0_LME_EIA | +0.96 / -0.41 | +0.014 / -0.013 | +0.77 | +1.52 | -0.15 | +1.84 | 10/21 |
| `Blend_3Dyn_AF_VP_Opt` | E1_AF_4Core, E2b_VP_Top5_Frozen, E3_OptDeep_3Core | +2.00 / +0.55 | +0.036 / -0.014 | +1.76 | +2.56 | -0.05 | +3.48 | 14/21 |

## 6. Leave-One-Sector-Out (LOSO) Robustness on `Blend_All4` (21M SN, 10bp)

| Dropped Sector | 21M SN Sharpe | Pure Dyn Sharpe | MDD |
| --- | ---: | ---: | ---: |
| `drop_黑色` | +1.40 | +0.70 | -0.039 |
| `drop_有色` | +1.28 | +0.64 | -0.040 |
| `drop_化工` | +1.00 | +0.65 | -0.036 |
| `drop_能化` | +1.48 | +0.81 | -0.028 |
| `drop_农产品` | +1.54 | +0.89 | -0.028 |
