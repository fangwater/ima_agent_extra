(async function () {
  const fmt = (v, d = 4, pct = false) => {
    if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
    const n = Number(v);
    if (pct) return `${(n * 100).toFixed(d)}%`;
    return `${n >= 0 ? "+" : ""}${n.toFixed(d)}`;
  };
  const fmtPlain = (v, d = 2) => (v === null || v === undefined ? "—" : Number(v).toFixed(d));
  const clsSign = (v) => (v === null || v === undefined ? "" : Number(v) > 0 ? "val-pos" : Number(v) < 0 ? "val-neg" : "");

  const [atlas, results, review, gates, standalone] = await Promise.all([
    fetch("../factor-atlas.json").then((r) => r.json()),
    fetch("../results.json").then((r) => r.json()),
    fetch("../candidate-review.json").then((r) => r.json()),
    fetch("../gate-backtest.json").then((r) => r.json()),
    fetch("../standalone-backtest.json").then((r) => r.json()),
  ]);

  const verdictMap = {};
  for (const row of review.dispositions) verdictMap[row.key] = row;

  // Hero & Banner stats
  const promisingCnt = review.dispositions.filter(
    (d) => d.verdict === "promising_candidate" || d.verdict === "orthogonal_alpha_candidate"
  ).length;
  document.getElementById("stat-total").textContent = atlas.counts.total;
  document.getElementById("stat-new").textContent = atlas.counts.new_candidates;
  document.getElementById("stat-promising").textContent = promisingCnt;
  document.getElementById("stat-symbols").textContent = results.meta.n_symbols;
  document.getElementById("banner-text").textContent =
    `评估期 ${results.meta.first_day} — ${results.meta.last_day}（${results.meta.n_days} 交易日 × ${results.meta.n_symbols} 单品种商品期货），` +
    `消费 ${results.corpus_audit.total_runs_loaded} 份去重研报 / ${results.corpus_audit.total_views_loaded} 条观点 / ${results.corpus_audit.total_facts_loaded} 条事实，` +
    `期权 ATM IV 覆盖 ${results.corpus_audit.options_flow_cells.atm_iv} 单元。当前 3 个月属探索性实证阶段，所有 t 值均经 Newey-West 修正。`;

  // Tab switching
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach((b) => { b.classList.remove("active"); b.setAttribute("aria-selected", "false"); });
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      btn.setAttribute("aria-selected", "true");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    });
  });

  // Detail modal
  const dialog = document.getElementById("factor-dialog");
  document.getElementById("dlg-close").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (e) => { if (e.target === dialog) dialog.close(); });

  function openFactorDetail(fkey) {
    const defn = atlas.factors.find((f) => f.id === fkey);
    const rep = results.factors[fkey];
    const disp = verdictMap[fkey] || { verdict: "—", reason: "" };
    const h1 = rep.lens1_cross_sectional_ic.h1;
    const h5 = rep.lens1_cross_sectional_ic.h5;
    const h10 = rep.lens1_cross_sectional_ic.h10;
    const sn5 = rep.lens1_sector_neutral_ic.h5;
    const lag1 = rep.lens6_robustness.h5_lag1_cs_ic;
    const pa = rep.lens6_robustness.period_A_cs_ic;
    const pb = rep.lens6_robustness.period_B_cs_ic;
    const ab = rep.lens5_common_support_ablation;
    const p10 = rep.lens3_4_portfolio_h5_lag0.net_performance["10bp"] || {};
    const tail = rep.lens3_4_portfolio_h5_lag0.tail_conditioning;
    const secEntries = Object.entries(rep.lens2_time_series_and_sector.by_sector_mean_ts_ic || {})
      .map(([sec, v]) => `<span><strong>${sec}</strong>: ${fmt(v.mean_ic, 2)} (n=${v.n_products})</span>`)
      .join(" · ");

    document.getElementById("dlg-kicker").textContent = `${defn.id} · ${defn.version} · ${defn.scope}`;
    document.getElementById("dlg-title").innerHTML = `${defn.title} <span class="badge badge-${disp.verdict}">${disp.verdict}</span>`;
    document.getElementById("dlg-body").innerHTML = `
      <div class="dlg-block">
        <h4>验收裁定理由</h4>
        <p>${disp.reason}</p>
      </div>
      <div class="dlg-block">
        <h4>公式与参数契约</h4>
        <code class="dlg-code">${defn.formula || defn.id}</code>
        <p style="color:var(--muted);margin:6px 0 0;">参数：${defn.parameters || "—"} ｜ 数据源：${defn.source_types.join(", ")} ｜ 缺失策略：${defn.missing_policy}</p>
        ${defn.notes ? `<p style="margin:6px 0 0;">说明：${defn.notes}</p>` : ""}
      </div>
      <div class="dlg-grid">
        <div class="dlg-kpi"><span>h=5 截面 IC (NW-t)</span><strong class="${clsSign(h5.mean_ic)}">${fmt(h5.mean_ic)} (${fmtPlain(h5.nw_tstat)})</strong></div>
        <div class="dlg-kpi"><span>板块中性 h=5 IC</span><strong class="${clsSign(sn5.mean_ic)}">${fmt(sn5.mean_ic)}</strong></div>
        <div class="dlg-kpi"><span>正交残差 IC (剔除B02/03/05)</span><strong class="${clsSign(ab.residual_ic_vs_controls.mean_ic)}">${fmt(ab.residual_ic_vs_controls.mean_ic)} (${fmtPlain(ab.residual_ic_vs_controls.nw_tstat)})</strong></div>
        <div class="dlg-kpi"><span>多周期衰减 h=1 / h=5 / h=10</span><strong>${fmt(h1.mean_ic,3)} / ${fmt(h5.mean_ic,3)} / ${fmt(h10.mean_ic,3)}</strong></div>
        <div class="dlg-kpi"><span>Period A / Period B IC</span><strong>${fmt(pa.mean_ic,3)} / ${fmt(pb.mean_ic,3)}</strong></div>
        <div class="dlg-kpi"><span>保守延迟 lag=1 IC</span><strong class="${clsSign(lag1.mean_ic)}">${fmt(lag1.mean_ic)}</strong></div>
        <div class="dlg-kpi"><span>扣10bp年化夏普 / 日换手</span><strong>${fmtPlain(p10.sharpe)} / ${fmt(rep.lens3_4_portfolio_h5_lag0.avg_daily_one_way_turnover,1,true)}</strong></div>
        <div class="dlg-kpi"><span>尾部暴跌率 Q1 vs Q5 (-1.5σ)</span><strong>${fmt(tail.Q1_bottom.crash_rate_1p5s,1,true)} vs ${fmt(tail.Q5_top.crash_rate_1p5s,1,true)}</strong></div>
        <div class="dlg-kpi"><span>覆盖率 / 与 B02 相关性</span><strong>${fmt(rep.coverage.cell_coverage_rate,1,true)} / ${fmt(ab.corr_with_B02_mean,2)}</strong></div>
      </div>
      <div class="dlg-block">
        <h4>分板块单品种时序平均 IC (h=5)</h4>
        <p style="font-family:var(--mono);font-size:12px;">${secEntries || "—"}</p>
      </div>
    `;
    dialog.showModal();
  }

  // Render TAB 1: 2D Atlas Matrix
  function makeCard(defn) {
    const rep = results.factors[defn.id];
    const disp = verdictMap[defn.id] || { verdict: "unknown" };
    const h5 = rep.lens1_cross_sectional_ic.h5.mean_ic;
    const sn5 = rep.lens1_sector_neutral_ic.h5.mean_ic;
    const resid = rep.lens5_common_support_ablation.residual_ic_vs_controls.mean_ic;
    const cov = rep.coverage.cell_coverage_rate;
    const div = document.createElement("div");
    div.className = "factor-card";
    div.innerHTML = `
      <div class="fc-top">
        <span class="fc-key">${defn.id.split("_")[0]}</span>
        <span class="badge badge-${disp.verdict}">${disp.verdict.replace(/_candidate|_control/g, "")}</span>
      </div>
      <div class="fc-title">${defn.title}</div>
      <div class="fc-metrics">
        <span>IC5 <b class="${clsSign(h5)}">${fmt(h5,3)}</b></span>
        <span>SN <b class="${clsSign(sn5)}">${fmt(sn5,3)}</b></span>
        <span>Res <b class="${clsSign(resid)}">${fmt(resid,3)}</b></span>
        <span>Cov <b>${(cov*100).toFixed(0)}%</b></span>
      </div>
    `;
    div.addEventListener("click", () => openFactorDetail(defn.id));
    return div;
  }

  function renderAtlas() {
    const q = document.getElementById("atlas-search").value.trim().toLowerCase();
    const src = document.getElementById("atlas-source").value;
    const verd = document.getElementById("atlas-verdict").value;

    const match = (defn) => {
      const disp = verdictMap[defn.id] || {};
      if (src !== "all" && !defn.source_types.includes(src)) return false;
      if (verd !== "all" && disp.verdict !== verd) return false;
      if (q) {
        const hay = `${defn.id} ${defn.title} ${defn.formula} ${defn.notes} ${disp.reason || ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    };

    const tbody = document.getElementById("atlas-matrix-body");
    tbody.innerHTML = "";
    const matrixCats = atlas.categories.filter((c) => c.in_matrix);
    for (const cat of matrixCats) {
      const tr = document.createElement("tr");
      const single = atlas.factors.filter((f) => !f.is_baseline && f.category === cat.id && f.scope === "single_product" && match(f));
      const coupled = atlas.factors.filter((f) => !f.is_baseline && f.category === cat.id && f.scope === "cross_and_coupled" && match(f));
      tr.innerHTML = `
        <td class="cat-cell">
          <div class="cat-num">${cat.number}</div>
          <div class="cat-name">${cat.name}</div>
          <p class="cat-q">${cat.question}</p>
        </td>
        <td><div class="card-grid" id="cell-${cat.id}-s"></div></td>
        <td><div class="card-grid" id="cell-${cat.id}-c"></div></td>
      `;
      tbody.appendChild(tr);
      const cs = tr.querySelector(`#cell-${cat.id}-s`);
      const cc = tr.querySelector(`#cell-${cat.id}-c`);
      single.forEach((f) => cs.appendChild(makeCard(f)));
      coupled.forEach((f) => cc.appendChild(makeCard(f)));
      if (!single.length) cs.innerHTML = `<span class="hint">— 无匹配因子</span>`;
      if (!coupled.length) cc.innerHTML = `<span class="hint">— 无匹配因子</span>`;
    }

    const baseWrap = document.getElementById("baseline-cards");
    baseWrap.innerHTML = "";
    atlas.factors.filter((f) => f.is_baseline && match(f)).forEach((f) => baseWrap.appendChild(makeCard(f)));
  }

  ["atlas-search", "atlas-source", "atlas-verdict"].forEach((id) =>
    document.getElementById(id).addEventListener("input", renderAtlas)
  );
  document.getElementById("atlas-reset").addEventListener("click", () => {
    document.getElementById("atlas-search").value = "";
    document.getElementById("atlas-source").value = "all";
    document.getElementById("atlas-verdict").value = "all";
    renderAtlas();
  });
  renderAtlas();

  // Render TAB 2: Leaderboard
  function renderLeaderboard() {
    const sortKey = document.getElementById("lb-sort").value;
    const onlyNew = document.getElementById("lb-only-new").checked;
    let items = atlas.factors.filter((f) => !onlyNew || !f.is_baseline);
    const metricVal = (f) => {
      const r = results.factors[f.id];
      if (sortKey === "abs_h5_ic") return Math.abs(r.lens1_cross_sectional_ic.h5.mean_ic || 0);
      if (sortKey === "abs_sn5_ic") return Math.abs(r.lens1_sector_neutral_ic.h5.mean_ic || 0);
      if (sortKey === "abs_resid_ic") return Math.abs(r.lens5_common_support_ablation.residual_ic_vs_controls.mean_ic || 0);
      if (sortKey === "sharpe_abs") return Math.abs((r.lens3_4_portfolio_h5_lag0.net_performance["10bp"] || {}).sharpe || 0);
      if (sortKey === "tail_spread") return Math.abs(r.lens3_4_portfolio_h5_lag0.tail_conditioning.q1_minus_q5_crash_rate || 0);
      if (sortKey === "ts_pos_ratio") return r.lens2_time_series_and_sector.positive_product_ratio || 0;
      return 0;
    };
    items.sort((a, b) => metricVal(b) - metricVal(a));
    const tbody = document.getElementById("lb-body");
    tbody.innerHTML = "";
    for (const defn of items) {
      const r = results.factors[defn.id];
      const disp = verdictMap[defn.id] || { verdict: "—" };
      const h1 = r.lens1_cross_sectional_ic.h1.mean_ic;
      const h5 = r.lens1_cross_sectional_ic.h5;
      const h10 = r.lens1_cross_sectional_ic.h10.mean_ic;
      const sn5 = r.lens1_sector_neutral_ic.h5.mean_ic;
      const l1 = r.lens6_robustness.h5_lag1_cs_ic.mean_ic;
      const resid = r.lens5_common_support_ablation.residual_ic_vs_controls;
      const pa = r.lens6_robustness.period_A_cs_ic.mean_ic;
      const pb = r.lens6_robustness.period_B_cs_ic.mean_ic;
      const p10 = r.lens3_4_portfolio_h5_lag0.net_performance["10bp"] || {};
      const tail = r.lens3_4_portfolio_h5_lag0.tail_conditioning.q1_minus_q5_crash_rate;
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td class="mono">${defn.id}</td>
        <td>${defn.title}</td>
        <td class="mono">${(r.coverage.cell_coverage_rate * 100).toFixed(1)}%</td>
        <td class="mono ${clsSign(h1)}">${fmt(h1,3)}</td>
        <td class="mono ${clsSign(h5.mean_ic)}"><b>${fmt(h5.mean_ic,4)}</b> (${fmtPlain(h5.nw_tstat)})</td>
        <td class="mono ${clsSign(h10)}">${fmt(h10,3)}</td>
        <td class="mono ${clsSign(sn5)}">${fmt(sn5,4)}</td>
        <td class="mono ${clsSign(l1)}">${fmt(l1,4)}</td>
        <td class="mono ${clsSign(resid.mean_ic)}">${fmt(resid.mean_ic,4)} (${fmtPlain(resid.nw_tstat)})</td>
        <td class="mono">${fmt(pa,2)} / ${fmt(pb,2)}</td>
        <td class="mono">${fmt(r.lens2_time_series_and_sector.positive_product_ratio,1,true)}</td>
        <td class="mono ${clsSign(p10.sharpe)}">${fmtPlain(p10.sharpe)}</td>
        <td class="mono ${clsSign(tail)}">${fmt(tail,1,true)}</td>
        <td><span class="badge badge-${disp.verdict}">${disp.verdict}</span></td>
      `;
      tr.addEventListener("click", () => openFactorDetail(defn.id));
      tbody.appendChild(tr);
    }
  }
  document.getElementById("lb-sort").addEventListener("change", renderLeaderboard);
  document.getElementById("lb-only-new").addEventListener("change", renderLeaderboard);
  renderLeaderboard();

  // Render TAB 3: Standalone Absolute-Return Portfolios (Primary) + Reference Gates
  const ST_COLORS = {
    ref_nhci: "#94a3b8",
    Baseline_B02_LS: "#dc2626",
    Subj_CautionRisk_LS: "#1d4ed8",
    Flow_SmartVsRetail_LS: "#0891b2",
    Combined_MarketNeutral_LS: "#0f766e",
    Combined_SectorNeutral_LS: "#7c3aed",
    Independent_TS_CTA: "#d97706",
  };
  const ST_LABELS = {
    ref_nhci: "标注参考: NHCI",
    Baseline_B02_LS: "基线: 原B02多空",
    Subj_CautionRisk_LS: "新主观: 犹疑+风险多空",
    Flow_SmartVsRetail_LS: "新微观: 大单-小单多空",
    Combined_MarketNeutral_LS: "综合: 市场中性多空",
    Combined_SectorNeutral_LS: "综合: 严格板块中性",
    Independent_TS_CTA: "独立时序 CTA",
  };

  function renderStandalone() {
    const lkey = document.getElementById("standalone-lag-select").value;
    const blk = standalone[lkey];
    const curves = blk.nav_curves_net10bp || [];
    const keys = Object.keys(ST_COLORS);
    const W = 980, H = 300, padL = 54, padR = 18, padT = 16, padB = 30;
    let minV = Infinity, maxV = -Infinity;
    for (const row of curves) {
      for (const k of keys) {
        if (row[k] !== undefined) { minV = Math.min(minV, row[k]); maxV = Math.max(maxV, row[k]); }
      }
    }
    const span = Math.max(1e-4, maxV - minV);
    minV -= span * 0.08; maxV += span * 0.08;
    const xAt = (i) => padL + (i / Math.max(1, curves.length - 1)) * (W - padL - padR);
    const yAt = (v) => padT + (1 - (v - minV) / (maxV - minV)) * (H - padT - padB);

    const splitIdx = curves.findIndex((c) => c.day >= results.meta.period_split_date);
    let svg = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" style="display:block;">`;
    for (let g = 0; g <= 4; g++) {
      const val = minV + (g / 4) * (maxV - minV);
      const y = yAt(val);
      svg += `<line x1="${padL}" y1="${y}" x2="${W - padR}" y2="${y}" stroke="#e2e8f0" stroke-width="1"/>`;
      svg += `<text x="${padL - 6}" y="${y + 4}" text-anchor="end" font-size="10" fill="#64748b" font-family="monospace">${val.toFixed(3)}</text>`;
    }
    if (1.0 >= minV && 1.0 <= maxV) {
      const y1 = yAt(1.0);
      svg += `<line x1="${padL}" y1="${y1}" x2="${W - padR}" y2="${y1}" stroke="#cbd5e1" stroke-width="1.2" stroke-dasharray="2 2"/>`;
    }
    if (splitIdx > 0) {
      const sx = xAt(splitIdx);
      svg += `<line x1="${sx}" y1="${padT}" x2="${sx}" y2="${H - padB}" stroke="#94a3b8" stroke-dasharray="4 4"/>`;
      svg += `<text x="${sx + 4}" y="${padT + 12}" font-size="10" fill="#64748b">Period B (${results.meta.period_split_date})</text>`;
    }
    for (const k of keys) {
      const pts = curves.filter((r) => r[k] !== undefined).map((r) => {
        const i = curves.indexOf(r);
        return `${xAt(i).toFixed(1)},${yAt(r[k]).toFixed(1)}`;
      }).join(" ");
      const sw = k === "ref_nhci" ? 1.5 : 2.3;
      const dash = k === "ref_nhci" ? 'stroke-dasharray="5 3"' : "";
      svg += `<polyline fill="none" stroke="${ST_COLORS[k]}" stroke-width="${sw}" ${dash} points="${pts}"/>`;
    }
    const step = Math.max(1, Math.floor(curves.length / 7));
    for (let i = 0; i < curves.length; i += step) {
      svg += `<text x="${xAt(i)}" y="${H - 8}" text-anchor="middle" font-size="10" fill="#64748b" font-family="monospace">${curves[i].day.slice(5)}</text>`;
    }
    svg += "</svg>";
    document.getElementById("standalone-svg-wrap").innerHTML = svg;
    document.getElementById("standalone-chart-legend").innerHTML = keys
      .map((k) => `<span class="leg-item"><i class="leg-swatch" style="background:${ST_COLORS[k]}"></i>${ST_LABELS[k]}</span>`)
      .join("");

    const tbody = document.getElementById("standalone-body");
    tbody.innerHTML = "";
    for (const [sk, sd] of Object.entries(blk.strategies)) {
      const f = sd.full || {}, pa = sd.period_A || {}, pb = sd.period_B || {};
      const ref = f.vs_nhci_ref || {};
      const legs = f.leg_decomposition || {};
      const s20 = ((f.net_by_cost || {})["20bp"] || {}).sharpe;
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${sd.label}</strong><br><small class="mono" style="color:var(--muted)">${sk}</small></td>
        <td class="mono ${clsSign(f.cum_ret_10bp)}"><b>${fmt(f.cum_ret_10bp,2,true)}</b></td>
        <td class="mono ${clsSign(f.ann_ret_10bp)}">${fmt(f.ann_ret_10bp,1,true)}</td>
        <td class="mono ${clsSign(f.sharpe_10bp)}"><b>${fmtPlain(f.sharpe_10bp)}</b></td>
        <td class="mono">${fmt(f.mdd_10bp,2,true)}</td>
        <td class="mono">${fmtPlain(f.calmar_10bp)}</td>
        <td class="mono">${fmt(pa.cum_ret_10bp,2,true)} / ${fmt(pb.cum_ret_10bp,2,true)}</td>
        <td class="mono">${fmt(ref.beta,2)}</td>
        <td class="mono ${clsSign(ref.alpha_ann)}">${fmt(ref.alpha_ann,1,true)}</td>
        <td class="mono">${fmt(legs.long_leg_alpha_vs_mkt,2,true)} / ${fmt(legs.short_leg_alpha_vs_mkt,2,true)}</td>
        <td class="mono">${fmt(f.avg_daily_turnover,1,true)}</td>
        <td class="mono ${clsSign(s20)}">${fmtPlain(s20)}</td>
      `;
      tbody.appendChild(tr);
    }
    const sattr = blk.sector_neutral_sector_contrib_bp || {};
    document.getElementById("standalone-sector-attr").textContent =
      "严格板块中性组合 (Combined_SectorNeutral_LS) 分板块毛贡献: " +
      Object.entries(sattr).map(([k, v]) => `${k} ${v >= 0 ? "+" : ""}${v}bp`).join(" · ");
  }
  document.getElementById("standalone-lag-select").addEventListener("change", renderStandalone);
  renderStandalone();

  const CURVE_LABELS = {
    B02_existing_gate: "原 B02 门控",
    Subj_caution_risk_gate: "新 主观犹疑+风险门控",
    Subj_options_triple_gate: "新 主观+期权三重门控",
    ActiveNeutral_caution_reweight: "新 Beta=1 风险重配",
    AlphaTilt_plus_risk_gate: "新 正交Alpha+三重门控",
  };

  function renderGates() {
    const suiteKey = document.getElementById("gate-suite-select").value;
    const blk = gates[suiteKey];
    const tbody = document.getElementById("gate-body");
    tbody.innerHTML = "";
    for (const [sk, sd] of Object.entries(blk.strategies)) {
      const f = sd.full, pa = sd.period_A, pb = sd.period_B;
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${CURVE_LABELS[sk] || sk}</strong><br><small class="mono" style="color:var(--muted)">${sk}</small></td>
        <td class="mono ${clsSign(f.cum_return_net10bp)}">${fmt(f.cum_return_net10bp,2,true)}</td>
        <td class="mono ${clsSign(f.cum_excess_bp)}"><b>${fmt(f.cum_excess_bp,1)}</b></td>
        <td class="mono ${clsSign(pa.cum_excess_bp)}">${fmt(pa.cum_excess_bp,1)}</td>
        <td class="mono ${clsSign(pb.cum_excess_bp)}">${fmt(pb.cum_excess_bp,1)}</td>
        <td class="mono">${fmtPlain(f.sharpe_net10bp)}</td>
        <td class="mono ${clsSign(f.ir_excess)}">${fmtPlain(f.ir_excess)}</td>
        <td class="mono">${(f.mdd_benchmark*100).toFixed(2)}% → <b>${(f.mdd_strategy*100).toFixed(2)}%</b></td>
        <td class="mono">${f.avg_exposure.toFixed(3)}</td>
        <td class="mono">${(f.avg_daily_turnover*100).toFixed(1)}%</td>
      `;
      tbody.appendChild(tr);
    }
  }
  document.getElementById("gate-suite-select").addEventListener("change", renderGates);
  renderGates();

  // Sector Recipes table
  const sbody = document.getElementById("sector-body");
  for (const [sec, sr] of Object.entries(gates.sector_recipes_h5)) {
    const recStr = sr.recipe.map((x) => `${x.weight > 0 ? "+" : "-"}${x.factor.split("_")[0]}`).join(", ");
    const tr = document.createElement("tr");
    tr.innerHTML = `
      <td><strong>${sec}</strong></td>
      <td class="mono">${sr.n_products}</td>
      <td class="mono">${recStr}</td>
      <td class="mono ${clsSign(sr.recipe_mean_ts_ic)}"><b>${fmt(sr.recipe_mean_ts_ic,3)}</b></td>
      <td class="mono">${fmt(sr.recipe_pos_prod_ratio,1,true)}</td>
      <td class="mono ${clsSign(sr.b02_mean_ts_ic)}">${fmt(sr.b02_mean_ts_ic,3)}</td>
      <td class="mono ${clsSign(sr.intra_sector_cs_recipe.mean_ic)}">${fmt(sr.intra_sector_cs_recipe.mean_ic,3)} (${fmtPlain(sr.intra_sector_cs_recipe.nw_tstat)})</td>
      <td class="mono ${clsSign(sr.intra_sector_cs_b02.mean_ic)}">${fmt(sr.intra_sector_cs_b02.mean_ic,3)}</td>
    `;
    sbody.appendChild(tr);
  }

  // Render TAB 4: Per-Product DNA
  const secSel = document.getElementById("dna-sector");
  results.meta.sectors.forEach((s) => {
    const o = document.createElement("option"); o.value = s; o.textContent = s; secSel.appendChild(o);
  });
  function renderDna() {
    const q = document.getElementById("dna-search").value.trim().toLowerCase();
    const sec = secSel.value;
    const rows = results.per_product_dna
      .filter((r) => (sec === "all" || r.sector === sec) && (!q || `${r.product} ${r.symbol} ${r.sector}`.toLowerCase().includes(q)))
      .sort((a, b) => b.total_pillar_views - a.total_pillar_views);
    const tbody = document.getElementById("dna-body");
    tbody.innerHTML = "";
    for (const r of rows) {
      const p = r.pillar_ts_ic_h5;
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${r.product}</strong></td>
        <td class="mono">${r.symbol}</td>
        <td>${r.sector}</td>
        <td class="mono" style="font-size:11px;">${r.top_attention_pillars.join(", ")}</td>
        <td class="mono ${clsSign(p.supply)}">${fmt(p.supply,2)}</td>
        <td class="mono ${clsSign(p.demand)}">${fmt(p.demand,2)}</td>
        <td class="mono ${clsSign(p.inventory)}">${fmt(p.inventory,2)}</td>
        <td class="mono ${clsSign(p.cost_profit)}">${fmt(p.cost_profit,2)}</td>
        <td class="mono ${clsSign(r.f09z_ts_ic_h5)}">${fmt(r.f09z_ts_ic_h5,2)}</td>
        <td class="mono ${clsSign(r.opt_skew_ts_ic_h5)}">${fmt(r.opt_skew_ts_ic_h5,2)}</td>
        <td class="mono">${r.opt_mean_atm_iv !== null && r.opt_mean_atm_iv !== undefined ? (r.opt_mean_atm_iv*100).toFixed(1)+"%" : "—"}</td>
        <td class="mono ${clsSign(r.b02_ts_ic_h5)}">${fmt(r.b02_ts_ic_h5,2)}</td>
        <td class="mono" style="font-size:11px;">${r.strongest_abs_new_factor ? `${r.strongest_abs_new_factor.split("_")[0]} (${fmt(r.strongest_abs_new_ic,2)})` : "—"}</td>
      `;
      tbody.appendChild(tr);
    }
  }
  document.getElementById("dna-search").addEventListener("input", renderDna);
  secSel.addEventListener("change", renderDna);
  renderDna();
})();
