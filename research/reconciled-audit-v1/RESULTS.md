# Reconciled Single-Ledger 21M Audit & Astra Action #1/#2 Verification

- **Cost Convention**: `cost = sum(|w_t - w_{t-1}|) * (cost_bps_per_side / 10000); 5bp/side = 10bp RT, 10bp/side = 20bp RT`
- **PIT Truncate-at-T Invariance Proof (`2026-06-15`, 29d)**: `PASS=True` (`max_abs_diff={'AF05_policy_shock_intensity': 0.0, 'AF09_calendar_pos_carry_vote': 0.0, 'AF13_wait_and_see_share': 0.0, 'AF19_coverage_attention_shock': 0.0}`)
- **VP11 Funnel Fix**: `attribution_kind enum in PG is 'cited_source' (72,138 rows), not 'cited_external'/'cited'/'external'` → restored `S20=19,780` sym-days, `VP11=18,040` sym-days across **406** days (`21M IC=0.0045`, `14M Blind SN IC=0.0034 (t=0.25)`)

## 1. Exact Accounting Reconciliation Proof (Unified-Account Blends vs Member Gross Avg)

| Blend | Max Daily Gross Diff | Unified Netted Cost (bp) | Separate Accounts Cost (bp) | Netting Cost Saved (bp) |
| --- | ---: | ---: | ---: | ---: |
| `Netted_E1_E4_AF_Obj` | `0.000000000000` | 269.4 | 296.6 | **+27.2** |
| `Netted_E1_E3_E4` | `0.000000000000` | 211.0 | 292.5 | **+81.5** |
| `Netted_All4` | `0.000000000000` | 194.9 | 342.5 | **+147.6** |

## 2. Reconciled Single-Ledger Engines (Continuous Calendar -> Date Slice, 10bp RT / 20bp RT)

| Engine | Full 21M Sh(10/20bp) | AnnRet / MDD | CI95 Low (bp/d) | DSR(50) | Sticky80 | 14M Blind | Old 7M | 2025 | 26H1Q3 | 26Late | PosMo | Gate |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: | --- |
| `E1_AF_4Core_Raw` | +1.81 / +0.88 | +0.061 / -0.014 | +0.71 | +0.52 | +0.01 | +2.20 | +0.83 | +1.99 | +2.13 | +0.48 | 15/21 | `PASS_MULTI_GATE` |
| `E1_AF_4Core_ShadowCapped` | +1.71 / +0.70 | +0.051 / -0.014 | +0.56 | +0.46 | +0.01 | +2.06 | +0.87 | +1.79 | +2.05 | +0.67 | 15/21 | `FAIL_STRICT_GATE` |
| `E1_with_AF21_Valve` | +1.73 / +0.81 | +0.059 / -0.016 | +0.66 | +0.47 | +0.01 | +2.22 | +0.47 | +2.01 | +2.15 | -0.10 | 14/21 | `FAIL_STRICT_GATE` |
| `E1_AF05_PolicyOnly` | +0.85 / -0.05 | +0.030 / -0.039 | -0.56 | +0.12 | +0.00 | +1.29 | -0.36 | +0.55 | +1.19 | +0.85 | 11/21 | `FAIL_STRICT_GATE` |
| `E1_AF19_AttentionOnly` | +0.76 / -0.13 | +0.027 / -0.020 | -0.43 | +0.09 | +0.00 | +0.56 | +1.35 | +1.20 | +0.77 | -0.50 | 12/21 | `FAIL_STRICT_GATE` |
| `E2a_VP_S1DivRev_FixedVP11` | +0.22 / -0.48 | +0.010 / -0.074 | -1.85 | +0.02 | +0.01 | -0.48 | +2.28 | -1.69 | +1.36 | +3.14 | 12/20 | `FAIL_STRICT_GATE` |
| `E2b_VP_Top5_FixedVP11` | +0.62 / -0.04 | +0.029 / -0.071 | -1.21 | +0.07 | +0.00 | -0.10 | +2.71 | -1.31 | +1.81 | +3.55 | 12/20 | `FAIL_STRICT_GATE` |
| `E3_OptDeep_3Core` | +0.30 / -0.04 | +0.015 / -0.046 | -2.07 | +0.03 | +0.17 | +1.10 | -1.76 | +0.26 | +1.56 | -3.13 | 11/21 | `FAIL_STRICT_GATE` |
| `E4_Obj_L0_LME_EIA` | -1.01 / -1.11 | -0.049 / -0.107 | -4.36 | +0.00 | +0.73 | -0.95 | -1.13 | +0.43 | -2.09 | -0.88 | 9/21 | `FAIL_STRICT_GATE` |

