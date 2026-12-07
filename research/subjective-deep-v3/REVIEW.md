# Subjective Deep Re-Quantification Harness v3 — Skeptical Review & Verdicts

## 1. Key Scientific Takeaways (65 Trading Days, 2026-08-24 – 2026-11-30)

### What Genuinely Adds Orthogonal Alpha on Top of v2 (`[B02, F13a, F14b]`)

1. **`S01_specialist_vs_brief_gap`（深度专题 vs 晨会快讯预期差）— PROMOTE (Core New Subjective Alpha)**
   - Raw `h=5 IC = +0.0408 (NW-t = 1.68)`, `h=10 IC = +0.0402`, **`lag=1 IC = +0.0506`** (strengthens under 1-day delay!), Period A `+0.06` / Period B `+0.02`.
   - **Residual IC vs `[B02, F13a, F14b]` = `+0.0515 (NW-t = +2.97)`** — strongest positive orthogonal increment in v3.
   - Economic mechanism: Multi-product morning briefs recycle consensus noise and chase price; single-product specialist reports carry higher research effort and slower-diffusing fundamental conviction.

2. **`S10_conditional_fragility_ratio`（条件前提句占比 / 逻辑脆弱度）— PROMOTE (3rd Pragmatic Pillar)**
   - Raw `h=5 IC = -0.0596 (NW-t = -3.16)`, `h=10 IC = -0.0821`, **`lag=1 IC = -0.0587`** (near-zero decay), Period A `-0.05` / Period B `-0.07` (consistent across both halves).
   - **Residual IC vs `[B02, F13a, F14b]` = `-0.0336 (NW-t = -2.00)`**.
   - Economic mechanism: Completes the **Pragmatic Skepticism Triad** alongside `F13a` (hedged wording) and `F14b` (risk crowding). When analysts increasingly wrap theses in conditional qualifiers (`"若…则… / 一旦…"`), the underlying fundamental case is fragile and underperforms over 5–10 days.

3. **`S05_conviction_shift_impulse`（同机构确信度升级脉冲）— WATCHLIST (Contrarian / Re-Hypothesize Negative)**
   - Pre-declared as `+1` momentum, yet after controlling for `[B02, F13a, F14b]` its **Residual IC = `-0.0455 (NW-t = -3.36)`**!
   - Combined with `S03/S04` short-horizon (`h=1`) negativity (`-0.031 / -0.041`), this reveals an important sell-side behavioral pattern: **when institutions abruptly upgrade wording from `moderate → strong` in the short run, it behaves as late-cycle chasing / crowding rather than early alpha.** Because the sign inverted relative to our pre-declared hypothesis, we **do NOT silently flip it** — it moves to a separate out-of-sample re-test queue as a contrarian overheating factor.

### Critical Structural Split: Cross-Sector vs Within-Sector (`Sector-Neutral`)

Several v3 factors with flat raw cross-sectional `h=5 IC` exhibit strong **within-sector (`Sector-Neutral`)** and **medium-horizon (`h=10`)** predictive power:
- `S13_narrative_novelty_signed`（新驱动催化剂冲击）: Sector-Neutral `h=5 IC = +0.0605` (raw `+0.0025`).
- `S02_specialist_only_score`（纯单品种深度研报得分）: Sector-Neutral `h=5 IC = +0.0522`, Residual IC `+0.0440 (t=1.97)`.
- `S04_same_inst_revision_breadth`（同机构净调级广度 ERR）: Sector-Neutral `h=5 IC = +0.0509`, `h=10 IC = +0.0374` (despite `h=1 = -0.0412`).
- `S09_value_x_direction_score`（估值位置×方向非对称）: Sector-Neutral `h=5 IC = +0.0503`, `h=10 IC = +0.0302`.
- `S03_same_inst_revision_mean`（同机构观点修正均值）: Sector-Neutral `h=5 IC = +0.0432`, `h=10 IC = +0.0479` (despite `h=1 = -0.0310`).

**Implication for Portfolio Construction**:
- **Cross-sector / Market-Neutral sleeve** should be anchored by **Pragmatic Triad (`-F13a, -F14b, -S10`) + Specialist Gap (`+S01`) + Logic Gap (`+F09z`)**.
- **Within-sector (`Sector-Neutral`) relative-value sleeve** should drop cross-sector risk ratios (`S10/F14b` have near-zero `sn5`) and instead run **10-day holding / `lag=1`** on **Specialist (`S02`) + Novelty (`S13`) + Same-Institution Revisions (`S03/S04`) + Valuation Asymmetry (`S09`)**.

## 2. Pure-Subjective Standalone Portfolio Audit (Zero Market / Options Inputs)

| Portfolio | lag=0 Sharpe (20bp) | lag=1 Sharpe (20bp) | lag=0 / lag=1 MDD | Verdict |
| --- | ---: | ---: | ---: | --- |
| `Base_B02_Only` | 0.13 (-0.03) | 0.24 (0.09) | -5.27% / -5.21% | **Baseline (Falsified)** — unstable across regimes (`+4.10% / -3.77%`) |
| `V2_Subj_CautionRisk` (`-F13a-F14b`) | 3.30 (2.72) | 2.80 (2.23) | -1.28% / -1.49% | **Strong v2 Reference** |
| `V3_Revision_Only` (`S03+S04+S05`, h=5) | -2.53 (-3.48) | -1.62 (-2.48) | -3.06% / -3.00% | **Rejected at h=5 MN** — short-horizon chasing drag (`h=1` negative, `S05` contrarian) |
| `V3_Full_PureSubjective_MN` | **3.48 (2.76)** | **3.74 (3.01)** | **-0.90% / -0.80%** | **PROMOTE (Candidate)** — beats v2 at `lag=1` by +0.94 Sharpe and halves MDD, balanced L/S alpha (`+1.68% / +2.36%`), consistent in Period A (`+1.44%`) & B (`+2.11%`) |

## 3. Honest Sample-Size & Validity Caveats

- **Window length**: Current dense subjective corpus spans **65 trading days (`2026-08-24` – `2026-11-30`, ~38.8k runs)**, so Sharpe ratios > 3.0 reflect a favorable 3-month regime and must NOT be extrapolated as steady-state long-term Sharpe.
- **`S07_spread_leg_net_vote`** has only `45.3%` coverage (`2,539` cross-commodity spread legs) and needs a wider multi-quarter sample before evaluating as a dedicated relative-value pair signal.
- **Next Validation Gate**: As historical Hibor backfill (`2025`–`2026H1`) completes extraction into `digest_v2_views`, re-run `factor_harness/subjective_v3.py` unchanged across the full multi-year span as a true temporal out-of-sample test.
