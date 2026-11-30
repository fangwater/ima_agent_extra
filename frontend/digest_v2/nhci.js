const st = {
  data: null,
  window: 20,
  attrSort: "weight",
};

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function fmtPct(v, digits = 2, signed = true) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const n = Number(v) * 100;
  const s = n.toFixed(digits) + "%";
  return signed && n > 0 ? `+${s}` : s;
}

function fmtBp(v, signed = true) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const n = Number(v) * 10000;
  const s = `${n.toFixed(1)} bp`;
  return signed && n > 0 ? `+${s}` : s;
}

function numCls(v) {
  if (v === null || v === undefined) return "num-neu";
  if (v > 1e-6) return "num-pos";
  if (v < -1e-6) return "num-neg";
  return "num-neu";
}

async function loadData() {
  const res = await fetch(`/api/v2/nhci-backtest?window=${st.window}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  st.data = await res.json();
  renderAll();
}

function renderDualSvg(daily) {
  if (!daily || !daily.length) return '<div class="empty-hero">暂无行情重叠区间</div>';
  const W = 1140, H1 = 235, H2 = 160, gap = 22, H = H1 + gap + H2;
  const padL = 56, padR = 24, padT1 = 20, padB1 = 24, padT2 = 22, padB2 = 28;
  const cw = W - padL - padR;
  const n = daily.length;
  const xAt = (i) => padL + (n === 1 ? cw / 2 : (i / (n - 1)) * cw);

  // Panel 1: Cumulative NAV (base = 1.000)
  const navBench = [1.0, ...daily.map((d) => d.nav_bench)];
  const navStrat = [1.0, ...daily.map((d) => d.nav_raw)];
  const allNav = [...navBench, ...navStrat];
  let yMin1 = Math.min(...allNav), yMax1 = Math.max(...allNav);
  const padY1 = Math.max(0.005, (yMax1 - yMin1) * 0.18);
  yMin1 -= padY1; yMax1 += padY1;
  const y1 = (v) => padT1 + ((yMax1 - v) / (yMax1 - yMin1)) * (H1 - padT1 - padB1);
  const xNav = (idx) => padL + (idx / n) * cw;

  const y1Ticks = [];
  for (let k = 0; k <= 4; k++) {
    const v = yMin1 + ((yMax1 - yMin1) * k) / 4;
    const yy = y1(v);
    y1Ticks.push(
      `<line x1="${padL}" y1="${yy.toFixed(1)}" x2="${W - padR}" y2="${yy.toFixed(1)}" stroke="${Math.abs(v - 1.0) < 0.0005 ? "#9ca3af" : "#e5e7eb"}" stroke-dasharray="${Math.abs(v - 1.0) < 0.0005 ? "" : "3,3"}"/>
       <text x="${padL - 8}" y="${(yy + 3.5).toFixed(1)}" text-anchor="end" font-size="10" font-family="monospace" fill="#6b7280">${((v - 1) * 100).toFixed(1)}%</text>`
    );
  }
  const benchPts = navBench.map((v, i) => `${xNav(i).toFixed(1)},${y1(v).toFixed(1)}`).join(" ");
  const stratPts = navStrat.map((v, i) => `${xNav(i).toFixed(1)},${y1(v).toFixed(1)}`).join(" ");

  // Panel 2: Daily Excess Bars (bp) + Cumulative Excess Line (bp)
  const top2 = H1 + gap;
  const exDaily = daily.map((d) => d.raw_excess * 10000);
  const exCum = daily.map((d) => d.cum_excess_raw * 10000);
  const maxAbs = Math.max(15, ...exDaily.map((x) => Math.abs(x)), ...exCum.map((x) => Math.abs(x)));
  const yMin2 = -maxAbs * 1.18, yMax2 = maxAbs * 1.18;
  const y2 = (v) => top2 + padT2 + ((yMax2 - v) / (yMax2 - yMin2)) * (H2 - padT2 - padB2);
  const y2Zero = y2(0);
  const barW = Math.max(8, Math.min(26, (cw / Math.max(1, n)) * 0.52));

  const y2Ticks = [-maxAbs, -maxAbs / 2, 0, maxAbs / 2, maxAbs].map((v) => {
    const yy = y2(v);
    return `<line x1="${padL}" y1="${yy.toFixed(1)}" x2="${W - padR}" y2="${yy.toFixed(1)}" stroke="${v === 0 ? "#6b7280" : "#e5e7eb"}" stroke-dasharray="${v === 0 ? "" : "3,3"}"/>
            <text x="${padL - 8}" y="${(yy + 3.5).toFixed(1)}" text-anchor="end" font-size="10" font-family="monospace" fill="#6b7280">${v === 0 ? "0" : (v > 0 ? `+${v.toFixed(0)}` : v.toFixed(0))}bp</text>`;
  });

  const bars = [];
  const cumPts = [];
  const xLabels = [];
  daily.forEach((d, idx) => {
    const cx = xNav(idx + 1);
    const val = exDaily[idx];
    const yv = y2(val);
    const top = Math.min(y2Zero, yv);
    const h = Math.max(1.5, Math.abs(yv - y2Zero));
    const fill = val >= 0 ? "#15803d" : "#b91c1c";
    bars.push(
      `<rect x="${(cx - barW / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" fill="${fill}" opacity="0.65">
        <title>${d.trading_day} | 基准 ${fmtPct(d.bench_ret)} | 控仓 ${fmtPct(d.raw_ret)} | 当日超额 ${val >= 0 ? "+" : ""}${val.toFixed(1)} bp | 累计超额 ${exCum[idx] >= 0 ? "+" : ""}${exCum[idx].toFixed(1)} bp | 总仓位 ${(d.gross_exposure * 100).toFixed(1)}%</title>
      </rect>`
    );
    cumPts.push(`${cx.toFixed(1)},${y2(exCum[idx]).toFixed(1)}`);
    if (n <= 12 || idx % 2 === 0 || idx === n - 1) {
      xLabels.push(`<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10" font-family="monospace" fill="#6b7280">${d.trading_day.slice(5)}</text>`);
    }
  });

  const lastBench = navBench[navBench.length - 1];
  const lastStrat = navStrat[navStrat.length - 1];
  const lastCumEx = exCum[exCum.length - 1];

  return `
    <svg viewBox="0 0 ${W} ${H}" class="fig-svg" preserveAspectRatio="xMidYMid meet">
      <text x="${padL}" y="13" font-size="11" font-weight="700" fill="#111827">Panel A：累计收益率曲线（基准 vs 分析师观点多头控仓）</text>
      ${y1Ticks.join("")}
      <polyline fill="none" stroke="#6b7280" stroke-width="1.8" stroke-dasharray="5,4" points="${benchPts}"/>
      <polyline fill="none" stroke="#1d4ed8" stroke-width="2.2" points="${stratPts}"/>
      <circle cx="${xNav(n).toFixed(1)}" cy="${y1(lastBench).toFixed(1)}" r="3.2" fill="#6b7280"/>
      <circle cx="${xNav(n).toFixed(1)}" cy="${y1(lastStrat).toFixed(1)}" r="3.8" fill="#1d4ed8"/>

      <text x="${padL}" y="${top2 + 12}" font-size="11" font-weight="700" fill="#111827">Panel B：每日超额收益（柱，bp）与累计超额曲线（实线，${lastCumEx >= 0 ? "+" : ""}${lastCumEx.toFixed(1)} bp）</text>
      ${y2Ticks.join("")}
      ${bars.join("")}
      <polyline fill="none" stroke="${lastCumEx >= 0 ? "#15803d" : "#b91c1c"}" stroke-width="2" points="${xNav(0).toFixed(1)},${y2Zero.toFixed(1)} ${cumPts.join(" ")}"/>
      ${xLabels.join("")}
    </svg>
  `;
}

