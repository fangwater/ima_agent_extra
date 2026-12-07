# L0 + L2 Objective Fundamental Factors (2020–2025 + 2026 OOS) — Skeptical Review & Data-Budget Verdict

## 1. Empirical Reality Check: What Passed vs What Falsified Over 6 Full Years

### Promoted (Worked Across 2020–2025 AND 2026 OOS)
1. **`L2_05_eia_cushing_refinery_tight`** (EIA Cushing 5-Year Low Stock Level + High Refinery Utilization):
   - **6/6 years positive** (`h=5 IC = +0.0434, NW-t = 1.80`; `h=20 = +0.0658`; `lag=1 = +0.0455`; **2026 OOS `h=5 = +0.070 / h=20 = +0.099`**).
   - Key insight: **Seasonal stock LEVEL (`L2_05`) beats noisy 1-week stock CHANGE (`L2_04`)**, which suffers from pre-release consensus pricing.
2. **`L0_08_subst_x_smartflow`** (Physical Substitution Valuation × 20d Smart-Money Flow):
   - **6/6 years positive** (`h=5 IC = +0.0307, NW-t = 2.86`; `h=20 = +0.0501, NW-t = 2.51`; `lag=1 = +0.0299`).
3. **`L0_07_margin_x_carry`** (Processing Margin Support × Spot Backwardation Carry):
   - **5/6 years positive** (`h=5 IC = +0.0265, NW-t = 2.22`; Sector-Neutral `+0.0247`; **2026 OOS `h=5 = +0.107 / h=20 = +0.168`**).
4. **`L0_05_subst_rel_mom_20d`** (20d Substitution Spread Relative Momentum):
   - After controlling for `[B06, K01, M03, O03, O04]`, **6-year Residual IC = `+0.0371 (NW-t = +2.14)`** — physical spread regimes persist over weeks!
5. **`L2_06_macro_reflation_rotation`** (Breakeven Inflation `T10YIE` - HY OAS `BAMLH0A0HYM2` Pro-Cyclical Rotation):
   - Medium-horizon `h=20 IC = +0.0463`, time-series median `+0.088` across 34 commodities, 2026 OOS `h=20 = +0.088` *(caveat: `BAMLH0A0HYM2` on FRED starts `2023-12-04` due to ICE's 3-year public window; all other 8 FRED & 6 EIA series have 100% 1,676/1,676 coverage from `2020-01-02` to `2026-11-30`)*.

### Falsified (Do NOT Deploy as Naive Linear Standalone Signals)
- **Standalone linear L0 mean-reversion (`Pure_L0_MarginSubst_MN`)**: 6-yr Sharpe **`-0.86`** (`lag=1: -0.92`). Processing margins & substitution ratios can stay compressed for months before turning; catching falling knives without Carry/Flow confirmation destroys capital.
- **Standalone linear L2 macro/EIA L/S (`Pure_L2_MacroEIA_MN`) & naive CTAs**: 6-yr Sharpe `-0.68`, `CTA_Metals_RealRate` `-0.15` (2022–2026 central-bank gold buying broke the old TIPS real-rate inverse link), `CTA_Energy_ImportParity` `-0.41` (SC discount to Brent reflects persistent domestic demand weakness, not quick arbitrage).

## 2. Incremental Portfolio Impact & Strategic Verdict on Paid L3 Data

- **Adding 30% L0+L2 to the 6-Year Objective Core (`M03 + O03(-) + O04`)**:
  - 2020–2025: 6-yr MDD improved **`-8.8% → -7.7%`** (`Sharpe 1.08 → 1.06`, `lag=1: 1.04 → 1.00`).
  - `2026-08..11` (unified common window): boosted Sharpe **`3.96 → 4.38`** (`lag=1: 3.58 → 4.00`) and cut MDD `-2.18% → -1.98%`.
- **ROI Verdict on Buying Paid L3 Data (Mysteel / SMM / 隆众 / 涌益)**:
  - Even free gold-standard official EIA/FRED/margin series do **NOT** generate positive standalone 5-day linear Sharpe on their own; they add real value ONLY as **regime/state confirmers paired with Carry/Flow** or as **cross-checks against subjective analyst narratives** (see `S18b` in v3.1!).
  - Therefore, **do NOT rush to purchase broad L3 databases for daily linear factor trading**; prioritize instead: (1) extracting higher coverage from your ALREADY-OWNED `digest_v2_facts` (L1) + `digest_v2_views` (subjective), and (2) selectively testing L3 only for structural regime switches (e.g. Mysteel 247 blast-furnace hot-metal + mill profit rate negative-feedback switch).
