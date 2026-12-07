# Subjective Deep Re-Quantification Harness v3 — Protocol

- **Experiment ID**: `subjective-deep-v3`
- **Date**: `2026-12-01`
- **Evaluation Window**: `2026-08-24` — `2026-11-30` (**65 trading days**, **67 commodities**; Period A `< 2026-10-16` vs Period B `>= 2026-10-16`)
- **Corpus Consumed**: `447,572` single-commodity structured views + `2,539` cross-commodity spread leg votes (`long_leg / short_leg`) from PostgreSQL `ima_reports.digest_v2_views` (strictly `READ ONLY`).

## 1. Non-Negotiable Causality & Execution Invariants

1. **Strict PIT Cutoff**: Every view/spread vote entering day `T` MUST satisfy `available_at < T-1 20:55:00 Asia/Shanghai` (before night-session open).
2. **True Executable Returns (Zero Settlement-VWAP Leakage)**: Returns are 14:59-to-14:59 held-contract returns computed from 1-min futures bars (`cn_daily_panel_2019_2026_v1.parquet`) using `dom_{t-1}`. Both `lag=0` (same-day 14:59 entry) and `lag=1` (next-day 14:59 entry) are reported.
3. **Zero-Fill Ban & Common-Support Residualization**: Missing factor values remain `NaN`. Incremental residual IC is computed via cross-sectional rank-Z OLS residualization against `[B02_conclusion_ema20, F13a_hedged_caution_ratio, F14b_risk_crowding_share]` on the strict common non-null support.
4. **Pre-Declared Directions & Pre-Declared Portfolio Weights**: All 16 new factor hypotheses (`S01`–`S16`) and all 7 pure-subjective standalone portfolios (ZERO price/options/flow inputs) were declared before execution; losing portfolios (e.g., `V3_Revision_Only`) are reported intact without post-hoc sign flipping.

## 2. Four New Subjective Factor Families (`S01`–`S16`)

1. **Institution Depth Hierarchy (`S01`–`S02`)**: Single-product specialist reports (`cardinality(products) == 1`) vs multi-product morning briefs (`S01 = specialist - brief`, `S02 = specialist_only`).
2. **Strictly Same-Institution Revisions & Causal Skill (`S03`–`S06`)**: Comparing each institution's `[t-5d, t)` view against its own strictly prior `[t-26d, t-5d)` view (`S03` mean revision, `S04` ERR breadth, `S05` conviction shift impulse, `S06` empirical-Bayes causal 5d hit-rate weighted score).
3. **Explicit Valuation & Cross-Commodity Spread Legs (`S07`–`S09`)**: `S07` net spread leg votes from `long_leg/short_leg`, `S08` explicit `price_level` (`low=+1, high=-1`), `S09` asymmetric `price_level × price_implication`.
4. **Pragmatic Structure & Narrative Topology (`S10`–`S16`)**: `S10` conditional fragility ratio (`condition_text` prevalence), `S11` driver-tag herding HHI, `S12` crowded consensus fade (`-HHI × B01`), `S13` signed novel catalyst shock (tags unseen in `[t-20d, t-3d)`), `S14` two-sided tug-of-war conflict, `S15` attention surge × revision direction, `S16` fundamental SDI minus actionable strategy gap.

## 3. Reproducibility

```bash
export TMPDIR=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp
export PGSERVICEFILE=/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/postgresql/pg_service.conf
/mnt/nvme-raid0-28t/fanghaizhou/miniforge3/bin/python -m factor_harness.subjective_v3
```