function renderAll() {
  const d = st.data;
  if (!d) return;
  const meta = d.index_meta || {};
  const win = d.window || {};
  const sum = d.summary_raw;

  document.getElementById("paper-meta").textContent =
    `${meta.source || "南华商品指数 2026 权重"} · 评估窗口：${win.start_date || "—"} 至 ${win.end_date || "—"}（共 ${win.actual_days} 个交易日） · 当前已覆盖 NHCI 成分 ${meta.covered_count}/${meta.constituent_count} 个（权重 ${(meta.covered_weight * 100).toFixed(2)}%）`;

  // Missing constituents alert banner
  const gapEl = document.getElementById("gap-banner");
  const missing = d.missing_constituents || [];
  if (missing.length) {
    gapEl.hidden = false;
    const chips = missing
      .map(
        (m) =>
          `<span class="tag" style="background:#fff;border-color:#fde68a;color:#92400e;">${esc(m.symbol)} ${esc(m.name)} (${(m.weight * 100).toFixed(2)}% · 研报 ${m.reports_done}/${m.reports_total}篇)</span>`
      )
      .join("");
    gapEl.innerHTML = `
      <div><strong>NHCI 成分覆盖缺口（${missing.length} 个品种不足 3 天观点，合计权重 ${(meta.missing_weight * 100).toFixed(2)}%，当前按中性 1.00× 基准持有）：</strong></div>
      <div class="gap-chips">${chips}</div>
    `;
  } else {
    gapEl.hidden = true;
  }

  // KPI strip
  document.getElementById("kpi-grid").innerHTML = `
    <div class="kpi-card">
      <span>NHCI 基准 ${sum.n_days} 日收益</span>
      <strong class="${numCls(sum.cum_benchmark)}">${fmtPct(sum.cum_benchmark)}</strong>
      <small>全 20 成分官方权重 1.00×</small>
    </div>
    <div class="kpi-card">
      <span>观点控仓 ${sum.n_days} 日收益</span>
      <strong class="${numCls(sum.cum_strategy)}">${fmtPct(sum.cum_strategy)}</strong>
      <small>严格 T-1 研报 → T 日持仓</small>
    </div>
    <div class="kpi-card" style="border-color:${sum.cum_excess >= 0 ? "var(--emerald-border)" : "var(--rose-border)"};background:${sum.cum_excess >= 0 ? "var(--emerald-bg)" : "var(--rose-bg)"};">
      <span>${sum.n_days} 日累计超额 (Alpha)</span>
      <strong class="${numCls(sum.cum_excess)}">${fmtPct(sum.cum_excess)}</strong>
      <small>${sum.cum_excess_bp >= 0 ? "+" : ""}${sum.cum_excess_bp.toFixed(1)} bp${sum.ir_ann !== null ? ` · 年化IR ${sum.ir_ann.toFixed(2)}` : ""}</small>
    </div>
    <div class="kpi-card">
      <span>超额日胜率</span>
      <strong>${(sum.excess_win_rate * 100).toFixed(1)}%</strong>
      <small>${sum.excess_win_days} / ${sum.n_days} 个交易日跑赢</small>
    </div>
    <div class="kpi-card">
      <span>最大回撤（控仓 vs 基准）</span>
      <strong>${fmtPct(sum.mdd_strategy, 2, false)}</strong>
      <small>基准回撤 ${fmtPct(sum.mdd_benchmark, 2, false)}</small>
    </div>
    <div class="kpi-card">
      <span>平均多头总仓位</span>
      <strong>${(sum.avg_exposure * 100).toFixed(1)}%</strong>
      <small>区间 ${(sum.min_exposure * 100).toFixed(1)}% ～ ${(sum.max_exposure * 100).toFixed(1)}%</small>
    </div>
  `;

  document.getElementById("fig1-legend").textContent =
    "虚线：NHCI 100% 基准多头 ｜ 蓝线：分析师 gate_long 绝对多头仓位门控 ｜ 柱：当日超额 (bp)";
  document.getElementById("fig1-wrap").innerHTML = renderDualSvg(d.daily || []);

  // Table 1: Constituents audit & attribution
  const rows = [...(d.constituents || [])];
  if (st.attrSort === "excess") {
    rows.sort((a, b) => b.raw_excess_contrib - a.raw_excess_contrib);
  } else if (st.attrSort === "gap") {
    const rank = { missing: 0, partial: 1, covered: 2 };
    rows.sort((a, b) => (rank[a.status] - rank[b.status]) || (b.weight - a.weight));
  } else {
    rows.sort((a, b) => b.weight - a.weight);
  }

  document.getElementById("tbl-constituents").innerHTML = `
    <thead>
      <tr>
        <th>代码</th>
        <th>NHCI 成分品种</th>
        <th class="right">官方权重</th>
        <th>研报覆盖状态</th>
        <th class="right">已跑 / 库内</th>
        <th class="right">有效信号日</th>
        <th class="right">最新信号 a_s</th>
        <th class="right">最新多头乘数</th>
        <th class="right">窗口平均乘数</th>
        <th class="right">品种20日涨跌</th>
        <th class="right">基准贡献</th>
        <th class="right">控仓贡献</th>
        <th class="right">超额贡献 (bp)</th>
      </tr>
    </thead>
    <tbody>
      ${rows
        .map((r) => {
          const stTag =
            r.status === "covered"
              ? '<span class="tag cov-done">已覆盖</span>'
              : r.status === "partial"
                ? `<span class="tag cov-part">偏少 (${r.view_days}天)</span>`
                : '<span class="tag dir-down">缺失 · 待补跑</span>';
          const sc = r.raw_contrib;
          const ex = r.raw_excess_contrib;
          const asTxt = r.latest_norm_signal !== null && r.latest_norm_signal !== undefined
            ? (r.latest_norm_signal > 0 ? `+${r.latest_norm_signal.toFixed(2)}` : r.latest_norm_signal.toFixed(2))
            : "—";
          return `
            <tr>
              <td class="mono"><strong>${esc(r.symbol)}</strong></td>
              <td>${esc(r.name)}</td>
              <td class="right mono">${(r.weight * 100).toFixed(2)}%</td>
              <td>${stTag}</td>
              <td class="right mono">${r.reports_done} / ${r.reports_total}</td>
              <td class="right mono">${r.active_signal_days} / ${st.data.window.actual_days}</td>
              <td class="right ${numCls(r.latest_norm_signal)}">${asTxt}</td>
              <td class="right mono" style="color:${r.latest_gate_long > 1.001 ? "var(--emerald)" : r.latest_gate_long < 0.999 ? "var(--rose)" : "var(--text-muted)"};">×${r.latest_gate_long.toFixed(2)}</td>
              <td class="right mono">×${r.avg_gate_long.toFixed(2)}</td>
              <td class="right ${numCls(r.bench_cum_ret)}">${fmtPct(r.bench_cum_ret)}</td>
              <td class="right ${numCls(r.bench_contrib)}">${fmtBp(r.bench_contrib)}</td>
              <td class="right ${numCls(sc)}">${fmtBp(sc)}</td>
              <td class="right ${numCls(ex)}">${fmtBp(ex)}</td>
            </tr>
          `;
        })
        .join("")}
    </tbody>
  `;

  // Table 2: Daily ledger (newest first)
  const dailyDesc = [...(d.daily || [])].reverse();
  document.getElementById("tbl-daily").innerHTML = `
    <thead>
      <tr>
        <th>交易日 (t)</th>
        <th class="right">基准日收益</th>
        <th class="right">控仓日收益</th>
        <th class="right">当日超额 (bp)</th>
        <th class="right">累计净值 (基准)</th>
        <th class="right">累计净值 (控仓)</th>
        <th class="right">累计超额 (bp)</th>
        <th class="right">多头总仓位</th>
        <th class="right">信号覆盖权重</th>
        <th class="right">加仓 / 减仓 / 中性</th>
      </tr>
    </thead>
    <tbody>
      ${dailyDesc
        .map((r) => {
          const sr = r.raw_ret;
          const ex = r.raw_excess;
          const navS = r.nav_raw;
          const cex = r.cum_excess_raw;
          const exp = r.gross_exposure;
          return `
            <tr>
              <td class="mono"><strong>${esc(r.trading_day)}</strong></td>
              <td class="right ${numCls(r.bench_ret)}">${fmtPct(r.bench_ret)}</td>
              <td class="right ${numCls(sr)}">${fmtPct(sr)}</td>
              <td class="right ${numCls(ex)}">${fmtBp(ex)}</td>
              <td class="right mono">${r.nav_bench.toFixed(4)}</td>
              <td class="right mono">${navS.toFixed(4)}</td>
              <td class="right ${numCls(cex)}">${fmtBp(cex)}</td>
              <td class="right mono">${(exp * 100).toFixed(1)}%</td>
              <td class="right mono">${(r.active_weight * 100).toFixed(1)}%</td>
              <td class="right mono">${r.n_overweight} / ${r.n_underweight} / ${r.n_neutral}</td>
            </tr>
          `;
        })
        .join("")}
    </tbody>
  `;
}

document.getElementById("window-select").addEventListener("change", (e) => {
  st.window = Number(e.target.value);
  loadData();
});
document.getElementById("attr-sort").addEventListener("change", (e) => {
  st.attrSort = e.target.value;
  renderAll();
});

loadData();
