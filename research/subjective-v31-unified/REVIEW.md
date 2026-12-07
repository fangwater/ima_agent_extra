# Subjective v3.1 Dual-Engine & Unified All-Weather Fusion — Skeptical Review

## 1. Major New Discoveries in v3.1 (65 Trading Days, 2026-08-24 – 2026-11-30)

1. **`S18b_facts_minus_view_gap`（硬数据紧缺 vs 主观叙事背离 / Data-vs-Narrative Divergence）— HIGHEST UPSIDE NEW DISCOVERY**
   - `h=5 IC = +0.1537 (NW-t = 1.93)`, **`h=10 IC = +0.2034 (NW-t = 2.60)`**, `lag=1 = +0.1279`, Sector-Neutral `h=10 = +0.0640`!
   - Even standalone L1 physical tightness (`S18a_l1_facts_tightness`) achieved `h=10 IC = +0.0717 (NW-t = 2.19)`.
   - **Honest Caveat**: Current coverage is `22.7%` (concentrated in Oct–Nov as numeric facts extraction matured). Expanding deterministic numeric normalization in `digest_v2_facts` (zero external data cost!) is the single highest-ROI engineering lever available.

2. **`S20_author_minus_cited_gap`（原创判断 vs 引用外部消息差）— STRONG ORTHOGONAL SURPRISE (Inverted Sign)**
   - `h=5 IC = -0.0664 (NW-t = -2.47)`, **`lag=1 = -0.0659` (zero decay!)**, **Sector-Neutral `h=5 = -0.0553`**, Period A `-0.09` / Period B `-0.04`, **Residual IC vs `[B02, F13a, F14b]` = `-0.0549 (NW-t = -2.63)`**!
   - Mechanism: Cited external primary/industry/official sources (`cited_source`) outperform personal sell-side analyst commentary (`author`). Because the sign inverted relative to our pre-declared `+1` hypothesis, we keep it out of v3.1 portfolios and promote **`-S20` (Cited-Source Authority Premium)** to an explicit out-of-sample test queue.

3. **`S21_conviction_overheat_fade` (`-S05`)**: Confirmed orthogonal Residual IC = **`+0.0453 (NW-t = +3.45)`** after controlling for `[B02, F13a, F14b]`.

4. **`S19_idiosyncratic_driver_score`**: Confirmed hypothesis inside sectors — raw `h=5 = -0.0164`, **Sector-Neutral `h=5 = +0.0332`, `h=10 = +0.0465`**.

## 2. Dual-Engine & Unified All-Weather Portfolio Audit

| Sleeve | lag=0 Sharpe (20bp) | lag=1 Sharpe (20bp) | MDD (lag=0 / lag=1) | Corr vs Obj Core | Period A / B (lag=0) | Verdict |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `Obj_Core_FlowOpt_MN` | 3.96 (3.70) | 3.58 (3.32) | -2.18% / -2.38% | +1.00 | +6.22% / -0.43% | 6-yr proven backbone |
| `Obj_Core_Plus_L0L2_MN` | 4.38 (4.10) | 4.00 (3.72) | -1.98% / -2.19% | +0.99 | +6.18% / -0.20% | Improved drawdown & 2026 Sharpe |
| `PureSubj_EngineA_MN_h5` | **3.75 (2.98)** | **3.74 (2.95)** | **-0.73% / -0.67%** | **+0.28** | **+1.37% / +2.00%** | **PROMOTE** — near-zero decay, shines in Period B when Obj pauses! |
| `PureSubj_EngineB_SN_h10` | 0.11 (-0.22) | 0.30 (-0.02) | -1.79% / -1.68% | +0.60 | +0.86% / -0.74% | **WORK-IN-PROGRESS** — `h=10` beat `h=5` (`-0.62 -> +0.11`), but pure-subjective SN still needs `-S20` & higher-coverage `S18b` |
| **`Unified_AllWeather_MN`** | **5.22 (4.78)** | **4.97 (4.53)** | **-1.28% / -1.25%** | — | **+5.29% / +1.30%** | **FLAGSHIP CANDIDATE** — `β_mkt = +0.01`, balanced L/S α (`+2.60% / +4.42%`), genuine low-corr (`0.26`) synergy |

## 3. Honest Boundaries & Next Validation Gate
- Subjective window remains **65 trading days (`2026-08-24` – `2026-11-30`)**; Sharpe > 4.9 is regime-elevated and must be re-run unchanged once `2025`–`2026H1` Hibor backfill completes extraction into `digest_v2_views`.
- Do NOT fit weights on these 65 days; preserve the pre-declared `50/50` split (`Unified_AllWeather_MN`) as the frozen benchmark for future OOS months.