## 3. Unified-Account Netted Multi-Engine Blends (Exact Same Single Ledger)

| Blend | Full 21M Sh(10/20bp) | AnnRet / MDD | CI95 Low (bp/d) | DSR(50) | 14M Blind | Old 7M | 2025 | 26H1Q3 | 26Late | PosMo |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |
| `Netted_E1_E4_AF_Obj` | +0.28 / -0.30 | +0.008 / -0.030 | -1.12 | +0.03 | +0.73 | -0.64 | +1.75 | -0.61 | -0.56 | 11/21 |
| `Netted_E1_E3_E4` | +0.58 / +0.06 | +0.014 / -0.025 | -0.73 | +0.06 | +1.38 | -1.75 | +1.42 | +0.79 | -3.18 | 9/21 |
| `Netted_All4` | +1.05 / +0.51 | +0.023 / -0.013 | -0.21 | +0.17 | +1.31 | +0.27 | +0.77 | +1.71 | -0.61 | 11/21 |

## 4. Pre-Registered Paired `AF21` Filter-Valve Test (`E1_with_AF21_Valve` minus `E1_AF_4Core_Raw`)

- Raw Sh(10bp): `1.81` (MDD `-0.0141`) vs Valve Sh(10bp): `1.73` (MDD `-0.0158`)
- Paired daily incremental diff: `-0.088 bp/day` (Ann `-0.0022`, NW `t = -0.73`)

## 5. True Engine-Budget LOSO (Rebuilt Per Dropped Sector)

| Dropped Sector | `E1_AF_4Core` Sh(10/20bp) | `Netted_All4` Sh(10/20bp) |
| --- | --- | --- |
| `drop_黑色` | +1.80 / +1.01 | +0.91 / +0.41 |
| `drop_有色` | +1.77 / +0.96 | +0.69 / +0.26 |
| `drop_化工` | +1.66 / +0.84 | +0.48 / +0.01 |
| `drop_能化` | +1.96 / +1.09 | +1.43 / +0.90 |
| `drop_农产品` | +1.80 / +0.99 | +1.04 / +0.57 |

## 6. De-duplicated LME 6 Metals & Independent Weekly EIA Releases (2020–2026)

- **PG Staleness (calendar days from last `effective_cn_day`)**: `{'eia_petroleum': {'median_stale_cal_days': 4.0, 'p95_stale_cal_days': 6.0, 'max_stale_cal_days': 6}, 'westmetall_lme': {'median_stale_cal_days': 0.0, 'p95_stale_cal_days': 2.0, 'max_stale_cal_days': 4}}`
- **EIA Independent Weekly Releases on `SC` (`N=354`)**: `cush_wow IC=-0.026` (hit `0.486`), `tight_z52 IC=0.0451` (hit `0.5`)

| LME Factor (6 Primary Metals Only) | Days(all 6) | 6-Metal CS IC (t) | Per-Metal TS IC |
| --- | ---: | --- | --- |
| `LME_destock_20d` | 1652 | -0.0202 (-1.16) | CU:-0.033, AL:-0.137, ZN:-0.098, NI:+0.079, PB:-0.050, SN:+0.026 |
| `LME_cash3m_z60` | 1652 | -0.0005 (-0.03) | CU:+0.036, AL:+0.043, ZN:-0.007, NI:+0.037, PB:-0.147, SN:-0.019 |
| `LME_tight_combo` | 1652 | -0.0168 (-0.94) | CU:+0.008, AL:-0.068, ZN:-0.085, NI:+0.038, PB:-0.136, SN:+0.016 |
