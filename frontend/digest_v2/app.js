const state = {
  workspaceView: "matrix",
  reports: [],
  reportsLoaded: false,
  selectedSha: null,
  detail: null,
  activeKind: "all",
  lbPage: 1,
  lbBboxes: [],
  lbTextMode: false,
  expandedTables: new Set(),
  matrixData: null,
  matrixHasItems: false,
  matrixLoadedProduct: null,
  matrixReqSeq: 0,
  overviewProducts: [],
  overviewStats: null,
  allProductsMeta: null,
  productLiteCache: new Map(),
  productBucketsCache: new Map(),
  matrixGroupBy: "analyst_view",
  matrixOnlyVerified: false,
  matrixSelectedCell: null,
  calendarProduct: null,
  calendarDate: null,
  kgSelectedNode: null,
  imaCsrf: null,
  imaQrUrl: null,
  imaPollTimer: null,
};

let kgResizeObserver = null;

const NET_STANCE_LABELS = {
  bullish: "偏多 ↑",
  bearish: "偏空 ↓",
  range: "震荡 ↔",
  mixed: "多空分歧",
  neutral: "中性 →",
  descriptive_only: "仅基本面描述",
  unknown: "待定",
};

const IMP_LABELS = {
  bullish: "偏多 ↑",
  bearish: "偏空 ↓",
  neutral: "中性 →",
  range: "震荡 ↔",
  two_sided: "多空交织",
  unknown: "方向待定",
  up: "偏多 ↑",
  down: "偏空 ↓",
  flat: "中性 →",
};

const STANCE_LABELS = {
  price_outlook: "价格判断",
  trading_strategy: "操作策略",
  fundamental_driver: "基本面驱动",
  risk_watch: "风险关注",
};

const HORIZON_LABELS = {
  daily: "日内",
  short_term: "短期",
  medium_term: "中期",
  long_term: "长期",
  unspecified: "未指明期限",
};

const CONVICTION_LABELS = {
  strong: "明确/强",
  moderate: "偏/预计",
  hedged: "谨慎/条件",
  unknown: "未明",
};

const ACTION_LABELS = {
  long: "建议做多",
  short: "建议做空",
  reduce: "减仓",
  hold: "持有",
  wait_and_see: "观望",
  range_trade: "区间操作",
  spread: "套利/月差",
  none: "",
};

const METRIC_DIR_LABELS = {
  tight_or_draw: "偏紧 / 去库 / 收缩",
  loose_or_build: "宽松 / 累库 / 过剩",
  up: "上行",
  down: "下行",
  flat: "持稳",
  range: "区间波动",
  unknown: "未明",
};

const TOPIC_LABELS = {
  price: "价格判断",
  supply: "供给",
  demand: "需求",
  inventory: "库存",
  cost_profit: "成本利润",
  basis_spread: "基差月差",
  policy: "政策",
  risk: "风险",
  other: "综合",
};

const MEASURE_LABELS = {
  level: "绝对水平",
  absolute_change: "绝对变动",
  relative_change: "涨跌幅",
  rate_change: "百分点变化",
  range: "价格区间",
  qualitative_state: "定性状态",
  unknown: "未明量型",
};

const COMP_LABELS = {
  yoy: "同比",
  mom: "月环比",
  wow: "周环比",
  dod: "日环比",
  explicit_reference: "明示基期",
  unknown: "",
};

const STATUS_LABELS = {
  verified: "已核验",
  code_validated: "代码校验",
  needs_revision: "待复核修订",
  needs_code_repair: "待核修",
  review_required: "待核",
  rejected: "已驳回",
};

const ELIGIBILITY_LABELS = {
  actionable: "最终结论 · 入票",
  descriptive_driver: "基本面驱动 (参考)",
  technical_range_not_conclusion: "支撑压力区间 (非结论)",
  historical_recap_not_conclusion: "历史回顾/股价 (非结论)",
  conditional_or_risk: "条件/风险项",
  third_party_cited: "第三方转引",
  pending_review: "待核",
  no_directional_stance: "无方向评分",
};

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

async function fetchPb(url, decoder) {
  const res = await fetch(url, { headers: { Accept: "application/x-protobuf" } });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const buf = await res.arrayBuffer();
  return decoder(buf);
}

function unionBbox(bboxes) {
  if (!bboxes || !bboxes.length) return null;
  let x0 = 1, y0 = 1, x1 = 0, y1 = 0;
  for (const b of bboxes) {
    if (!Array.isArray(b) || b.length !== 4) continue;
    x0 = Math.min(x0, b[0]);
    y0 = Math.min(y0, b[1]);
    x1 = Math.max(x1, b[2]);
    y1 = Math.max(y1, b[3]);
  }
  if (x0 >= x1 || y0 >= y1) return null;
  return [x0, y0, x1, y1];
}

function computeCropRegion(box) {
  const padX = 0.04, padY = 0.035;
  let x0 = Math.max(0, box[0] - padX);
  let y0 = Math.max(0, box[1] - padY);
  let x1 = Math.min(1, box[2] + padX);
  let y1 = Math.min(1, box[3] + padY);
  if (x1 - x0 < 0.36) {
    const cx = (x0 + x1) / 2;
    x0 = Math.max(0, cx - 0.18);
    x1 = Math.min(1, cx + 0.18);
  }
  if (y1 - y0 < 0.11) {
    const cy = (y0 + y1) / 2;
    y0 = Math.max(0, cy - 0.055);
    y1 = Math.min(1, cy + 0.055);
  }
  return [x0, y0, x1, y1];
}

function shotInfo(sha, page, bboxes) {
  const box = unionBbox(bboxes);
  if (!box) {
    return {
      url: `/api/v2/page-image?sha=${encodeURIComponent(sha)}&page=${page}`,
      relBox: null,
    };
  }
  const crop = computeCropRegion(box);
  const cw = crop[2] - crop[0], ch = crop[3] - crop[1];
  const relBox = [
    ((box[0] - crop[0]) / cw) * 100,
    ((box[1] - crop[1]) / ch) * 100,
    ((box[2] - box[0]) / cw) * 100,
    ((box[3] - box[1]) / ch) * 100,
  ];
  return {
    url: `/api/v2/crop-image?sha=${encodeURIComponent(sha)}&page=${page}&bbox=${box.map((v) => v.toFixed(4)).join(",")}`,
    relBox,
  };
}

function isAdmittedStatus(st) {
  return st === "verified" || st === "code_validated";
}

function statusClass(st) {
  if (isAdmittedStatus(st)) return "verified";
  if (st === "rejected") return "rejected";
  return "pending";
}

function impClass(imp) {
  if (imp === "bullish" || imp === "up") return "dir-up";
  if (imp === "bearish" || imp === "down") return "dir-down";
  if (imp === "range" || imp === "flat" || imp === "neutral") return "dir-range";
  if (imp === "mixed" || imp === "two_sided") return "dir-mixed";
  return "";
}

function polarityKind(val) {
  if (val === null || val === undefined || val === "") return "ctx";
  const n = Number(val);
  if (Number.isNaN(n)) return "ctx";
  if (n > 0.05) return "pos";
  if (n < -0.05) return "neg";
  return "neu";
}

function polarityColor(kind) {
  if (kind === "pos") return "#15803d";
  if (kind === "neg") return "#b91c1c";
  if (kind === "neu") return "#a16207";
  if (kind === "cyan") return "#1d4ed8";
  if (kind === "accent") return "#1d4ed8";
  return "#6b7280";
}

function fmtScore(val) {
  if (val === null || val === undefined || val === "") return "—";
  const n = Number(val);
  if (Number.isNaN(n)) return "—";
  const s = n.toFixed(2).replace(/\.00$/, "");
  return n > 0 ? `+${s}` : s;
}

function fmtNumCell(val) {
  if (val === null || val === undefined) return '<span class="av-null">—</span>';
  const cls = val > 0.05 ? "pos" : val < -0.05 ? "neg" : "neu";
  return `<span class="av-num ${cls}">${esc(fmtScore(val))}</span>`;
}

function viewDisplayImp(v) {
  return v.price_implication || v.price_direction || v.direction || "unknown";
}

async function loadOverview() {
  const data = await fetchPb("/api/v2/overview.pb", PbCodec.decodeOverview);
  const s = data.stats || {};
  state.overviewStats = s;
  state.overviewProducts = data.products || [];
  document.getElementById("kpi-runs").textContent = s.runs ?? 0;
  document.getElementById("kpi-views").textContent = `${s.views_verified ?? 0}/${s.views_total ?? 0}`;
  document.getElementById("kpi-facts").textContent = `${s.facts_verified ?? 0}/${s.facts_total ?? 0}`;

  const prodSel = document.getElementById("filter-product");
  for (const p of data.products || []) {
    const opt = document.createElement("option");
    opt.value = p;
    opt.textContent = p;
    prodSel.appendChild(opt);
  }
  const pubSel = document.getElementById("filter-publisher");
  for (const pub of data.publishers || []) {
    const opt = document.createElement("option");
    opt.value = pub;
    opt.textContent = pub;
    pubSel.appendChild(opt);
  }
  if (state.matrixData) {
    renderProductDateMatrix();
  }
}

async function loadReports() {
  const params = new URLSearchParams();
  const q = document.getElementById("filter-q").value.trim();
  const product = document.getElementById("filter-product").value;
  const publisher = document.getElementById("filter-publisher").value;
  const sort = document.getElementById("filter-sort").value;
  const hasViews = document.getElementById("filter-has-views").checked;
  if (q) params.set("q", q);
  if (product) params.set("product", product);
  if (publisher) params.set("publisher", publisher);
  if (sort) params.set("sort", sort);
  if (hasViews) params.set("has_views", "1");

  const data = await fetchPb(`/api/v2/reports.pb?${params.toString()}`, PbCodec.decodeReportsList);
  state.reports = data.reports || [];
  state.reportsLoaded = true;
  renderReportList();

  if (state.reports.length && !state.reports.some((r) => r.pdf_sha256 === state.selectedSha)) {
    selectReport(state.reports[0].pdf_sha256);
  }
}

function _matrixFilterParams({ lite = false, forceProduct = null } = {}) {
  const params = new URLSearchParams();
  const q = document.getElementById("filter-q").value.trim();
  const product = forceProduct !== null ? forceProduct : document.getElementById("filter-product").value;
  const publisher = document.getElementById("filter-publisher").value;
  if (q) params.set("q", q);
  if (product) params.set("product", product);
  if (publisher) params.set("publisher", publisher);
  if (state.matrixOnlyVerified) params.set("status", "verified");
  params.set("slim", "1");
  if (lite) params.set("lite", "1");
  return params;
}

function _matrixCacheKey(prod) {
  return `${prod || ""}::${document.getElementById("filter-q").value.trim()}::${document.getElementById("filter-publisher").value}::${state.matrixOnlyVerified ? "1" : "0"}`;
}

function _clearMatrixCaches() {
  state.productLiteCache.clear();
  state.productBucketsCache.clear();
}

async function _fetchProductLiteCached(prod) {
  const key = _matrixCacheKey(prod);
  let data = state.productLiteCache.get(key);
  if (!data) {
    const params = _matrixFilterParams({ lite: true, forceProduct: prod });
    data = await fetchPb(`/api/v2/product-matrix.pb?${params.toString()}`, PbCodec.decodeProductMatrix);
    state.productLiteCache.set(key, data);
  }
  return data;
}

async function _fetchProductFullCached(prod) {
  const key = _matrixCacheKey(prod);
  let data = state.productBucketsCache.get(key);
  if (!data) {
    const params = _matrixFilterParams({ lite: false, forceProduct: prod });
    data = await fetchPb(`/api/v2/product-matrix.pb?${params.toString()}`, PbCodec.decodeProductMatrix);
    state.productBucketsCache.set(key, data);
  }
  return data;
}

async function loadProductMatrix() {
  const reqSeq = ++state.matrixReqSeq;
  const isSingleProdMode = state.matrixGroupBy === "analyst_view" || state.matrixGroupBy === "calendar";
  const q = document.getElementById("filter-q").value.trim();
  const filterProd = document.getElementById("filter-product").value;
  const publisher = document.getElementById("filter-publisher").value;

  let data;
  let hasItems = false;
  let loadedProd = "";

  if (isSingleProdMode && (filterProd || (!q && !publisher))) {
    // Homepage & single-product browsing: fetch ONLY the selected product (~100 KB gz instead of 33 MB!).
    let targetProd =
      filterProd ||
      state.calendarProduct ||
      (state.overviewProducts.includes("螺纹钢") ? "螺纹钢" : state.overviewProducts[0]) ||
      "螺纹钢";
    data = await _fetchProductLiteCached(targetProd);
    if (reqSeq !== state.matrixReqSeq) return;
    if (!(data.buckets || []).length && !filterProd && !q && !publisher) {
      // Fallback if default product has no data under current filter (e.g. only_verified)
      const allParams = _matrixFilterParams({ lite: true, forceProduct: "" });
      const allData = await fetchPb(`/api/v2/product-matrix.pb?${allParams.toString()}`, PbCodec.decodeProductMatrix);
      if (reqSeq !== state.matrixReqSeq) return;
      if (!state.matrixOnlyVerified) state.allProductsMeta = allData.products || [];
      const firstProd = (allData.products || [])[0]?.product;
      if (firstProd && firstProd !== targetProd) {
        targetProd = firstProd;
        data = await _fetchProductLiteCached(targetProd);
        if (reqSeq !== state.matrixReqSeq) return;
      } else {
        data = allData;
        targetProd = "";
      }
    }
    if (targetProd) state.calendarProduct = targetProd;
    loadedProd = targetProd;
    hasItems = false;
  } else if (isSingleProdMode) {
    // Unfiltered product with active q / publisher search: load compact all-products summary, then enrich selected product.
    const allParams = _matrixFilterParams({ lite: true, forceProduct: "" });
    const summaryData = await fetchPb(`/api/v2/product-matrix.pb?${allParams.toString()}`, PbCodec.decodeProductMatrix);
    if (reqSeq !== state.matrixReqSeq) return;
    const chosen = chooseDefaultProduct(summaryData.products || []);
    if (chosen) {
      const prodData = await _fetchProductLiteCached(chosen);
      if (reqSeq !== state.matrixReqSeq) return;
      state.calendarProduct = chosen;
      data = {
        ...prodData,
        products: summaryData.products || prodData.products || [],
        summary: summaryData.summary || prodData.summary || {},
      };
      loadedProd = chosen;
    } else {
      data = summaryData;
      loadedProd = "";
    }
    hasItems = false;
  } else if (filterProd) {
    // Crosstab mode narrowed to a single product: full items are small and cached per product.
    data = await _fetchProductFullCached(filterProd);
    if (reqSeq !== state.matrixReqSeq) return;
    loadedProd = filterProd;
    hasItems = true;
  } else {
    // Crosstab mode across all products: fetch compact lite summary (<1 MB) and lazy-load cell items on click!
    const allParams = _matrixFilterParams({ lite: true, forceProduct: "" });
    data = await fetchPb(`/api/v2/product-matrix.pb?${allParams.toString()}`, PbCodec.decodeProductMatrix);
    if (reqSeq !== state.matrixReqSeq) return;
    if (!q && !publisher && !state.matrixOnlyVerified) {
      state.allProductsMeta = data.products || [];
    }
    loadedProd = "";
    hasItems = false;
  }

  state.matrixData = data;
  state.matrixHasItems = hasItems;
  state.matrixLoadedProduct = loadedProd;
  if (
    state.matrixSelectedCell &&
    !(data.buckets || []).some(
      (b) => b.product === state.matrixSelectedCell.product && b.report_date === state.matrixSelectedCell.date
    )
  ) {
    state.matrixSelectedCell = null;
  }
  renderProductDateMatrix();
}

async function ensureProductBucketItems(prod, dateStr, detailEl) {
  let prodData = state.productBucketsCache.get(_matrixCacheKey(prod));
  if (!prodData) {
    detailEl.hidden = false;
    detailEl.innerHTML = '<div class="empty-hero" style="min-height:80px;">正在通过 Protobuf 加载当日观点卡片与红框坐标…</div>';
    prodData = await _fetchProductFullCached(prod);
  }
  if (state.calendarProduct !== prod || state.calendarDate !== dateStr) return;
  const fullBucket = (prodData.buckets || []).find((b) => b.product === prod && b.report_date === dateStr);
  if (fullBucket) {
    detailEl.hidden = false;
    detailEl.innerHTML = renderBucketCard(fullBucket, true);
    wireMatrixCardActions(detailEl);
  } else {
    detailEl.hidden = true;
  }
}

async function ensureCrosstabCellItems(prod, dateStr, gridEl) {
  let prodData = state.productBucketsCache.get(_matrixCacheKey(prod));
  if (!prodData) {
    gridEl.innerHTML = '<div class="empty-hero" style="min-height:80px;">正在通过 Protobuf 加载该单元格完整观点卡片与原页红框…</div>';
    prodData = await _fetchProductFullCached(prod);
  }
  if (
    !state.matrixSelectedCell ||
    state.matrixSelectedCell.product !== prod ||
    state.matrixSelectedCell.date !== dateStr
  ) {
    return;
  }
  const fullBucket = (prodData.buckets || []).find((b) => b.product === prod && b.report_date === dateStr);
  if (fullBucket) {
    gridEl.innerHTML = `
      <div class="pd-section">
        <div class="pd-section-head">
          <div class="pd-section-title">
            <span>${esc(prod)} · ${esc(dateStr)}</span>
            <span class="tag">${fullBucket.counts?.total || 0} 条观点</span>
          </div>
        </div>
        ${renderBucketCard(fullBucket, true)}
      </div>
    `;
    wireMatrixCardActions(gridEl);
  } else {
    gridEl.innerHTML = '<div class="empty-hero">该单元格暂无观点卡片。</div>';
  }
}

function chooseDefaultProduct(products) {
  const filterProd = document.getElementById("filter-product").value;
  if (filterProd && products.some((p) => p.product === filterProd)) {
    return filterProd;
  }
  if (state.calendarProduct && products.some((p) => p.product === state.calendarProduct)) {
    return state.calendarProduct;
  }
  if (products.some((p) => p.product === "螺纹钢")) return "螺纹钢";
  return products.length ? products[0].product : null;
}

/* ==========================================================================
   BUCKET & CALENDAR RENDERING
   ========================================================================== */
function renderBucketCard(b, showGroupedRoles = false) {
  const q = b.quant || {};
  const stanceText = NET_STANCE_LABELS[b.net_stance] || b.net_stance;
  const authorChips = (q.authors && q.authors.length ? q.authors : b.publishers || [])
    .slice(0, 8)
    .map((a) => `<span class="tag kind-view">${esc(a)}</span>`)
    .join("");
  const actions = (b.actions || [])
    .map((a) => `<span class="tag kind-view">${esc(ACTION_LABELS[a] || a)}</span>`)
    .join("");
  const drivers = (b.drivers || []).map((d) => `<span class="tag">${esc(d)}</span>`).join("");
  const reportBtns = (b.reports || [])
    .map(
      (r) =>
        `<button class="btn-secondary btn-sm" data-open-report="${esc(r.pdf_sha256)}">${esc(
          r.title.replace(/\.pdf$/i, "")
        )} ↗</button>`
    )
    .join("");

  const concScore = q.conclusion_score !== null && q.conclusion_score !== undefined ? q.conclusion_score : null;
  const scoreBadge = concScore !== null
    ? `<span class="tag ${concScore > 0 ? "dir-up" : concScore < 0 ? "dir-down" : "dir-range"}">一致预期 ${esc(fmtScore(concScore))}</span>`
    : (q.conclusion_score_incl_pending !== null && q.conclusion_score_incl_pending !== undefined
      ? `<span class="tag pending">待核结论分 ${esc(fmtScore(q.conclusion_score_incl_pending))}</span>`
      : '<span class="tag">无明确最终结论</span>');
  const driverBalanceBadge = q.driver_balance_score !== null && q.driver_balance_score !== undefined
    ? `<span class="tag">基本面净分 ${esc(fmtScore(q.driver_balance_score))} (多${q.bull_drivers ?? 0}/空${q.bear_drivers ?? 0})</span>`
    : "";
  const cov = b.coverage || {};
  const catTotal = cov.catalog_total ?? (b.reports || []).length;
  const procCount = cov.processed_count ?? (b.reports || []).length;
  const instCount = cov.institution_count ?? (b.publishers || []).length;
  const instListStr = (cov.institutions && cov.institutions.length ? cov.institutions : b.publishers || []).join("、");
  const covDone = catTotal > 0 && procCount >= catTotal;
  const covBadge = `<span class="tag ${covDone ? "cov-done" : "cov-part"}" title="当日机构：${esc(instListStr || "未知")}">当日共 ${catTotal} 篇 · 已处理 ${procCount}/${catTotal} 篇 · ${instCount} 家机构</span>`;

  const items = b.items || [];
  let cardsHtml = "";
  if (showGroupedRoles) {
    const allConc = items.filter((it) => it.view_role === "final_conclusion");
    const concItems = allConc.filter((it) => it.is_horizon_canonical !== false);
    const dupConc = allConc.filter((it) => it.is_horizon_canonical === false);
    const driverItems = items.filter((it) => it.view_role !== "final_conclusion");
    const dupBadge = dupConc.length ? ` · 已折叠同篇同周期复述 ${dupConc.length} 条` : "";
    cardsHtml = `
      <div class="cal-role-group">
        <div class="cal-role-title">★ 分析师最终结论（单篇单周期去重 · 1 篇 = 1 票）<span>${concItems.length} 条${dupBadge}</span></div>
        ${concItems.length ? concItems.map((v) => renderViewCard(v, v.pdf_sha256)).join("") : '<div class="empty-hero" style="min-height:64px;font-size:12.5px;">本日研报未给出明确最终价格结论或操作建议，仅作基本面客观描述。</div>'}
        ${dupConc.length ? `
          <details class="dup-fold">
            <summary>查看被折叠的同篇跨页/同周期复述 (${dupConc.length} 条)</summary>
            <div class="pd-bucket-cards" style="margin-top:8px;">${dupConc.map((v) => renderViewCard(v, v.pdf_sha256)).join("")}</div>
          </details>
        ` : ""}
      </div>
      ${driverItems.length ? `
        <div class="cal-role-group">
          <div class="cal-role-title drivers">基本面多空驱动 & 风险关注（独立参考，不污染结论投票）<span>${driverItems.length} 条</span></div>
          ${driverItems.map((v) => renderViewCard(v, v.pdf_sha256)).join("")}
        </div>
      ` : ""}
    `;
  } else {
    cardsHtml = items.map((v) => renderViewCard(v, v.pdf_sha256)).join("");
  }

  return `
    <section class="pd-bucket" data-bucket-key="${esc(b.product)}::${esc(b.report_date)}">
      <div class="pd-bucket-head">
        <div class="pd-bucket-left">
          <div class="pd-bucket-meta">
            <span class="tag kind-view">${esc(b.product)}</span>
            <span class="tag slot">${esc(b.report_date)}</span>
            <span class="tag ${impClass(b.net_stance)}">${esc(stanceText)}</span>
            ${covBadge}
            ${scoreBadge}
            ${driverBalanceBadge}
            ${authorChips}
            ${actions}
          </div>
          ${b.headline ? `<div class="pd-bucket-headline"><strong>分析师最终结论：</strong>${esc(b.headline)}</div>` : '<div class="pd-bucket-headline" style="border-left-color:#64748b;color:var(--text-muted);">本日研报未提取到明确的“最终结论”，下方为基本面正反描述性观点。</div>'}
          ${drivers ? `<div class="pd-bucket-meta">${drivers}</div>` : ""}
        </div>
        <div class="pd-bucket-links">${reportBtns}</div>
      </div>
      <div class="pd-bucket-cards">${cardsHtml}</div>
    </section>
  `;
}

function buildCalendarMonths(bucketsForProd) {
  const byDate = new Map();
  for (const b of bucketsForProd) {
    if (/^\d{4}-\d{2}-\d{2}$/.test(b.report_date)) byDate.set(b.report_date, b);
  }
  const monthsMap = new Map();
  for (const dstr of byDate.keys()) {
    const ym = dstr.slice(0, 7);
    if (!monthsMap.has(ym)) monthsMap.set(ym, new Map());
    monthsMap.get(ym).set(dstr, byDate.get(dstr));
  }
  return Array.from(monthsMap.entries()).sort((a, b) => (a[0] < b[0] ? 1 : -1));
}

function wireMatrixCardActions(containerEl) {
  containerEl.querySelectorAll("[data-open-report]").forEach((btn) => {
    btn.addEventListener("click", async (e) => {
      e.stopPropagation();
      switchWorkspaceView("reports");
      await selectReport(btn.dataset.openReport);
    });
  });
  containerEl.querySelectorAll("[data-zoom-page]").forEach((el) => {
    el.addEventListener("click", async (e) => {
      e.stopPropagation();
      const pno = Number(el.dataset.zoomPage);
      const card = el.closest("[data-card-id]");
      const sha = el.dataset.zoomSha || card?.dataset.cardSha || state.selectedSha;
      let bboxes = [];
      try {
        bboxes = JSON.parse(el.dataset.zoomBbox || "[]");
      } catch (_) {}
      await openLightboxFor(sha, pno, bboxes);
    });
  });
}

function renderCalendarMode(data) {
  const buckets = data.buckets || [];
  const products = data.products || [];
  const calEl = document.getElementById("pd-calendar");
  const detailEl = document.getElementById("cal-day-detail");

  if (!products.length) {
    calEl.innerHTML = '<div class="empty-hero">暂无符合条件的主观观点。</div>';
    detailEl.hidden = true;
    return;
  }

  state.calendarProduct = chooseDefaultProduct(products);
  const prodBuckets = buckets.filter((b) => b.product === state.calendarProduct);
  if (!state.calendarDate || !prodBuckets.some((b) => b.report_date === state.calendarDate)) {
    state.calendarDate = prodBuckets.length ? prodBuckets[0].report_date : null;
  }

  const months = buildCalendarMonths(prodBuckets);
  if (!months.length) {
    calEl.innerHTML = '<div class="empty-hero">该品种暂无带有效日期的记录。</div>';
    detailEl.hidden = true;
    return;
  }

  calEl.innerHTML = months
    .map(([ym, dayMap]) => {
      const [yStr, mStr] = ym.split("-");
      const y = Number(yStr), m = Number(mStr);
      const firstDay = new Date(Date.UTC(y, m - 1, 1));
      const daysInMonth = new Date(Date.UTC(y, m, 0)).getUTCDate();
      const startOffset = (firstDay.getUTCDay() + 6) % 7;
      const totalCells = Math.ceil((startOffset + daysInMonth) / 7) * 7;

      const cells = [];
      for (let idx = 0; idx < totalCells; idx++) {
        const dayNum = idx - startOffset + 1;
        if (dayNum < 1 || dayNum > daysInMonth) {
          cells.push('<div class="cal-cell-empty out"></div>');
          continue;
        }
        const dstr = `${yStr}-${mStr}-${String(dayNum).padStart(2, "0")}`;
        const b = dayMap.get(dstr);
        if (!b) {
          cells.push(`<div class="cal-cell-empty"><span>${m}/${dayNum}</span><span style="font-size:10px;">无研报</span></div>`);
          continue;
        }
        const q = b.quant || {};
        const stanceLabel = NET_STANCE_LABELS[b.net_stance] || b.net_stance;
        const cScore = q.conclusion_score !== null && q.conclusion_score !== undefined ? ` ${fmtScore(q.conclusion_score)}` : "";
        const authors = (q.authors && q.authors.length ? q.authors : b.publishers || []);
        const authorLine = authors.length ? `${authors[0]}${authors.length > 1 ? ` +${authors.length - 1}` : ""}` : "未知机构";
        const preview = b.headline
          ? b.headline.replace(/^【[^】]+】[^：]+：/, "")
          : `仅基本面描述（多${q.bull_drivers ?? 0}/空${q.bear_drivers ?? 0}）`;
        const cov = b.coverage || {};
        const catTotal = cov.catalog_total ?? (b.reports || []).length;
        const procCount = cov.processed_count ?? (b.reports || []).length;
        const instCount = cov.institution_count ?? (b.publishers || []).length;
        const instTip = (cov.institutions && cov.institutions.length ? cov.institutions : b.publishers || []).join("、");
        const covFull = catTotal > 0 && procCount >= catTotal;
        const isSel = dstr === state.calendarDate;

        cells.push(`
          <button class="cal-card st-${esc(b.net_stance)} ${isSel ? "active" : ""}" data-cal-date="${dstr}">
            <div class="cal-card-top">
              <span class="cal-day-num">${m}/${dayNum}</span>
              <span class="cal-stance-pill">${esc(stanceLabel)}${esc(cScore)}</span>
            </div>
            <div class="cal-card-cov ${covFull ? "full" : "part"}" title="当日共 ${catTotal} 篇，已处理 ${procCount} 篇；机构：${esc(instTip || "未知")}">
              <span>共${catTotal}篇 · 已处理${procCount}/${catTotal}</span>
              <span>${instCount}家机构</span>
            </div>
            <div class="cal-card-author" title="${esc(authors.join(" · "))}">${esc(authorLine)}</div>
            <div class="cal-card-headline" title="${esc(b.headline || preview)}">${esc(preview)}</div>
            <div class="cal-card-foot">
              <span>驱动 多${q.bull_drivers ?? 0}/空${q.bear_drivers ?? 0}</span>
              <span>结论${q.n_conclusions ?? 0} · 共${b.counts.total}条</span>
            </div>
          </button>
        `);
      }

      const monthDays = Array.from(dayMap.values());
      const monthCat = monthDays.reduce((acc, b) => acc + ((b.coverage && b.coverage.catalog_total) ?? (b.reports || []).length), 0);
      const monthProc = monthDays.reduce((acc, b) => acc + ((b.coverage && b.coverage.processed_count) ?? (b.reports || []).length), 0);
      const monthInsts = new Set();
      for (const b of monthDays) {
        for (const inst of (b.coverage && b.coverage.institutions) || b.publishers || []) monthInsts.add(inst);
      }
      const prodMeta = products.find((p) => p.product === state.calendarProduct);
      const prodCov = prodMeta && prodMeta.coverage ? prodMeta.coverage : null;
      const prodCovTag = prodCov
        ? `<span class="tag ${prodCov.processed_count >= prodCov.catalog_total ? "cov-done" : "cov-part"}">${esc(state.calendarProduct)}全库：共 ${prodCov.catalog_total} 篇 · 已处理 ${prodCov.processed_count}/${prodCov.catalog_total} 篇 · ${prodCov.institution_count} 家机构</span>`
        : "";

      return `
        <div class="cal-month">
          <div class="cal-month-head">
            <h3>${esc(state.calendarProduct)} · ${yStr} 年 ${Number(mStr)} 月观点日历</h3>
            <div class="cal-month-badges">
              ${prodCovTag}
              <span class="tag">本月：共 ${monthCat} 篇 · 已处理 ${monthProc}/${monthCat} 篇 · ${monthInsts.size} 家机构 · ${dayMap.size} 天</span>
            </div>
          </div>
          <div class="cal-weekdays">
            <div>周一</div><div>周二</div><div>周三</div><div>周四</div><div>周五</div><div>周六</div><div>周日</div>
          </div>
          <div class="cal-grid">${cells.join("")}</div>
        </div>
      `;
    })
    .join("");

  calEl.querySelectorAll("[data-cal-date]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.calendarDate = btn.dataset.calDate;
      renderCalendarMode(data);
      document.getElementById("cal-day-detail").scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  });

  const activeBucket = prodBuckets.find((b) => b.report_date === state.calendarDate);
  if (activeBucket) {
    if (Array.isArray(activeBucket.items)) {
      detailEl.hidden = false;
      detailEl.innerHTML = renderBucketCard(activeBucket, true);
      wireMatrixCardActions(detailEl);
    } else {
      ensureProductBucketItems(state.calendarProduct, state.calendarDate, detailEl);
    }
  } else {
    detailEl.hidden = true;
  }
}

/* ==========================================================================
   ANALYST FACTOR VIEW — INTERACTIVE KNOWLEDGE GRAPH & LINEAGE STUDIO
   ========================================================================== */
function renderFactorSvgChart(series, selectedDate) {
  if (!series || !series.length) return '<div class="empty-hero">暂无时序数据</div>';
  const W = 1040, H = 205, padL = 42, padR = 18, padT = 16, padB = 30;
  const cw = W - padL - padR;
  const ch = H - padT - padB;
  const n = series.length;
  const yScale = (val) => padT + ((2.0 - Math.max(-2.0, Math.min(2.0, val))) / 4.0) * ch;
  const xStep = cw / Math.max(1, n);
  const barW = Math.max(10, Math.min(26, xStep * 0.52));
  const y0 = yScale(0);

  const gridLines = [-2, -1, 0, 1, 2]
    .map((v) => {
      const y = yScale(v);
      return `<line x1="${padL}" y1="${y.toFixed(1)}" x2="${W - padR}" y2="${y.toFixed(1)}" stroke="${v === 0 ? "#9ca3af" : "#e5e7eb"}" stroke-width="${v === 0 ? 1.2 : 1}" stroke-dasharray="${v === 0 ? "" : "3,3"}"/>
              <text x="${padL - 8}" y="${(y + 3.5).toFixed(1)}" text-anchor="end" font-size="10" font-family="monospace" fill="#6b7280">${v > 0 ? `+${v}` : v}</text>`;
    })
    .join("");

  const cols = [];
  const ema20Pts = [];
  const ema20Dots = [];

  series.forEach((pt, idx) => {
    const cx = padL + idx * xStep + xStep / 2;
    const isSel = pt.report_date === selectedDate;
    const rm = pt.rating_mean_effective !== undefined ? pt.rating_mean_effective : pt.rating_mean;
    let barSvg = "";
    if (rm !== null && rm !== undefined) {
      const yv = yScale(rm);
      const top = Math.min(y0, yv);
      const h = Math.max(3, Math.abs(yv - y0));
      const fill = rm > 0.05 ? "#15803d" : rm < -0.05 ? "#b91c1c" : "#a16207";
      barSvg = `<rect x="${(cx - barW / 2).toFixed(1)}" y="${top.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="1.5" fill="${fill}" opacity="${isSel ? "0.92" : "0.68"}"/>`;
    }
    const selBand = isSel
      ? `<rect x="${(cx - xStep * 0.46).toFixed(1)}" y="${padT - 4}" width="${(xStep * 0.92).toFixed(1)}" height="${ch + 8}" rx="2" fill="#eff6ff" stroke="#93c5fd" stroke-width="1"/>`
      : "";
    const showLbl = n <= 16 || idx % 2 === 0 || idx === n - 1 || isSel;
    const lblSvg = showLbl
      ? `<text x="${cx.toFixed(1)}" y="${H - 8}" text-anchor="middle" font-size="10" font-family="monospace" font-weight="${isSel ? "700" : "500"}" fill="${isSel ? "#1d4ed8" : "#6b7280"}">${pt.report_date.slice(5)}</text>`
      : "";

    cols.push(`
      <g class="av-svg-col" data-av-date="${esc(pt.report_date)}">
        <rect class="av-svg-hit" x="${(cx - xStep / 2).toFixed(1)}" y="${padT - 4}" width="${xStep.toFixed(1)}" height="${ch + 28}" fill="transparent"/>
        ${selBand}
        ${barSvg}
        ${lblSvg}
        <title>发布日 ${pt.report_date} (生效: 当晚夜盘/次日) | 一致预期 ${fmtScore(rm)} | EMA20 ${fmtScore(pt.rating_ewm_20)} | ${pt.n_reports_with_conclusion}/${pt.n_reports_total}篇投票 · ${pt.institution_count}家机构</title>
      </g>
    `);

    if (pt.rating_ewm_20 !== null && pt.rating_ewm_20 !== undefined) {
      const ey = yScale(pt.rating_ewm_20);
      ema20Pts.push(`${cx.toFixed(1)},${ey.toFixed(1)}`);
      ema20Dots.push(
        `<circle cx="${cx.toFixed(1)}" cy="${ey.toFixed(1)}" r="${isSel ? 4.2 : 2.6}" fill="${isSel ? "#1d4ed8" : "#ffffff"}" stroke="#1d4ed8" stroke-width="1.6" style="pointer-events:none;"/>`
      );
    }
  });

  const line20 = ema20Pts.length >= 2
    ? `<polyline fill="none" stroke="#1d4ed8" stroke-width="2" points="${ema20Pts.join(" ")}" style="pointer-events:none;"/>`
    : "";

  return `
    <div class="av-chart-wrap">
      <div class="av-chart-legend">
        <div class="av-chart-legend-items">
          <span><i style="background:#15803d;"></i>日度一致预期 (偏多)</span>
          <span><i style="background:#b91c1c;"></i>日度一致预期 (偏空)</span>
          <span><i style="background:#a16207;"></i>中性/震荡</span>
          <span><i style="background:#1d4ed8;height:2px;"></i>EMA20 时序平滑 (min_periods=3)</span>
        </div>
        <span style="font-size:11px;color:var(--text-faint);">点击任意日期柱切换下方因子构造图谱</span>
      </div>
      <svg viewBox="0 0 ${W} ${H}" class="av-svg" preserveAspectRatio="xMidYMid meet">
        ${gridLines}
        ${cols.join("")}
        ${line20}
        ${ema20Dots.join("")}
      </svg>
    </div>
  `;
}

function buildKnowledgeGraphEdges(repEvents, dayPt) {
  const edges = [];
  const hasDriversNode = repEvents.some((ev) => ev.conclusion_score === null && ev.conclusion_score_incl_pending === null) ||
    repEvents.some((ev) => (ev.driver_count || 0) > 0);

  repEvents.forEach((ev, idx) => {
    const nodeId = `rep-${idx}`;
    const effScore = ev.conclusion_score !== null && ev.conclusion_score !== undefined
      ? ev.conclusion_score
      : ev.conclusion_score_incl_pending;
    if (effScore !== null && effScore !== undefined) {
      const pol = polarityKind(effScore);
      const lbl = ev.dedup_dropped > 0 ? `${fmtScore(effScore)} (${ev.raw_conclusion_count}→1)` : `${fmtScore(effScore)}`;
      edges.push({
        from: nodeId,
        to: "consensus",
        fromPort: "out",
        toPort: "in",
        color: polarityColor(pol),
        dashed: false,
        width: 2.1,
        label: lbl,
      });
    } else if (hasDriversNode) {
      edges.push({
        from: nodeId,
        to: "drivers",
        fromPort: "out",
        toPort: "in",
        color: "#64748b",
        dashed: true,
        width: 1.5,
        label: "仅驱动·不入票",
      });
    }
  });

  if (dayPt) {
    const a20 = dayPt.alpha_20 ?? 0.0952;
    const oneMinus = dayPt.one_minus_alpha_20 ?? 0.9048;
    const hasMean = (dayPt.rating_mean_effective !== null && dayPt.rating_mean_effective !== undefined) ||
      (dayPt.rating_mean !== null && dayPt.rating_mean !== undefined);
    edges.push({
      from: "consensus",
      to: "ema20",
      fromPort: "out",
      toPort: "in",
      color: hasMean ? "#1d4ed8" : "#6b7280",
      dashed: !hasMean,
      width: 1.8,
      label: hasMean ? `× ${a20.toFixed(4)}` : "当日无票·沿用前值",
    });
    edges.push({
      from: "ema_prev",
      to: "ema20",
      fromPort: "bottom",
      toPort: "top",
      color: "#1d4ed8",
      dashed: true,
      width: 1.5,
      label: dayPt.ema20_prev !== null && dayPt.ema20_prev !== undefined ? `× ${oneMinus.toFixed(4)}` : "首日初始化",
    });
    const gateColor = dayPt.norm_signal === null || dayPt.norm_signal === undefined
      ? "#6b7280"
      : polarityColor(polarityKind(dayPt.norm_signal));
    edges.push({
      from: "ema20",
      to: "gate",
      fromPort: "out",
      toPort: "in",
      color: gateColor,
      dashed: dayPt.rating_ewm_20 === null || dayPt.rating_ewm_20 === undefined,
      width: 1.9,
      label: dayPt.norm_signal !== null && dayPt.norm_signal !== undefined
        ? `a_s = ${fmtScore(dayPt.norm_signal)}`
        : `预热 ${dayPt.valid_obs ?? 0}/3`,
    });
  }
  return edges;
}

function drawKnowledgeGraphEdges(stageEl, edges) {
  const svg = stageEl.querySelector(".kg-edges-svg");
  if (!svg) return;
  const sRect = stageEl.getBoundingClientRect();
  if (!sRect.width || !sRect.height) return;
  svg.setAttribute("viewBox", `0 0 ${sRect.width} ${sRect.height}`);

  const getPortXY = (nodeId, portType) => {
    const node = stageEl.querySelector(`[data-kg-node="${CSS.escape(nodeId)}"]`);
    if (!node) return null;
    const port = node.querySelector(`[data-port="${portType}"]`) || node;
    const r = port.getBoundingClientRect();
    return {
      x: r.left - sRect.left + r.width / 2,
      y: r.top - sRect.top + r.height / 2,
    };
  };

  const parts = [];
  edges.forEach((e, idx) => {
    const p1 = getPortXY(e.from, e.fromPort);
    const p2 = getPortXY(e.to, e.toPort);
    if (!p1 || !p2) return;

    let d = "";
    let lx = (p1.x + p2.x) / 2;
    let ly = (p1.y + p2.y) / 2;

    if (e.fromPort === "bottom" && e.toPort === "top") {
      const dy = Math.max(18, Math.abs(p2.y - p1.y) * 0.55);
      d = `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${p1.x.toFixed(1)} ${(p1.y + dy).toFixed(1)}, ${p2.x.toFixed(1)} ${(p2.y - dy).toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
      lx = p1.x + 42;
      ly = (p1.y + p2.y) / 2;
    } else {
      const dx = Math.max(36, Math.abs(p2.x - p1.x) * 0.48);
      d = `M ${p1.x.toFixed(1)} ${p1.y.toFixed(1)} C ${(p1.x + dx).toFixed(1)} ${p1.y.toFixed(1)}, ${(p2.x - dx).toFixed(1)} ${p2.y.toFixed(1)}, ${p2.x.toFixed(1)} ${p2.y.toFixed(1)}`;
      // Evaluate cubic Bezier at t=0.46 so labels don't pile up on the consensus target port
      const t = e.to === "consensus" || e.to === "drivers" ? 0.34 : 0.5;
      const mt = 1 - t;
      const cx1 = p1.x + dx, cy1 = p1.y, cx2 = p2.x - dx, cy2 = p2.y;
      lx = mt ** 3 * p1.x + 3 * mt ** 2 * t * cx1 + 3 * mt * t ** 2 * cx2 + t ** 3 * p2.x;
      ly = mt ** 3 * p1.y + 3 * mt ** 2 * t * cy1 + 3 * mt * t ** 2 * cy2 + t ** 3 * p2.y;
    }

    const dash = e.dashed ? 'stroke-dasharray="5,4"' : "";
    const txtLen = e.label ? Math.max(36, e.label.length * 6.8 + 14) : 0;
    const lblSvg = e.label
      ? `<rect class="kg-edge-label-bg" x="${(lx - txtLen / 2).toFixed(1)}" y="${(ly - 9).toFixed(1)}" width="${txtLen.toFixed(1)}" height="18" stroke="${e.color}" stroke-opacity="0.45"/>
         <text class="kg-edge-label-txt" x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" fill="${e.color}">${esc(e.label)}</text>`
      : "";

    parts.push(`
      <g class="kg-edge-group" data-edge-from="${esc(e.from)}" data-edge-to="${esc(e.to)}" data-edge-idx="${idx}">
        <path class="kg-edge-path" d="${d}" stroke="${e.color}" stroke-width="${e.width}" stroke-opacity="${e.dashed ? "0.6" : "0.78"}" ${dash}/>
        <circle cx="${p2.x.toFixed(1)}" cy="${p2.y.toFixed(1)}" r="3.2" fill="${e.color}"/>
        ${lblSvg}
      </g>
    `);
  });

  svg.innerHTML = parts.join("");
}

function getLineageSet(nodeId, edges) {
  const nodes = new Set([nodeId]);
  const edgeIdxs = new Set();
  // BFS downstream
  let frontier = [nodeId];
  while (frontier.length) {
    const next = [];
    edges.forEach((e, idx) => {
      if (frontier.includes(e.from)) {
        edgeIdxs.add(idx);
        if (!nodes.has(e.to)) {
          nodes.add(e.to);
          next.push(e.to);
        }
      }
    });
    frontier = next;
  }
  // BFS upstream
  frontier = [nodeId];
  while (frontier.length) {
    const next = [];
    edges.forEach((e, idx) => {
      if (frontier.includes(e.to)) {
        edgeIdxs.add(idx);
        if (!nodes.has(e.from)) {
          nodes.add(e.from);
          next.push(e.from);
        }
      }
    });
    frontier = next;
  }
  return { nodes, edgeIdxs };
}

function renderKgInspector(nodeId, repEvents, dayPt, activeBucket, prod, dstr) {
  if (!dayPt && !activeBucket) {
    return '<div class="empty-hero" style="min-height:60px;">选择任意图谱节点查看代码计算明细与原页证据</div>';
  }

  if (nodeId && nodeId.startsWith("rep-")) {
    const idx = Number(nodeId.slice(4));
    const ev = repEvents[idx];
    if (ev) {
      const effScore = ev.conclusion_score !== null && ev.conclusion_score !== undefined
        ? ev.conclusion_score
        : ev.conclusion_score_incl_pending;
      const isVoting = effScore !== null && effScore !== undefined;
      const pol = polarityKind(effScore);
      const pdfTime = ev.pdf_created_at ? String(ev.pdf_created_at).slice(0, 16).replace("T", " ") : "—";
      const docDt = ev.doc_report_date || (ev.pdf_created_at ? String(ev.pdf_created_at).slice(0, 10) : ev.filename_date) || dstr;
      const primaryPage = ev.headline_page || 1;
      const primaryBboxes = ev.primary_bboxes || [];
      const firstDriver = (ev.driver_highlights || [])[0];
      const previewPage = isVoting ? primaryPage : (firstDriver ? firstDriver.page_number : 1);
      const previewBboxes = isVoting ? primaryBboxes : (firstDriver ? firstDriver.bboxes : []);
      const shot = shotInfo(ev.pdf_sha256, previewPage, previewBboxes);
      const hl = shot.relBox
        ? `<div class="ucard-crop-highlight" style="left:${shot.relBox[0]}%;top:${shot.relBox[1]}%;width:${shot.relBox[2]}%;height:${shot.relBox[3]}%;"></div>`
        : "";

      const concHtml = (ev.canonical_conclusions || []).map((c) => {
        const mergeStr = c.merged_count > 1 ? ` · 折叠 ${c.merged_count} 处复述 (P${(c.merged_pages || []).join(",P")})` : "";
        return `
          <div class="kg-insp-item">
            <div class="label-row">
              <span class="tag kind-view">${esc(HORIZON_LABELS[c.horizon_bucket] || c.horizon_bucket || "主结论")}</span>
              <span class="tag ${impClass(c.implication)}">${esc(IMP_LABELS[c.implication] || c.implication)}</span>
              <span class="tag ${polarityKind(c.view_score) === "pos" ? "dir-up" : polarityKind(c.view_score) === "neg" ? "dir-down" : "dir-range"}">得分 ${esc(fmtScore(c.view_score))}</span>
              <span class="tag">P${c.page_number}${esc(mergeStr)}</span>
              <button class="btn-secondary btn-sm" style="margin-left:auto;height:24px;font-size:11px;" data-zoom-page="${c.page_number}" data-zoom-sha="${esc(ev.pdf_sha256)}" data-zoom-bbox="${esc(JSON.stringify(c.bboxes || []))}">定位原页 ⤢</button>
            </div>
            <div style="font-size:13px;font-weight:600;color:var(--text);">${esc(c.statement)}</div>
            ${c.quote ? `<div class="ucard-quote" style="margin-top:2px;"><strong>原文：</strong>${esc(c.quote)}</div>` : ""}
          </div>
        `;
      }).join("");

      const drvHtml = (ev.driver_highlights || []).map((d) => `
        <div class="kg-insp-item" style="border-style:dashed;">
          <div class="label-row">
            <span class="tag">基本面 · ${esc(TOPIC_LABELS[d.topic_slot] || d.topic_slot || "驱动")}</span>
            <span class="tag ${impClass(d.implication)}">${esc(IMP_LABELS[d.implication] || d.implication)}</span>
            <span class="tag">P${d.page_number}</span>
            <button class="btn-secondary btn-sm" style="margin-left:auto;height:24px;font-size:11px;" data-zoom-page="${d.page_number}" data-zoom-sha="${esc(ev.pdf_sha256)}" data-zoom-bbox="${esc(JSON.stringify(d.bboxes || []))}">原页 ⤢</button>
          </div>
          <div style="font-size:12.5px;color:var(--text-muted);">${esc(d.statement)}</div>
        </div>
      `).join("");

      return `
        <div class="kg-insp-head">
          <h4>
            <span class="tag kind-view">节点 01 · 单篇研报证据</span>
            <span>${esc(ev.author_display)}</span>
            <span class="kg-score-pill ${pol}">${isVoting ? `1 篇 = 1 票 · ${fmtScore(effScore)}` : "仅基本面描述 · 不入票"}</span>
          </h4>
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <span class="tag">正文日 ${esc(docDt)}</span>
            <span class="tag">PDF 生成 ${esc(pdfTime)}</span>
            <button class="btn-primary btn-sm" data-open-report="${esc(ev.pdf_sha256)}">打开完整研报精读 ↗</button>
          </div>
        </div>
        <div class="kg-insp-grid">
          <div class="ucard-media" style="border:1px solid var(--border);border-radius:12px;padding:10px;" data-zoom-page="${previewPage}" data-zoom-sha="${esc(ev.pdf_sha256)}" data-zoom-bbox="${esc(JSON.stringify(previewBboxes))}">
            <div class="ucard-shot-frame loading">
              <img src="${shot.url}" loading="lazy" alt="研报证据截图" onload="this.parentElement.classList.remove('loading')">
              ${hl}
              <span class="ucard-page-tag">第 ${previewPage} 页</span>
              <span class="ucard-zoom-pill">放大整页 ⤢</span>
            </div>
          </div>
          <div class="kg-insp-list">
            <div class="kg-formula" style="font-size:11.5px;">
              <strong>代码去重与打分逻辑：</strong>
              ${isVoting
                ? `原始抽取 ${ev.raw_conclusion_count} 条结论 → dedup_report_horizon_views() 折叠为 ${ev.dedup_conclusion_count} 条主周期结论（主周期 ${HORIZON_LABELS[ev.primary_horizon] || ev.primary_horizon || "默认"}，语气 ${CONVICTION_LABELS[ev.primary_conviction] || ev.primary_conviction || "常规"}）→ 单篇等权 1 票 = ${fmtScore(effScore)}`
                : `本篇共提取 ${ev.driver_count || 0} 条基本面驱动（多 ${ev.driver_bull_count || 0} / 空 ${ev.driver_bear_count || 0}），无明确价格结论或操作策略 → 严格隔离于日度一致预期投票`
              }
            </div>
            ${concHtml || ""}
            ${drvHtml ? `<div style="font-size:11.5px;font-weight:700;color:var(--text-muted);margin-top:4px;">同篇基本面驱动参考（不参与结论均分）</div>${drvHtml}` : ""}
          </div>
        </div>
      `;
    }
  }

  if (nodeId === "consensus") {
    const scores = (dayPt && dayPt.voting_scores) || [];
    const sumExpr = scores.length ? `(${scores.map((s) => fmtScore(s)).join(" + ")}) / ${scores.length}` : "无有效投票";
    const rm = dayPt ? (dayPt.rating_mean_effective ?? dayPt.rating_mean) : null;
    return `
      <div class="kg-insp-head">
        <h4><span class="tag kind-view">节点 02 · 日度等权一致预期</span> ${esc(prod)} · ${esc(dstr)}</h4>
        <span class="tag">${dayPt?.n_reports_with_conclusion ?? 0} 篇投票 / 共 ${dayPt?.n_reports_total ?? 0} 篇 · ${dayPt?.institution_count ?? 0} 家机构</span>
      </div>
      <div class="kg-insp-grid single">
        <div class="kg-insp-code"># agent/luna_digest_v2_labels.py :: aggregate_bucket_quant_metrics()
# 1) 单篇单周期去重（同篇跨页复述折叠），确保 1 篇研报严格只占 1 票
voting_scores = [${scores.map((s) => Number(s).toFixed(2)).join(", ")}]
rating_mean(${dstr}) = ${sumExpr} = ${fmtScore(rm)}
rating_std          = ${dayPt?.rating_std !== null && dayPt?.rating_std !== undefined ? dayPt.rating_std.toFixed(4) : "None"}   # 机构间分歧度
breadth             = ${fmtScore(dayPt?.breadth)}       # (偏多篇数 - 偏空篇数) / 有效投票篇数
agreement           = ${dayPt?.agreement !== null && dayPt?.agreement !== undefined ? (dayPt.agreement * 100).toFixed(1) + "%" : "—"}     # |偏多篇数 - 偏空篇数| / 有效投票篇数</div>
      </div>
    `;
  }

  if (nodeId === "drivers") {
    const q = (activeBucket && activeBucket.quant) || {};
    return `
      <div class="kg-insp-head">
        <h4><span class="tag">独立节点 · 基本面多空驱动池</span> ${esc(prod)} · ${esc(dstr)}</h4>
        <span class="tag">多 ${q.bull_drivers ?? 0} · 空 ${q.bear_drivers ?? 0} · 中性 ${q.neutral_drivers ?? 0}</span>
      </div>
      <div class="kg-insp-grid single">
        <div class="kg-insp-code"># 严格隔离原则：仅作基本面客观描述（库存去化、产量回落、需求偏弱等）的条目
# 归入 view_role == "fundamental_driver"，绝不替代分析师最终价格结论，也不污染 rating_mean。
driver_balance_score(${dstr}) = ${fmtScore(q.driver_balance_score)}
context_only_reports = ${dayPt?.n_reports_context_only ?? 0} 篇（虚线接入此参考池）</div>
      </div>
    `;
  }

  if (nodeId === "ema20" || nodeId === "ema_prev") {
    const rm = dayPt ? (dayPt.rating_mean_effective ?? dayPt.rating_mean) : null;
    const prev = dayPt ? dayPt.ema20_prev : null;
    const raw = dayPt ? dayPt.ema20_raw : null;
    const ready = dayPt ? dayPt.rating_ewm_20 : null;
    const a20 = dayPt?.alpha_20 ?? 0.0952;
    const oneM = dayPt?.one_minus_alpha_20 ?? 0.9048;
    const formulaLine = rm === null
      ? `当日无有效投票，EMA20(${dstr}) 保持前值 ${fmtScore(prev)}`
      : prev === null
        ? `首日初始化：EMA20(${dstr}) = rating_mean(${dstr}) = ${fmtScore(rm)}`
        : `EMA20(${dstr}) = ${a20.toFixed(4)} × (${fmtScore(rm)}) + ${oneM.toFixed(4)} × (${fmtScore(prev)}) = ${fmtScore(raw)}`;
    return `
      <div class="kg-insp-head">
        <h4><span class="tag kind-fact">节点 03 · EMA20 时序平滑状态机</span> ${esc(prod)} · ${esc(dstr)}</h4>
        <span class="tag">span = 20 · min_periods = 3 · 已累计有效观测 ${dayPt?.valid_obs ?? 0} 天</span>
      </div>
      <div class="kg-insp-grid single">
        <div class="kg-insp-code"># agent/luna_digest_v2_labels.py :: compute_product_factor_series()
alpha = 2 / (20 + 1) = ${a20.toFixed(4)},   1 - alpha = ${oneM.toFixed(4)}
${formulaLine}
生效输出 rating_ewm_20 = ${ready !== null ? fmtScore(ready) : `None (预热期 ${dayPt?.valid_obs ?? 0}/3，达 3 天后正式生效)`}</div>
      </div>
    `;
  }

  // Gate node inspector
  const sig = dayPt ? dayPt.norm_signal : null;
  return `
    <div class="kg-insp-head">
      <h4><span class="tag dir-up">节点 04 · T 日当晚夜盘 / 次日日盘决策输出</span> ${esc(prod)} · ${esc(dstr)}</h4>
      <span class="tag">多头 ×${(dayPt?.gate_long ?? 1).toFixed(2)} ｜ 空头 ×${(dayPt?.gate_short ?? 1).toFixed(2)}</span>
    </div>
    <div class="kg-insp-grid single">
      <div class="kg-insp-code"># 所有正文发布日为 ${dstr} 的研报汇总后，统一作用于【${dstr} 当晚夜盘 / 次日日盘】
a_s = clip(EMA20(${dstr}) / 2.0, -1.0, +1.0) = ${fmtScore(sig)}
# 同向顺势最多放大至 1.50×，反向冲突最多衰减至 0.30×：
${sig === null || Math.abs(sig) < 1e-6
  ? "当前处于冷启动/中性区间 → 多头 ×1.00，空头 ×1.00"
  : sig > 0
    ? `a_s > 0 (共识偏多)：多头乘数 = 1 + 0.5 × |${sig.toFixed(4)}| = ${(dayPt.gate_long).toFixed(3)}×；空头乘数 = 1 - 0.7 × |${sig.toFixed(4)}| = ${(dayPt.gate_short).toFixed(3)}×`
    : `a_s < 0 (共识偏空)：多头乘数 = 1 - 0.7 × |${sig.toFixed(4)}| = ${(dayPt.gate_long).toFixed(3)}×；空头乘数 = 1 + 0.5 × |${sig.toFixed(4)}| = ${(dayPt.gate_short).toFixed(3)}×`
}</div>
    </div>
  `;
}

function renderAnalystFactorView(data) {
  const el = document.getElementById("pd-analyst-view");
  const products = data.products || [];
  const buckets = data.buckets || [];
  const factorMap = data.factor_series || {};

  if (!products.length) {
    el.innerHTML = '<div class="empty-hero">暂无符合条件的观点数据。</div>';
    return;
  }

  state.calendarProduct = chooseDefaultProduct(products);
  const prod = state.calendarProduct;
  const prodBuckets = buckets.filter((b) => b.product === prod);
  const series = factorMap[prod] || [];
  if (!state.calendarDate || !prodBuckets.some((b) => b.report_date === state.calendarDate)) {
    state.calendarDate = series.length ? series[series.length - 1].report_date : (prodBuckets.length ? prodBuckets[0].report_date : null);
  }

  const dstr = state.calendarDate;
  const prodMeta = products.find((p) => p.product === prod) || {};
  const prodCov = prodMeta.coverage || {};
  const activeBucket = prodBuckets.find((b) => b.report_date === dstr) || null;
  const dayPt = series.find((x) => x.report_date === dstr) || (series.length ? series[series.length - 1] : null);
  const repEvents = (activeBucket && activeBucket.quant && activeBucket.quant.report_events) || [];
  const q = (activeBucket && activeBucket.quant) || {};

  // Keep selected node valid for the current date
  const validNodeIds = new Set(["consensus", "drivers", "ema_prev", "ema20", "gate"]);
  repEvents.forEach((_, idx) => validNodeIds.add(`rep-${idx}`));
  if (!state.kgSelectedNode || !validNodeIds.has(state.kgSelectedNode)) {
    state.kgSelectedNode = repEvents.length ? "rep-0" : "consensus";
  }

  // Date scrubber pills (newest first)
  const seriesDesc = [...series].reverse();
  const scrubberHtml = seriesDesc
    .map((pt) => {
      const rm = pt.rating_mean_effective ?? pt.rating_mean;
      const dotCls = rm === null || rm === undefined ? "none" : polarityKind(rm);
      const isSel = pt.report_date === dstr;
      return `
        <button class="av-date-pill ${isSel ? "active" : ""}" data-av-date="${esc(pt.report_date)}">
          <span class="av-dot ${dotCls}"></span>
          <span>${esc(pt.report_date.slice(5))}</span>
          <span style="opacity:0.7;">${rm !== null && rm !== undefined ? fmtScore(rm) : "驱动"}</span>
        </button>
      `;
    })
    .join("");

  // Layer 1: Report Nodes
  const compactMode = repEvents.length > 6;
  const reportNodesHtml = repEvents.length
    ? repEvents
        .map((ev, idx) => {
          const effScore = ev.conclusion_score !== null && ev.conclusion_score !== undefined
            ? ev.conclusion_score
            : ev.conclusion_score_incl_pending;
          const isVoting = effScore !== null && effScore !== undefined;
          const pol = isVoting ? polarityKind(effScore) : "ctx";
          const badge = isVoting
            ? (ev.dedup_dropped > 0
                ? `<span class="kg-badge dedup" title="单篇同周期复述折叠">${ev.raw_conclusion_count}处复述→1票</span>`
                : '<span class="kg-badge vote">1篇=1票</span>')
            : '<span class="kg-badge ctx">仅驱动·不入票</span>';
          const hlText = ev.headline
            ? ev.headline.replace(/^【[^】]+】[^：]+：/, "")
            : ((ev.driver_highlights && ev.driver_highlights[0]) ? ev.driver_highlights[0].statement : "仅基本面描述，无明确价格结论");
          const hTag = ev.primary_horizon ? (HORIZON_LABELS[ev.primary_horizon] || ev.primary_horizon) : ((ev.horizons || []).map((h) => HORIZON_LABELS[h] || h)[0] || "基本面");
          const drvMeta = (ev.driver_count || 0) > 0 ? `驱动 多${ev.driver_bull_count || 0}/空${ev.driver_bear_count || 0}` : `共 ${ev.raw_view_count || 0} 条`;
          const nodeId = `rep-${idx}`;
          const sel = state.kgSelectedNode === nodeId ? "selected" : "";

          return `
            <div class="kg-node kg-report pol-${pol} ${compactMode ? "compact" : ""} ${sel}" data-kg-node="${nodeId}">
              <div class="kg-node-top">
                <span class="kg-node-auth" title="${esc(ev.author_display)} · ${esc(ev.title)}">${esc(ev.author_display)}</span>
                ${badge}
              </div>
              <div class="kg-node-hl" title="${esc(hlText)}">${esc(hlText)}</div>
              <div class="kg-node-foot">
                <span>${esc(hTag)} · ${esc(drvMeta)}</span>
                <span class="kg-score-pill ${pol}">${isVoting ? fmtScore(effScore) : "不入票"}</span>
              </div>
              <span class="kg-port port-out ${pol}" data-port="out"></span>
            </div>
          `;
        })
        .join("")
    : '<div class="kg-node" style="text-align:center;color:var(--text-muted);">当日暂无研报节点</div>';

  // Layer 2: Consensus Hub + Separated Drivers Context Pool
  const rmVal = dayPt ? (dayPt.rating_mean_effective ?? dayPt.rating_mean) : null;
  const rmPol = polarityKind(rmVal);
  const vScores = (dayPt && dayPt.voting_scores) || [];
  let consensusFormula = "当日无有效结论投票";
  if (vScores.length > 0 && vScores.length <= 5) {
    consensusFormula = `(${vScores.map((s) => fmtScore(s)).join(" + ")}) / ${vScores.length} = ${fmtScore(rmVal)}`;
  } else if (vScores.length > 5) {
    const sumV = vScores.reduce((a, b) => a + Number(b), 0);
    consensusFormula = `∑(${vScores.length} 篇投票 = ${fmtScore(sumV)}) / ${vScores.length} = ${fmtScore(rmVal)}`;
  }
  const hasDriversNode = repEvents.some((ev) => ev.conclusion_score === null && ev.conclusion_score_incl_pending === null) ||
    repEvents.some((ev) => (ev.driver_count || 0) > 0);
  const driversNodeHtml = hasDriversNode
    ? `
      <div class="kg-node kg-drivers-node ${state.kgSelectedNode === "drivers" ? "selected" : ""}" data-kg-node="drivers">
        <span class="kg-port port-in ctx" data-port="in"></span>
        <div class="kg-hub-label" style="color:var(--text-muted);">
          <span>基本面驱动参考池</span>
          <span class="kg-badge ctx">严格隔离·不入票</span>
        </div>
        <div class="kg-mini-grid">
          <div class="kg-mini-stat"><span>基本面净分</span><strong>${fmtScore(q.driver_balance_score)}</strong></div>
          <div class="kg-mini-stat"><span>正反驱动</span><strong>多${q.bull_drivers ?? 0} / 空${q.bear_drivers ?? 0}</strong></div>
        </div>
      </div>
    `
    : "";

  // Layer 3: EMA20 Prior + Current State
  const prevEma = dayPt ? dayPt.ema20_prev : null;
  const curEma = dayPt ? dayPt.rating_ewm_20 : null;
  const rawEma = dayPt ? dayPt.ema20_raw : null;
  const emaPol = curEma !== null && curEma !== undefined ? polarityKind(curEma) : "ctx";
  const a20 = dayPt?.alpha_20 ?? 0.0952;
  const oneM = dayPt?.one_minus_alpha_20 ?? 0.9048;
  const emaFormula = rmVal === null
    ? `无新票 → 延续 ${fmtScore(prevEma)}`
    : prevEma === null
      ? `首日初始值 = ${fmtScore(rmVal)}`
      : `${a20.toFixed(4)}×(${fmtScore(rmVal)}) + ${oneM.toFixed(4)}×(${fmtScore(prevEma)}) = ${fmtScore(rawEma)}`;

  // Layer 4: Gate Output (T Night / T+1 Day)
  const sig = dayPt ? dayPt.norm_signal : null;
  const gLong = dayPt ? dayPt.gate_long : 1.0;
  const gShort = dayPt ? dayPt.gate_short : 1.0;
  const sigPct = sig !== null && sig !== undefined ? Math.min(50, Math.abs(sig) * 50) : 0;
  const sigLeft = sig !== null && sig < 0 ? 50 - sigPct : 50;
  const sigColor = sig === null ? "#64748b" : polarityColor(polarityKind(sig));
  const longW = Math.max(8, Math.min(100, ((gLong - 0.3) / 1.2) * 100));
  const shortW = Math.max(8, Math.min(100, ((gShort - 0.3) / 1.2) * 100));

  // Daily Ledger Rows (NO 6-slot columns!)
  const ledgerRowsHtml = seriesDesc
    .map((pt) => {
      const isSel = pt.report_date === dstr;
      const dupTxt = pt.n_dup_collapsed > 0 ? ` <small class="av-muted">(-${pt.n_dup_collapsed}复述)</small>` : "";
      return `
        <tr class="av-day-row ${isSel ? "active" : ""}" data-av-date="${esc(pt.report_date)}">
          <td><strong style="font-family:var(--mono);">${esc(pt.report_date)}</strong></td>
          <td class="av-muted">当晚夜盘 / 次日</td>
          <td>${pt.processed_count}/${pt.catalog_total} 篇 · ${pt.institution_count} 家</td>
          <td>${pt.n_reports_with_conclusion} 票${dupTxt}</td>
          <td>${fmtNumCell(pt.rating_mean)}</td>
          <td>${fmtNumCell(pt.driver_balance_score)}</td>
          <td>${fmtNumCell(pt.rating_ewm_20)}</td>
          <td style="font-family:var(--mono);">${pt.rating_std !== null && pt.rating_std !== undefined ? pt.rating_std.toFixed(2) : "—"}</td>
          <td style="font-family:var(--mono);">${pt.breadth !== null && pt.breadth !== undefined ? fmtScore(pt.breadth) : "—"} / ${pt.agreement !== null && pt.agreement !== undefined ? (pt.agreement * 100).toFixed(0) + "%" : "—"}</td>
          <td style="font-family:var(--mono);">多 ×${pt.gate_long.toFixed(2)} ｜ 空 ×${pt.gate_short.toFixed(2)}</td>
        </tr>
      `;
    })
    .join("");

  el.innerHTML = `
    <section class="av-hero-panel">
      <div class="av-hero-top">
        <div class="av-hero-title-group">
          <div class="av-hero-title">
            <h3>${esc(prod)} · 分析师观点因子时序</h3>
            <span class="tag cov-done">全库 ${prodCov.processed_count ?? 0}/${prodCov.catalog_total ?? 0} 篇 · ${prodCov.institution_count ?? 0} 家机构 · ${series.length} 个发布日</span>
          </div>
          <div class="av-rule-line">
            <span>代码构造链路：</span>
            <code>单篇单周期去重 (1篇=1票)</code> →
            <code>正文发布日 T 等权聚合</code> →
            <code>EMA20 (min_periods=3)</code> →
            <code>T 日当晚夜盘 / 次日日盘</code>
          </div>
        </div>
        <div class="av-kpi-strip">
          <div class="av-kpi-box">
            <span>当前选中发布日 (T)</span>
            <strong style="color:var(--text);">${esc(dstr || "—")}</strong>
            <small>${dayPt ? `${dayPt.n_reports_with_conclusion} 票 / ${dayPt.n_reports_total} 篇 · ${dayPt.institution_count} 家机构` : "—"}</small>
          </div>
          <div class="av-kpi-box">
            <span>日度一致预期</span>
            <strong style="color:${polarityColor(rmPol)};">${fmtScore(rmVal)}</strong>
            <small>${esc(NET_STANCE_LABELS[activeBucket?.net_stance] || "—")}</small>
          </div>
          <div class="av-kpi-box">
            <span>EMA20 时序信号</span>
            <strong style="color:${curEma !== null ? "var(--accent)" : "var(--text-faint)"};">${curEma !== null ? fmtScore(curEma) : `预热 ${dayPt?.valid_obs ?? 0}/3`}</strong>
            <small>归一化 a_s = ${fmtScore(sig)}</small>
          </div>
          <div class="av-kpi-box">
            <span>当晚夜盘 / 次日乘数</span>
            <strong style="color:var(--text);">多×${gLong.toFixed(2)} / 空×${gShort.toFixed(2)}</strong>
            <small>顺势≤1.50× · 冲突≥0.30×</small>
          </div>
        </div>
      </div>

      ${renderFactorSvgChart(series, dstr)}
      <div class="av-date-scrubber">${scrubberHtml}</div>
    </section>

    <section class="kg-panel" id="kg-panel">
      <div class="kg-panel-head">
        <h3>
          <span>因子构造知识图谱</span>
          <span class="tag kind-view">${esc(prod)} · ${esc(dstr || "—")}</span>
          <span class="tag">共 ${repEvents.length} 篇发布 · ${dayPt?.n_reports_with_conclusion ?? 0} 篇投票</span>
        </h3>
        <div class="kg-legend">
          <span class="kg-legend-item"><i class="kg-line-sample vote"></i>有效投票 (1篇=1票)</span>
          <span class="kg-legend-item"><i class="kg-line-sample driver"></i>仅基本面驱动 (隔离)</span>
          <span class="kg-legend-item"><i class="kg-line-sample ema"></i>EMA20(T-1) 状态递归</span>
        </div>
      </div>

      <div class="kg-stage-wrap">
        <div class="kg-stage" id="kg-stage">
          <svg class="kg-edges-svg"></svg>

          <div class="kg-col col-reports">
            <div class="kg-col-head"><span>原文研报 & 单周期去重</span><span class="step-tag">LAYER 01</span></div>
            ${reportNodesHtml}
          </div>

          <div class="kg-col center-col col-consensus">
            <div class="kg-col-head"><span>日度等权一致预期</span><span class="step-tag">LAYER 02</span></div>
            <div class="kg-node ${state.kgSelectedNode === "consensus" ? "selected" : ""}" data-kg-node="consensus">
              <span class="kg-port port-in ${rmPol}" data-port="in"></span>
              <span class="kg-port port-out accent" data-port="out"></span>
              <div class="kg-hub-label">
                <span>rating_mean(${esc((dstr || "").slice(5))})</span>
                <span class="tag ${impClass(activeBucket?.net_stance)}" style="font-size:10px;">${esc(NET_STANCE_LABELS[activeBucket?.net_stance] || "—")}</span>
              </div>
              <div class="kg-big-num ${rmPol}">
                ${fmtScore(rmVal)}
                <small style="color:var(--text-muted);">/ [-2, +2]</small>
              </div>
              <div class="kg-formula">${esc(consensusFormula)}</div>
              <div class="kg-mini-grid">
                <div class="kg-mini-stat"><span>有效投票</span><strong>${dayPt?.n_reports_with_conclusion ?? 0} / ${dayPt?.n_reports_total ?? 0} 篇</strong></div>
                <div class="kg-mini-stat"><span>分歧度 std</span><strong>${dayPt?.rating_std !== null && dayPt?.rating_std !== undefined ? dayPt.rating_std.toFixed(2) : "—"}</strong></div>
                <div class="kg-mini-stat"><span>多空广度</span><strong>${fmtScore(dayPt?.breadth)}</strong></div>
                <div class="kg-mini-stat"><span>机构一致性</span><strong>${dayPt?.agreement !== null && dayPt?.agreement !== undefined ? (dayPt.agreement * 100).toFixed(0) + "%" : "—"}</strong></div>
              </div>
            </div>
            ${driversNodeHtml}
          </div>

          <div class="kg-col center-col col-ema">
            <div class="kg-col-head"><span>时序平滑状态机</span><span class="step-tag">LAYER 03</span></div>
            <div class="kg-node kg-prior-node ${state.kgSelectedNode === "ema_prev" ? "selected" : ""}" data-kg-node="ema_prev">
              <div class="kg-hub-label" style="color:var(--accent);">
                <span>EMA20(T-1) 前态记忆</span>
                <span style="font-family:var(--mono);font-size:10px;">权重 ${(oneM * 100).toFixed(1)}%</span>
              </div>
              <div style="display:flex;justify-content:space-between;align-items:baseline;">
                <strong style="font-family:var(--mono);font-size:17px;color:var(--text);">${prevEma !== null && prevEma !== undefined ? fmtScore(prevEma) : "首日初始"}</strong>
                <span style="font-size:10.5px;color:var(--text-faint);">span = 20</span>
              </div>
              <span class="kg-port port-bottom cyan" data-port="bottom"></span>
            </div>

            <div class="kg-node ${state.kgSelectedNode === "ema20" ? "selected" : ""}" data-kg-node="ema20">
              <span class="kg-port port-top cyan" data-port="top"></span>
              <span class="kg-port port-in accent" data-port="in"></span>
              <span class="kg-port port-out cyan" data-port="out"></span>
              <div class="kg-hub-label" style="color:var(--accent);">
                <span>EMA20(${esc((dstr || "").slice(5))})</span>
                <span class="tag" style="font-size:10px;">${curEma !== null ? "已激活" : `预热 ${dayPt?.valid_obs ?? 0}/3`}</span>
              </div>
              <div class="kg-big-num ${curEma !== null ? "cyan" : ""}" style="${curEma === null ? "color:var(--text-faint);font-size:20px;" : ""}">
                ${curEma !== null ? fmtScore(curEma) : `冷启动 (${fmtScore(rawEma)})`}
              </div>
              <div class="kg-formula">${esc(emaFormula)}</div>
              <div class="kg-mini-grid">
                <div class="kg-mini-stat"><span>衰减系数 α</span><strong>${a20.toFixed(4)}</strong></div>
                <div class="kg-mini-stat"><span>有效观测日</span><strong>${dayPt?.valid_obs ?? 0} 天</strong></div>
              </div>
            </div>
          </div>

          <div class="kg-col center-col col-gate">
            <div class="kg-col-head"><span>夜盘 / 次日决策输出</span><span class="step-tag">LAYER 04</span></div>
            <div class="kg-node ${state.kgSelectedNode === "gate" ? "selected" : ""}" data-kg-node="gate">
              <span class="kg-port port-in ${emaPol}" data-port="in"></span>
              <div class="kg-hub-label">
                <span>生效：${esc((dstr || "").slice(5))} 夜盘 / 次日</span>
                <span class="tag kind-view" style="font-size:10px;">a_s = ${fmtScore(sig)}</span>
              </div>
              <div>
                <div style="display:flex;justify-content:space-between;font-size:10px;color:var(--text-faint);font-family:var(--mono);">
                  <span>-1.0 极空</span><span>0 中性</span><span>+1.0 极多</span>
                </div>
                <div class="kg-signal-bar">
                  <div class="kg-signal-mid"></div>
                  <div class="kg-signal-fill" style="left:${sigLeft.toFixed(1)}%;width:${sigPct.toFixed(1)}%;background:${sigColor};"></div>
                </div>
              </div>
              <div class="kg-gate-row">
                <div class="kg-gate-top">
                  <span style="color:var(--emerald);font-weight:700;">多头仓位乘数</span>
                  <strong style="color:${gLong > 1 ? "var(--emerald)" : gLong < 1 ? "var(--rose)" : "var(--text)"};">× ${gLong.toFixed(2)}</strong>
                </div>
                <div class="kg-gate-track"><div class="kg-gate-fill" style="width:${longW.toFixed(1)}%;background:${gLong >= 1 ? "#15803d" : "#b91c1c"};"></div></div>
                <span style="font-size:10px;color:var(--text-faint);font-family:var(--mono);">${sig === null ? "冷启动中性 1.00×" : sig >= 0 ? "同向放大 1 + 0.5|a_s|" : "冲突衰减 1 - 0.7|a_s|"}</span>
              </div>
              <div class="kg-gate-row">
                <div class="kg-gate-top">
                  <span style="color:var(--rose);font-weight:700;">空头仓位乘数</span>
                  <strong style="color:${gShort > 1 ? "var(--emerald)" : gShort < 1 ? "var(--rose)" : "var(--text)"};">× ${gShort.toFixed(2)}</strong>
                </div>
                <div class="kg-gate-track"><div class="kg-gate-fill" style="width:${shortW.toFixed(1)}%;background:${gShort >= 1 ? "#15803d" : "#b91c1c"};"></div></div>
                <span style="font-size:10px;color:var(--text-faint);font-family:var(--mono);">${sig === null ? "冷启动中性 1.00×" : sig <= 0 ? "同向放大 1 + 0.5|a_s|" : "冲突衰减 1 - 0.7|a_s|"}</span>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="kg-inspector" id="kg-inspector">
        ${renderKgInspector(state.kgSelectedNode, repEvents, dayPt, activeBucket, prod, dstr)}
      </div>
    </section>

    <section class="av-card">
      <div class="av-card-head">
        <h3>${esc(prod)} · 历史发布日因子台账（点击任意行切换上方知识图谱）</h3>
        <span class="av-muted">正文发布日 T → 当晚夜盘 / 次日日盘 · 1 篇 = 1 票 · EMA20</span>
      </div>
      <div class="av-tbl-wrap">
        <table class="av-table">
          <thead>
            <tr>
              <th>研报发布日 (T)</th>
              <th>生效时段</th>
              <th>覆盖进度</th>
              <th>有效投票</th>
              <th>日度一致预期</th>
              <th>基本面净分</th>
              <th>EMA20</th>
              <th>分歧度 std</th>
              <th>广度 / 一致性</th>
              <th>夜盘仓位乘数</th>
            </tr>
          </thead>
          <tbody>${ledgerRowsHtml}</tbody>
        </table>
      </div>
    </section>
  `;

  // Wire date switches (chart bars, scrubber pills, ledger rows)
  el.querySelectorAll("[data-av-date]").forEach((node) => {
    node.addEventListener("click", () => {
      state.calendarDate = node.dataset.avDate;
      state.kgSelectedNode = null;
      renderAnalystFactorView(data);
    });
  });

  // Draw SVG Bezier edges & wire interactive hover lineage + click inspection
  const stageEl = document.getElementById("kg-stage");
  const edges = buildKnowledgeGraphEdges(repEvents, dayPt);
  const redraw = () => drawKnowledgeGraphEdges(stageEl, edges);
  requestAnimationFrame(redraw);

  if (kgResizeObserver) kgResizeObserver.disconnect();
  if (typeof ResizeObserver !== "undefined" && stageEl) {
    kgResizeObserver = new ResizeObserver(redraw);
    kgResizeObserver.observe(stageEl);
  }

  const inspEl = document.getElementById("kg-inspector");
  stageEl.querySelectorAll("[data-kg-node]").forEach((nodeEl) => {
    const nid = nodeEl.dataset.kgNode;
    nodeEl.addEventListener("mouseenter", () => {
      const lineage = getLineageSet(nid, edges);
      stageEl.classList.add("kg-hover-active");
      stageEl.querySelectorAll("[data-kg-node]").forEach((n) => {
        n.classList.toggle("lit", lineage.nodes.has(n.dataset.kgNode));
      });
      stageEl.querySelectorAll(".kg-edge-group").forEach((g) => {
        g.classList.toggle("lit", lineage.edgeIdxs.has(Number(g.dataset.edgeIdx)));
      });
    });
    nodeEl.addEventListener("mouseleave", () => {
      stageEl.classList.remove("kg-hover-active");
      stageEl.querySelectorAll(".lit").forEach((x) => x.classList.remove("lit"));
    });
    nodeEl.addEventListener("click", () => {
      state.kgSelectedNode = nid;
      stageEl.querySelectorAll("[data-kg-node]").forEach((n) => {
        n.classList.toggle("selected", n.dataset.kgNode === nid);
      });
      inspEl.innerHTML = renderKgInspector(nid, repEvents, dayPt, activeBucket, prod, dstr);
      wireMatrixCardActions(inspEl);
    });
  });

  wireMatrixCardActions(inspEl);
}

/* ==========================================================================
   PRODUCT/DATE MATRIX CONTROLLER
   ========================================================================== */
function _buildSingleModeRailProducts(products) {
  const q = document.getElementById("filter-q").value.trim();
  const publisher = document.getElementById("filter-publisher").value;
  const filterProd = document.getElementById("filter-product").value;
  if (filterProd || q || publisher) return products;
  if (state.allProductsMeta && state.allProductsMeta.length && !state.matrixOnlyVerified) {
    return state.allProductsMeta;
  }
  const names = state.overviewProducts.length
    ? state.overviewProducts
    : products.map((p) => p.product);
  if (!names.length) return products;

  const knownMeta = new Map();
  for (const p of products) knownMeta.set(p.product, p);
  for (const cached of state.productLiteCache.values()) {
    for (const p of cached.products || []) {
      if (!knownMeta.has(p.product)) knownMeta.set(p.product, p);
    }
  }
  const ordered = [];
  if (names.includes("螺纹钢")) ordered.push("螺纹钢");
  for (const n of names) {
    if (n !== "螺纹钢") ordered.push(n);
  }
  return ordered.map((name) => knownMeta.get(name) || { product: name, dates: 0 });
}

function renderProductDateMatrix() {
  const data = state.matrixData || { buckets: [], products: [], dates: [], summary: {} };
  const buckets = data.buckets || [];
  const products = data.products || [];
  const dates = data.dates || [];
  const summary = data.summary || {};

  const isCal = state.matrixGroupBy === "calendar";
  const isAnalyst = state.matrixGroupBy === "analyst_view";
  const isSingleProdMode = isCal || isAnalyst;

  if (state.matrixLoadedProduct) {
    const totalProdsNote = state.overviewProducts.length ? ` · 全库 ${state.overviewProducts.length} 品种` : "";
    document.getElementById("matrix-count").textContent = `${state.matrixLoadedProduct} · ${
      summary.date_count ?? 0
    } 日 · ${summary.verified_views ?? 0}/${summary.total_views ?? 0} 条${totalProdsNote}`;
  } else {
    document.getElementById("matrix-count").textContent = `${summary.product_count ?? 0} 品种 · ${
      summary.date_count ?? 0
    } 日 · ${summary.verified_views ?? 0}/${summary.total_views ?? 0} 条`;
  }

  document.querySelectorAll("#matrix-group-tabs .seg").forEach((b) => {
    b.classList.toggle("active", b.dataset.mgroup === state.matrixGroupBy);
  });

  const railProducts = isSingleProdMode ? _buildSingleModeRailProducts(products) : products;
  const railEl = document.getElementById("cal-product-rail");
  if (railProducts.length) {
    railEl.hidden = false;
    const activeProd = isSingleProdMode
      ? (state.calendarProduct || chooseDefaultProduct(railProducts))
      : (document.getElementById("filter-product").value || "");
    railEl.innerHTML = `
      ${!isSingleProdMode ? `<button class="cal-prod-pill ${activeProd === "" ? "active" : ""}" data-rail-prod="">全部品种 <span class="cnt">${summary.product_count}</span></button>` : ""}
      ${railProducts
        .map((p) => {
          const cntTag = p.dates ? ` <span class="cnt">${p.dates}天</span>` : "";
          return `<button class="cal-prod-pill ${activeProd === p.product ? "active" : ""}" data-rail-prod="${esc(
            p.product
          )}">${esc(p.product)}${cntTag}</button>`;
        })
        .join("")}
    `;
    railEl.querySelectorAll("[data-rail-prod]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const chosen = btn.dataset.railProd;
        if (isSingleProdMode) {
          state.calendarProduct = chosen;
          state.calendarDate = null;
          state.kgSelectedNode = null;
          loadProductMatrix();
        } else {
          document.getElementById("filter-product").value = chosen;
          loadProductMatrix();
        }
      });
    });
  } else {
    railEl.hidden = true;
  }

  document.getElementById("pd-calendar").hidden = !isCal;
  document.getElementById("cal-day-detail").hidden = !isCal;
  document.getElementById("pd-analyst-view").hidden = !isAnalyst;
  document.getElementById("pd-crosstab").hidden = isSingleProdMode;
  document.getElementById("matrix-grid").hidden = isSingleProdMode;

  if (isAnalyst) {
    document.getElementById("pd-active-filter").hidden = true;
    renderAnalystFactorView(data);
    return;
  }
  if (isCal) {
    document.getElementById("pd-active-filter").hidden = true;
    renderCalendarMode(data);
    return;
  }

  const crosstabEl = document.getElementById("pd-crosstab");
  if (!buckets.length) {
    crosstabEl.innerHTML = '<div class="empty-hero">当前筛选下暂无主观观点记录。</div>';
    document.getElementById("pd-active-filter").hidden = true;
    document.getElementById("matrix-grid").innerHTML = "";
    return;
  }

  const bucketMap = new Map();
  for (const b of buckets) bucketMap.set(`${b.product}::${b.report_date}`, b);

  crosstabEl.innerHTML = `
    <table class="pd-table">
      <thead>
        <tr>
          <th class="pd-sticky">品种 \\ 日期</th>
          ${dates.map((d) => `<th>${esc(d)}</th>`).join("")}
        </tr>
      </thead>
      <tbody>
        ${products
          .map((p) => {
            const cells = dates
              .map((d) => {
                const b = bucketMap.get(`${p.product}::${d}`);
                if (!b) return '<td><span class="pd-empty-cell">—</span></td>';
                const isSel =
                  state.matrixSelectedCell &&
                  state.matrixSelectedCell.product === p.product &&
                  state.matrixSelectedCell.date === d;
                const q = b.quant || {};
                const pubShort = (q.authors && q.authors[0]) || ((b.publishers || [])[0] || "").replace(/期货$/, "");
                const scoreMeta = q.conclusion_score !== null && q.conclusion_score !== undefined ? ` · ${fmtScore(q.conclusion_score)}` : "";
                return `
                  <td>
                    <button class="pd-cell-btn st-${esc(b.net_stance)} ${isSel ? "active" : ""}" data-cell-prod="${esc(
                  p.product
                )}" data-cell-date="${esc(d)}">
                      <span class="pd-cell-stance">${esc(NET_STANCE_LABELS[b.net_stance] || b.net_stance)}${esc(scoreMeta)}</span>
                      <span class="pd-cell-meta">${b.counts.total}条${pubShort ? ` · ${esc(pubShort)}` : ""}</span>
                    </button>
                  </td>
                `;
              })
              .join("");
            return `
              <tr>
                <td class="pd-sticky">
                  <span class="pd-prod-name">${esc(p.product)}</span>
                  <span class="pd-prod-sub">${p.dates}天 · ${p.verified}/${p.total}已核</span>
                </td>
                ${cells}
              </tr>
            `;
          })
          .join("")}
      </tbody>
    </table>
  `;

  const filterBar = document.getElementById("pd-active-filter");
  let displayBuckets = buckets;
  if (state.matrixSelectedCell) {
    filterBar.hidden = false;
    filterBar.innerHTML = `
      <span>当前仅看：<strong>${esc(state.matrixSelectedCell.product)}</strong> · <strong>${esc(
      state.matrixSelectedCell.date
    )}</strong></span>
      <button class="btn-secondary btn-sm" id="btn-clear-cell">显示全部日期与品种</button>
    `;
    document.getElementById("btn-clear-cell").addEventListener("click", () => {
      state.matrixSelectedCell = null;
      renderProductDateMatrix();
    });
    displayBuckets = buckets.filter(
      (b) => b.product === state.matrixSelectedCell.product && b.report_date === state.matrixSelectedCell.date
    );
  } else {
    filterBar.hidden = true;
  }

  const grid = document.getElementById("matrix-grid");
  if (!state.matrixHasItems) {
    if (state.matrixSelectedCell) {
      ensureCrosstabCellItems(state.matrixSelectedCell.product, state.matrixSelectedCell.date, grid);
    } else {
      grid.innerHTML = '<div class="empty-hero" style="min-height:90px;">全品种矩阵已启用轻量加速模式：点击上方任意「品种 × 日期」单元格，或在顶部筛选单个品种，按需加载完整观点卡片与原页红框。</div>';
    }
  } else {
    const outerMap = new Map();
    if (state.matrixGroupBy === "date_product") {
      const sorted = [...displayBuckets].sort((a, b) => {
        if (a.report_date !== b.report_date) return a.report_date < b.report_date ? 1 : -1;
        return (b.counts?.total || 0) - (a.counts?.total || 0);
      });
      for (const b of sorted) {
        const k = b.report_date;
        if (!outerMap.has(k)) outerMap.set(k, []);
        outerMap.get(k).push(b);
      }
    } else {
      for (const b of displayBuckets) {
        const k = b.product;
        if (!outerMap.has(k)) outerMap.set(k, []);
        outerMap.get(k).push(b);
      }
    }

    grid.innerHTML = Array.from(outerMap.entries())
      .map(([groupTitle, groupBuckets]) => {
        const totalInGroup = groupBuckets.reduce((acc, b) => acc + (b.counts?.total || 0), 0);
        return `
          <div class="pd-section">
            <div class="pd-section-head">
              <div class="pd-section-title">
                <span>${esc(groupTitle)}</span>
                <span class="tag">${groupBuckets.length} 个日度切片 · ${totalInGroup} 条观点</span>
              </div>
            </div>
            ${groupBuckets.map((b) => renderBucketCard(b, true)).join("")}
          </div>
        `;
      })
      .join("");
  }

  crosstabEl.querySelectorAll("[data-cell-prod]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const prod = btn.dataset.cellProd;
      const dstr = btn.dataset.cellDate;
      if (state.matrixSelectedCell && state.matrixSelectedCell.product === prod && state.matrixSelectedCell.date === dstr) {
        state.matrixSelectedCell = null;
      } else {
        state.matrixSelectedCell = { product: prod, date: dstr };
      }
      renderProductDateMatrix();
    });
  });

  wireMatrixCardActions(grid);
}

/* ==========================================================================
   SINGLE REPORT READER VIEW
   ========================================================================== */
function renderReportList() {
  const el = document.getElementById("report-list");
  document.getElementById("rail-count").textContent = `共 ${state.reports.length} 篇研报`;
  if (!state.reports.length) {
    el.innerHTML = '<div class="empty-hero">无匹配研报</div>';
    return;
  }
  el.innerHTML = state.reports
    .map((r) => {
      const c = r.counts || {};
      const prods = (r.products || []).map((p) => `<span class="tag">${esc(p)}</span>`).join("");
      const pub = r.author_display || (r.publishers || [])[0] || "";
      const active = r.pdf_sha256 === state.selectedSha ? "active" : "";
      return `
        <div class="report-item ${active}" data-sha="${r.pdf_sha256}">
          <div class="ri-meta">
            <span>${esc(r.report_date || "未知日期")} · ${r.page_count} 页</span>
            <span>${esc(pub)}</span>
          </div>
          <div class="ri-title">${esc(r.title || r.pdf_path)}</div>
          <div class="ri-tags">
            ${prods}
            ${(c.views_total ?? 0) > 0 ? `<span class="tag kind-view">观点 ${c.views_verified ?? 0}/${c.views_total}</span>` : ""}
            <span class="tag kind-fact">数据 ${c.facts_verified ?? 0}/${c.facts_total ?? 0}</span>
          </div>
        </div>
      `;
    })
    .join("");

  el.querySelectorAll(".report-item").forEach((card) => {
    card.addEventListener("click", () => selectReport(card.dataset.sha));
  });
}

function renderStanceMatrix(views) {
  const el = document.getElementById("stance-matrix");
  if (!views || !views.length) {
    el.hidden = true;
    return;
  }
  el.hidden = false;
  const priceViews = views.filter((v) => v.stance_type === "price_outlook" || v.topic_slot === "price");
  const stratViews = views.filter((v) => v.stance_type === "trading_strategy" || (v.strategy_action && v.strategy_action !== "none"));
  const driverViews = views.filter((v) => ["supply", "demand", "inventory", "cost_profit", "basis_spread", "policy"].includes(v.topic_slot));
  const riskViews = views.filter((v) => v.stance_type === "risk_watch" || v.topic_slot === "risk");

  const makeChips = (list, labelFn) =>
    list.length
      ? list
          .slice(0, 5)
          .map((v) => {
            const imp = viewDisplayImp(v);
            return `<button class="sm-chip" data-scroll-id="${v.item_id}"><span class="tag ${impClass(imp)}" style="padding:0 6px;font-size:10px;">${esc(IMP_LABELS[imp] || imp)}</span> ${esc(labelFn(v))}</button>`;
          })
          .join("")
      : '<span style="font-size:12px;color:var(--text-faint);">未单独提及</span>';

  el.innerHTML = `
    <div class="sm-block">
      <div class="sm-label">核心价格判断</div>
      <div class="sm-chips">${makeChips(priceViews, (v) => `${v.target_product || v.subject} (${v.horizon_text || HORIZON_LABELS[v.horizon_bucket] || "即时"})`)}</div>
    </div>
    <div class="sm-block">
      <div class="sm-label">操作策略</div>
      <div class="sm-chips">${makeChips(stratViews, (v) => ACTION_LABELS[v.strategy_action] || v.statement.slice(0, 18))}</div>
    </div>
    <div class="sm-block">
      <div class="sm-label">基本面多空雷达</div>
      <div class="sm-chips">${makeChips(driverViews, (v) => `${TOPIC_LABELS[v.topic_slot] || v.topic_slot}·${(v.driver_tags && v.driver_tags[0]) || v.subject.slice(0, 8)}`)}</div>
    </div>
    <div class="sm-block">
      <div class="sm-label">风险与监测</div>
      <div class="sm-chips">${makeChips(riskViews, (v) => (v.driver_tags && v.driver_tags[0]) || v.statement.slice(0, 18))}</div>
    </div>
  `;

  el.querySelectorAll("[data-scroll-id]").forEach((btn) => {
    btn.addEventListener("click", () => scrollToCard(btn.dataset.scrollId));
  });
}

function scrollToCard(itemId) {
  const card = document.querySelector(`[data-card-id="${CSS.escape(itemId)}"]`);
  if (!card) return;
  card.scrollIntoView({ block: "center", behavior: "smooth" });
  card.classList.add("flash");
  setTimeout(() => card.classList.remove("flash"), 1600);
}

function groupTablesAndProse(facts) {
  const tableGroups = new Map();
  const proseFacts = [];
  for (const f of facts) {
    const ev = f.evidence || {};
    const sk = ev.source_kind;
    if (sk === "table_cell" || sk === "visual_table_image") {
      const tid = (ev.block_ids && ev.block_ids[0]) || "table";
      const key = `${f.page_number}:${tid}`;
      if (!tableGroups.has(key)) {
        tableGroups.set(key, {
          key,
          page_number: f.page_number,
          table_id: tid,
          source_kind: sk,
          bboxes: ev.bboxes || [],
          source_name: f.source_name,
          source_role: f.source_role,
          period_text: f.period_text,
          rows: [],
        });
      }
      const g = tableGroups.get(key);
      if (ev.bboxes && ev.bboxes.length) g.bboxes.push(...ev.bboxes);
      g.rows.push(f);
    } else {
      proseFacts.push(f);
    }
  }
  return { tables: Array.from(tableGroups.values()), proseFacts };
}

async function selectReport(sha) {
  state.selectedSha = sha;
  state.expandedTables.clear();
  if (!state.reportsLoaded) await loadReports();
  renderReportList();

  const detail = await fetchPb(`/api/v2/report.pb?sha=${encodeURIComponent(sha)}`, PbCodec.decodeReportDetail);
  state.detail = detail;
  const run = detail.run;

  document.getElementById("empty-detail").hidden = true;
  document.getElementById("detail-content").hidden = false;

  const tags = [];
  for (const p of run.products || []) tags.push(`<span class="tag kind-view">${esc(p)}</span>`);
  if (run.author_display) tags.push(`<span class="tag kind-view">${esc(run.author_display)}</span>`);
  else for (const pub of run.publishers || []) tags.push(`<span class="tag">${esc(pub)}</span>`);
  tags.push(`<span class="tag">${esc(run.report_date || "未知日期")}</span>`);
  tags.push(`<span class="tag">${run.page_count} 页</span>`);
  document.getElementById("detail-meta-pills").innerHTML = tags.join("");
  document.getElementById("detail-title").textContent = run.title || run.pdf_path;

  const c = run.counts || {};
  const vCodeVal = (detail.views || []).filter((v) => v.review_status === "code_validated").length;
  const fCodeVal = (detail.facts || []).filter((f) => f.review_status === "code_validated").length;
  const vLabel = (c.views_verified ?? 0) > 0 || vCodeVal === 0
    ? `主观观点 ${c.views_verified ?? 0}/${c.views_total ?? 0} 条已核验`
    : `主观观点 ${vCodeVal}/${c.views_total ?? 0} 条代码校验`;
  const fLabel = (c.facts_verified ?? 0) > 0 || fCodeVal === 0
    ? `客观数据 ${c.facts_verified ?? 0}/${c.facts_total ?? 0} 条已核验`
    : `客观数据 ${fCodeVal}/${c.facts_total ?? 0} 条代码校验`;
  document.getElementById("detail-submeta").textContent =
    `${vLabel} · ${fLabel} · 未猜值图表 ${(run.visual_gaps || []).length} 项`;
  document.getElementById("btn-open-pdf").href = `/api/v2/pdf?sha=${encodeURIComponent(sha)}`;

  const pageSel = document.getElementById("subfilter-page");
  pageSel.innerHTML = '<option value="">全部页码</option>';
  for (let p = 1; p <= run.page_count; p++) {
    const opt = document.createElement("option");
    opt.value = String(p);
    opt.textContent = `第 ${p} 页`;
    pageSel.appendChild(opt);
  }

  state.activeKind = "all";
  renderStanceMatrix(detail.views);
  renderFeed();
}

function renderMediaColumn(sha, page, bboxes, badgeText) {
  const info = shotInfo(sha, page, bboxes);
  const hl = info.relBox
    ? `<div class="ucard-crop-highlight" style="left:${info.relBox[0]}%;top:${info.relBox[1]}%;width:${info.relBox[2]}%;height:${info.relBox[3]}%;"></div>`
    : "";
  return `
    <div class="ucard-media" data-zoom-page="${page}" data-zoom-sha="${esc(sha)}" data-zoom-bbox="${esc(JSON.stringify(bboxes))}">
      <div class="ucard-shot-frame loading">
        <img src="${info.url}" loading="lazy" alt="第${page}页截图" onload="this.parentElement.classList.remove('loading')">
        ${hl}
        <span class="ucard-page-tag">${esc(badgeText)}</span>
        <span class="ucard-zoom-pill">放大整页 ⤢</span>
      </div>
    </div>
  `;
}

function renderViewCard(v, sha) {
  const bboxes = (v.evidence || {}).bboxes || [];
  const imp = viewDisplayImp(v);
  const stanceLabel = STANCE_LABELS[v.stance_type] || TOPIC_LABELS[v.topic_slot] || "主观观点";
  const stCls = statusClass(v.review_status);
  const stText = STATUS_LABELS[v.review_status] || v.review_status;
  const horizonDisp = v.horizon_text || HORIZON_LABELS[v.horizon_bucket] || "未指明";
  const actionDisp = v.strategy_action && v.strategy_action !== "none" ? ACTION_LABELS[v.strategy_action] || v.strategy_action : "—";
  const headline = v.template_statement || v.statement;
  const eligText = ELIGIBILITY_LABELS[v.signal_eligibility] || v.signal_eligibility || "—";
  const topicDisp = TOPIC_LABELS[v.topic_slot] || v.topic_slot || "综合";
  const pubDateDisp = v.doc_report_date || (v.pdf_created_at ? String(v.pdf_created_at).slice(0, 10) : v.report_date) || "—";

  return `
    <article class="ucard" data-card-id="${v.item_id}" data-card-sha="${esc(sha)}">
      ${renderMediaColumn(sha, v.page_number, bboxes, `第 ${v.page_number} 页`)}
      <div class="ucard-body">
        <div class="label-row">
          <span class="tag kind-view">${esc(stanceLabel)}</span>
          <span class="tag ${impClass(imp)}">${esc(IMP_LABELS[imp] || imp)}</span>
          ${v.author_display ? `<span class="tag">${esc(v.author_display)}</span>` : ""}
          ${v.view_score !== null && v.view_score !== undefined ? `<span class="tag ${v.view_score > 0 ? "dir-up" : v.view_score < 0 ? "dir-down" : "dir-range"}">评分 ${esc(fmtScore(v.view_score))}</span>` : '<span class="tag">无评分</span>'}
          <span class="tag ${v.is_actionable_signal ? "dir-up" : "slot"}">${esc(eligText)}</span>
          ${v.contract ? `<span class="tag">合约 ${esc(v.contract)}</span>` : ""}
          <span class="tag ${stCls}">${esc(stText)}</span>
        </div>

        <div class="ucard-title">${esc(headline)}</div>
        ${v.condition_text ? `<div class="ucard-cond"><strong>前提条件：</strong>${esc(v.condition_text)}</div>` : ""}

        <div class="slot-grid">
          <div class="sg-item"><span>标准品种</span><strong>${esc(v.resolved_product || v.target_product || v.subject)}</strong></div>
          <div class="sg-item"><span>期限周期</span><strong>${esc(horizonDisp)}</strong></div>
          <div class="sg-item"><span>维度归类</span><strong>${esc(topicDisp)}</strong></div>
          <div class="sg-item"><span>指标物理方向</span><strong>${esc(METRIC_DIR_LABELS[v.metric_direction] || v.direction || "—")}</strong></div>
          <div class="sg-item"><span>语气 / 策略</span><strong>${esc(actionDisp !== "—" ? actionDisp : (CONVICTION_LABELS[v.conviction] || "未明"))}</strong></div>
          <div class="sg-item"><span>正文发布日</span><strong>${esc(pubDateDisp)}</strong></div>
        </div>

        <div class="ucard-quote"><strong>原文：</strong>${esc(v.quote)}</div>
        ${!isAdmittedStatus(v.review_status) && v.review_reason ? `<div class="ucard-review-note">复核提示：${esc(v.review_reason)}</div>` : ""}

        <div class="ucard-foot">
          <details class="json-toggle">
            <summary>{ } JSON</summary>
            <pre>${esc(JSON.stringify(v, null, 2))}</pre>
          </details>
        </div>
      </div>
    </article>
  `;
}

function renderFactCard(f, sha) {
  const bboxes = (f.evidence || {}).bboxes || [];
  const stCls = statusClass(f.review_status);
  const stText = STATUS_LABELS[f.review_status] || f.review_status;
  const valStr = f.value !== null && f.value !== undefined ? f.value : (f.raw_value_text || "—");
  const measure = MEASURE_LABELS[f.measure_type] || f.measure_type;
  const comp = COMP_LABELS[f.comparison_kind] || "";

  return `
    <article class="ucard" data-card-id="${f.item_id}" data-card-sha="${esc(sha)}">
      ${renderMediaColumn(sha, f.page_number, bboxes, `第 ${f.page_number} 页`)}
      <div class="ucard-body">
        <div class="label-row">
          <span class="tag kind-fact">${esc(f.kind === "observed" ? "客观观测" : f.kind === "estimate" ? "统计估算" : "衍生指标")}</span>
          <span class="tag slot">${esc(f.metric_category)}</span>
          <span class="tag ${stCls}">${esc(stText)}</span>
        </div>

        <div class="ucard-title">${esc(f.subject)} · ${esc(f.metric)}</div>
        <div class="ucard-metric-val">
          <span>${esc(valStr)}</span>
          ${f.unit ? `<span class="unit">${esc(f.unit)}</span>` : ""}
        </div>

        <div class="slot-grid">
          <div class="sg-item"><span>量型 / 口径</span><strong>${esc(measure)}${comp ? ` · ${esc(comp)}` : ""}</strong></div>
          <div class="sg-item"><span>统计时期</span><strong>${esc(f.asof || f.period_text || "未明")}</strong></div>
          <div class="sg-item"><span>数据源</span><strong>${esc(f.source_name || "未署名")} (${esc(f.source_role)})</strong></div>
        </div>

        <div class="ucard-quote"><strong>原文：</strong>${esc(f.quote)}</div>
        ${!isAdmittedStatus(f.review_status) && f.review_reason ? `<div class="ucard-review-note">复核提示：${esc(f.review_reason)}</div>` : ""}

        <div class="ucard-foot">
          <details class="json-toggle">
            <summary>{ } JSON</summary>
            <pre>${esc(JSON.stringify(f, null, 2))}</pre>
          </details>
        </div>
      </div>
    </article>
  `;
}

function renderTableCard(t, sha) {
  const verCount = t.rows.filter((r) => isAdmittedStatus(r.review_status)).length;
  const hasCodeOnly = verCount > 0 && !t.rows.some((r) => r.review_status === "verified");
  const expanded = state.expandedTables.has(t.key);
  const displayRows = expanded ? t.rows : t.rows.slice(0, 10);

  return `
    <article class="ucard">
      ${renderMediaColumn(sha, t.page_number, t.bboxes, `第 ${t.page_number} 页 · 表格`)}
      <div class="ucard-body">
        <div class="label-row">
          <span class="tag kind-table">结构化数据表 (${t.rows.length} 条)</span>
          ${t.period_text ? `<span class="tag">时期 ${esc(t.period_text)}</span>` : ""}
          ${t.source_name ? `<span class="tag">来源 ${esc(t.source_name)}</span>` : ""}
          <span class="tag ${verCount === t.rows.length ? "verified" : "pending"}">${hasCodeOnly ? "代码校验" : "已核验"} ${verCount}/${t.rows.length}</span>
        </div>

        <div class="tbl-preview-wrap">
          <table class="tbl-preview">
            <thead>
              <tr><th>标的</th><th>指标</th><th>数值</th><th>单位</th><th>时期</th><th>状态</th></tr>
            </thead>
            <tbody>
              ${displayRows
                .map((r) => `
                  <tr>
                    <td><strong>${esc(r.subject)}</strong></td>
                    <td>${esc(r.metric)}</td>
                    <td><strong>${esc(r.value ?? r.raw_value_text ?? "—")}</strong></td>
                    <td>${esc(r.unit || "")}</td>
                    <td>${esc(r.period_text || "")}</td>
                    <td><span class="tag ${statusClass(r.review_status)}" style="margin:0;">${esc(STATUS_LABELS[r.review_status] || r.review_status)}</span></td>
                  </tr>
                `)
                .join("")}
            </tbody>
          </table>
        </div>

        ${
          t.rows.length > 10
            ? `<div><button class="btn-secondary btn-sm" data-toggle-table="${esc(t.key)}">${
                expanded ? "收起表格" : `展开全部 ${t.rows.length} 行`
              }</button></div>`
            : ""
        }
      </div>
    </article>
  `;
}

function renderFeed() {
  const d = state.detail;
  const sha = state.selectedSha;
  const statusVal = document.getElementById("subfilter-status").value;
  const pageVal = document.getElementById("subfilter-page").value;

  const matchItem = (x) => {
    if (pageVal && String(x.page_number) !== pageVal) return false;
    if (statusVal === "verified" && !isAdmittedStatus(x.review_status)) return false;
    if (statusVal === "pending" && isAdmittedStatus(x.review_status)) return false;
    return true;
  };

  const views = d.views.filter(matchItem);
  const factsFiltered = d.facts.filter(matchItem);
  const { tables, proseFacts } = groupTablesAndProse(factsFiltered);
  const gaps = (d.run.visual_gaps || []).filter((g) => !pageVal || String(g.page_number) === pageVal);
  const skipped = (d.run.skipped_pages || []).filter((s) => !pageVal || String(s.page_number) === pageVal);
  const omissions = d.run.review_omissions || [];

  document.getElementById("cnt-all").textContent = views.length + tables.length + proseFacts.length;
  document.getElementById("cnt-views").textContent = views.length;
  document.getElementById("cnt-tables").textContent = tables.length;
  document.getElementById("cnt-facts").textContent = proseFacts.length;
  document.getElementById("cnt-gaps").textContent = gaps.length + skipped.length + omissions.length;

  document.querySelectorAll("#seg-tabs .seg").forEach((b) => {
    b.classList.toggle("active", b.dataset.kind === state.activeKind);
  });

  const chunks = [];
  if (state.activeKind === "all" || state.activeKind === "views") {
    for (const v of views) chunks.push(renderViewCard(v, sha));
  }
  if (state.activeKind === "all" || state.activeKind === "tables") {
    for (const t of tables) chunks.push(renderTableCard(t, sha));
  }
  if (state.activeKind === "all" || state.activeKind === "facts") {
    for (const f of proseFacts) chunks.push(renderFactCard(f, sha));
  }
  if (state.activeKind === "gaps") {
    for (const g of gaps) {
      chunks.push(`
        <article class="ucard">
          ${renderMediaColumn(sha, g.page_number, [], `第 ${g.page_number} 页`)}
          <div class="ucard-body">
            <div class="label-row"><span class="tag pending">未猜值图表缺口</span></div>
            <div class="ucard-title">${esc(g.title_or_quote)}</div>
            <div class="ucard-quote">${esc(g.reason)}</div>
          </div>
        </article>
      `);
    }
    for (const sp of skipped) {
      chunks.push(`<div class="gap-card"><strong>第 ${sp.page_number} 页已跳过（模板页）</strong><span>${esc(sp.reason)}</span></div>`);
    }
    for (const o of omissions) {
      chunks.push(`<div class="gap-card"><strong>独立复核提示遗漏：${esc(o.subject)} (${esc(o.item_type)})</strong><span class="ucard-quote">${esc(o.quote)}</span><span>${esc(o.reason)}</span></div>`);
    }
  }

  const feedEl = document.getElementById("cards-feed");
  feedEl.innerHTML = chunks.length
    ? chunks.join("")
    : '<div class="empty-hero">当前筛选下暂无提取卡片。</div>';

  feedEl.querySelectorAll("[data-zoom-page]").forEach((el) => {
    el.addEventListener("click", () => {
      const pno = Number(el.dataset.zoomPage);
      let bboxes = [];
      try {
        bboxes = JSON.parse(el.dataset.zoomBbox || "[]");
      } catch (_) {}
      openLightbox(pno, bboxes);
    });
  });

  feedEl.querySelectorAll("[data-toggle-table]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const k = btn.dataset.toggleTable;
      if (state.expandedTables.has(k)) state.expandedTables.delete(k);
      else state.expandedTables.add(k);
      renderFeed();
    });
  });
}

/* ==========================================================================
   LIGHTBOX & WORKSPACE NAVIGATION
   ========================================================================== */
async function openLightboxFor(sha, pageNumber, bboxes = []) {
  if (sha && (!state.detail || state.selectedSha !== sha)) {
    state.selectedSha = sha;
    state.detail = await fetchPb(`/api/v2/report.pb?sha=${encodeURIComponent(sha)}`, PbCodec.decodeReportDetail);
  }
  openLightbox(pageNumber, bboxes);
}

function openLightbox(pageNumber, bboxes = []) {
  state.lbPage = pageNumber;
  state.lbBboxes = bboxes;
  state.lbTextMode = false;
  renderLightbox();
  document.getElementById("lightbox").showModal();
}

function renderLightbox() {
  const run = state.detail.run;
  const sha = state.selectedSha;
  document.getElementById("lb-title").textContent = `${run.title || "研报原页"} · 第 ${state.lbPage} 页`;
  document.getElementById("lb-open-pdf").href = `/api/v2/pdf?sha=${encodeURIComponent(sha)}`;

  const pagesEl = document.getElementById("lb-pages");
  const btns = [];
  for (let p = 1; p <= run.page_count; p++) {
    btns.push(`<button class="lb-page-btn ${p === state.lbPage ? "active" : ""}" data-lb-page="${p}">P${p}</button>`);
  }
  pagesEl.innerHTML = btns.join("");
  pagesEl.querySelectorAll("[data-lb-page]").forEach((b) => {
    b.addEventListener("click", () => {
      state.lbPage = Number(b.dataset.lbPage);
      state.lbBboxes = [];
      renderLightbox();
    });
  });

  const imgWrap = document.getElementById("lb-img-wrap");
  const textPre = document.getElementById("lb-text");
  document.getElementById("lb-toggle-text").textContent = state.lbTextMode ? "切回原图" : "查看原文";
  imgWrap.hidden = state.lbTextMode;
  textPre.hidden = !state.lbTextMode;

  if (!state.lbTextMode) {
    document.getElementById("lb-img").src = `/api/v2/page-image?sha=${encodeURIComponent(sha)}&page=${state.lbPage}`;
    const layer = document.getElementById("lb-bbox-layer");
    layer.innerHTML = (state.lbBboxes || [])
      .map((b) => {
        const [x0, y0, x1, y1] = b;
        return `<div class="lb-bbox" style="left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%;"></div>`;
      })
      .join("");
  } else {
    const pt = (state.detail.page_texts || []).find((x) => x.page_number === state.lbPage);
    const ocr = pt && pt.ocr_lines && pt.ocr_lines.length ? `\n\n--- OCR 补充 ---\n${pt.ocr_lines.join("\n")}` : "";
    textPre.textContent = (pt ? pt.text : "(无原生文本)") + ocr;
  }
}

function switchWorkspaceView(view) {
  state.workspaceView = view;
  document.querySelectorAll(".vs-btn").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  document.getElementById("reports-shell").hidden = view !== "reports";
  document.getElementById("matrix-shell").hidden = view !== "matrix";
  if (view === "matrix") {
    loadProductMatrix();
  } else if (!state.reportsLoaded) {
    loadReports();
  }
}

function bindEvents() {
  document.querySelectorAll(".vs-btn").forEach((b) => {
    b.addEventListener("click", () => switchWorkspaceView(b.dataset.view));
  });
  let timer = null;
  document.getElementById("filter-q").addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      _clearMatrixCaches();
      if (state.workspaceView === "matrix") loadProductMatrix();
      else loadReports();
    }, 220);
  });
  document.getElementById("filter-product").addEventListener("change", () => {
    const chosen = document.getElementById("filter-product").value;
    if (chosen) {
      state.calendarProduct = chosen;
      state.calendarDate = null;
      state.kgSelectedNode = null;
    }
    if (state.workspaceView === "matrix") loadProductMatrix();
    else loadReports();
  });
  document.getElementById("filter-publisher").addEventListener("change", () => {
    _clearMatrixCaches();
    if (state.workspaceView === "matrix") loadProductMatrix();
    else loadReports();
  });
  for (const id of ["filter-sort", "filter-has-views"]) {
    document.getElementById(id).addEventListener("change", () => {
      if (state.workspaceView === "matrix") loadProductMatrix();
      else loadReports();
    });
  }
  document.querySelectorAll("#matrix-group-tabs .seg").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.matrixGroupBy = btn.dataset.mgroup;
      const isSingle = state.matrixGroupBy === "analyst_view" || state.matrixGroupBy === "calendar";
      const filterProd = document.getElementById("filter-product").value;
      const targetProd = filterProd || state.calendarProduct || "螺纹钢";
      if (isSingle && state.matrixLoadedProduct === targetProd && state.matrixData) {
        renderProductDateMatrix();
      } else if (!isSingle && !filterProd && state.matrixLoadedProduct === "" && state.matrixData) {
        renderProductDateMatrix();
      } else if (!isSingle && filterProd && state.matrixLoadedProduct === filterProd && state.matrixHasItems) {
        renderProductDateMatrix();
      } else {
        loadProductMatrix();
      }
    });
  });
  document.getElementById("matrix-only-verified").addEventListener("change", (e) => {
    state.matrixOnlyVerified = e.target.checked;
    _clearMatrixCaches();
    loadProductMatrix();
  });
  document.querySelectorAll("#seg-tabs .seg").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeKind = btn.dataset.kind;
      renderFeed();
    });
  });
  for (const id of ["subfilter-status", "subfilter-page"]) {
    document.getElementById(id).addEventListener("change", renderFeed);
  }
  document.getElementById("btn-full-pages").addEventListener("click", () => openLightbox(1, []));
  document.getElementById("lb-close").addEventListener("click", () => document.getElementById("lightbox").close());
  document.getElementById("lb-toggle-text").addEventListener("click", () => {
    state.lbTextMode = !state.lbTextMode;
    renderLightbox();
  });

  bindImaModalEvents();
}

/* ==========================================================================
   IMA QR CODE LOGIN & SYNC MODAL (Homepage Embedded)
   ========================================================================== */
const IMA_AUTH_LABELS = {
  authenticated: "已登录",
  auth_required: "待扫码登录",
  expired: "登录已失效",
  not_checked: "未检测",
  checking: "检测中",
  unavailable: "服务暂不可用",
};

function renderImaQrBase64(b64, generatedAt) {
  const img = document.getElementById("ima-qr-img");
  const empty = document.getElementById("ima-qr-empty");
  const meta = document.getElementById("ima-qr-meta");
  if (!b64) return;
  try {
    const bin = atob(b64);
    const arr = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
    const blob = new Blob([arr], { type: "image/png" });
    if (state.imaQrUrl) URL.revokeObjectURL(state.imaQrUrl);
    state.imaQrUrl = URL.createObjectURL(blob);
    img.src = state.imaQrUrl;
    img.hidden = false;
    empty.hidden = true;
    meta.textContent = generatedAt ? `二维码生成于 ${generatedAt.replace("T", " ").slice(0, 19)} UTC · 请用微信扫码` : "请使用微信扫描官方二维码登录";
  } catch (_) {}
}

function fmtDuration(sec) {
  if (sec === null || sec === undefined || Number.isNaN(Number(sec))) return "";
  const s = Math.max(0, Math.floor(Number(sec)));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return m > 0 ? `${m}分${String(r).padStart(2, "0")}秒` : `${r}秒`;
}

function fmtBytes(n) {
  if (!n || n <= 0) return "0 B";
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(0)} KB`;
  return `${n} B`;
}

function isImaJobRunning(job) {
  if (!job) return false;
  const phase = (job.progress && job.progress.phase) || job.stage;
  if (job.stage === "done" || phase === "done") return false;
  return job.state === "running";
}

function renderImaJobProgress(job) {
  const prog = job.progress || {};
  const phase = prog.phase || job.stage || "catalog";
  const stateStr = job.state || "running";
  const isRunning = isImaJobRunning(job);
  const isDone = !isRunning;
  const cat = prog.catalog || {};
  const sel = prog.selection || {};
  const dl = prog.download || {};
  const counts = job.counts || {};

  const dlTotal = dl.total ?? counts.download_total ?? 0;
  const dlSucceeded = dl.succeeded ?? counts.downloaded ?? 0;
  const dlFailed = dl.failed ?? counts.download_failed ?? 0;
  const dlUnattempted = dl.unattempted ?? Math.max(0, dlTotal - dlSucceeded - dlFailed);

  const steps = [
    { key: "catalog", label: "① 扫描目录" },
    { key: "selection", label: "② 增量筛选" },
    { key: "download", label: "③ 下载 PDF" },
    { key: "database", label: "④ 写入入库" },
  ];
  const phaseOrder = {
    prepare: 0,
    catalog: 0,
    selection: 1,
    download: 2,
    finalize: 3,
    pg_dry_run: 3,
    pg_apply: 3,
    pg_repeat: 3,
    verify: 3,
    database: 3,
    import: 3,
    done: 4,
  };
  const curIdx = stateStr === "succeeded" || phase === "done" || job.stage === "done" ? 4 : (phaseOrder[phase] ?? 0);

  let pct = 8;
  let barLabel = "";
  let barClass = "";
  if (stateStr === "succeeded") {
    pct = 100;
    barLabel = dlTotal > 0 ? `已完成 · 已下载 ${dlSucceeded}/${dlTotal} 篇并入库` : "100% · 同步与入库已完成";
    barClass = "done";
  } else if (isDone && stateStr === "partial") {
    pct = dlTotal > 0 ? Math.min(99, Math.max(1, Math.round((dlSucceeded / dlTotal) * 100))) : 100;
    const skipParts = [];
    if (dlFailed > 0) skipParts.push(`跳过/失败 ${dlFailed}`);
    if (dlUnattempted > 0) skipParts.push(`未尝试 ${dlUnattempted}`);
    const skipText = skipParts.length ? `（${skipParts.join("，")}）` : "";
    const dbSuffix = counts.pg_reports ? " · 已入库" : "";
    barLabel = dlTotal > 0
      ? `部分完成 · 已下载 ${dlSucceeded}/${dlTotal} 篇${skipText}${dbSuffix}`
      : `部分完成${dbSuffix}`;
    barClass = "warn";
  } else if (isDone && (stateStr === "failed" || stateStr === "interrupted")) {
    pct = dlTotal > 0 ? Math.round((dlSucceeded / dlTotal) * 100) : 0;
    barLabel = stateStr === "interrupted" ? "任务已中断（已有记录保留，可恢复下载）" : "任务未完成（已有文件与记录保留）";
    barClass = "err";
  } else if (curIdx === 0) {
    const fTot = cat.folders_discovered || 0;
    const fDone = cat.folders_completed || 0;
    const pages = cat.pages ?? counts.catalog_pages ?? 0;
    if (fTot > 0 && fDone > 0) {
      pct = Math.round(10 + 28 * Math.min(1, fDone / fTot));
      barLabel = `阶段 1/4 · 文件夹 ${fDone}/${fTot}（已扫 ${pages} 页）`;
    } else {
      // Smoothly advance inside stage 1 (8% -> 34%) as pages accumulate so progress is visible
      pct = Math.min(34, 8 + Math.round(pages * 0.45));
      barLabel = `阶段 1/4 · 已扫 ${pages} 页 / ${cat.entries ?? counts.catalog_entries ?? 0} 条（目录总量扫描中）`;
    }
  } else if (curIdx === 1) {
    pct = 42;
    barLabel = `阶段 2/4 · 正在筛选新增待下载研报`;
  } else if (curIdx === 2) {
    const done = dl.completed ?? (dlSucceeded + dlFailed);
    if (dlTotal > 0) {
      const ratio = Math.min(1, done / dlTotal);
      pct = Math.round(45 + 45 * ratio);
      barLabel = `阶段 3/4 · 下载 ${done}/${dlTotal} 篇 (${Math.round(ratio * 100)}%)`;
    } else {
      pct = 50;
      barLabel = `阶段 3/4 · 准备下载 PDF`;
    }
  } else {
    pct = 94;
    barLabel = `阶段 4/4 · 正在写入 PostgreSQL 并校验原件`;
  }

  if (stateStr === "partial") barClass = "warn";
  else if (stateStr === "failed" || stateStr === "interrupted") barClass = "err";

  const elapsed = prog.elapsed_seconds != null
    ? fmtDuration(prog.elapsed_seconds)
    : (job.started_at && isRunning ? fmtDuration((Date.now() - Date.parse(job.started_at)) / 1000) : "");
  const doneLabelMap = { succeeded: "已完成", partial: "部分完成", interrupted: "已中断", failed: "未完成" };
  const elapsedText = isRunning
    ? (elapsed ? `已运行 ${elapsed}` : "运行中")
    : (elapsed ? `${doneLabelMap[stateStr] || stateStr} · 用时 ${elapsed}` : (doneLabelMap[stateStr] || stateStr));

  const stepHtml = steps
    .map((s, i) => {
      const cls = i < curIdx ? "done" : (i === curIdx && isRunning ? "curr" : "");
      return `<div class="ima-step ${cls}">${s.label}</div>`;
    })
    .join("");

  const metrics = [];
  if (cat.pages != null || counts.catalog_pages != null) {
    metrics.push(`<div>已扫目录：<strong>${cat.pages ?? counts.catalog_pages} 页 / ${cat.entries ?? counts.catalog_entries ?? 0} 条</strong></div>`);
  }
  if (cat.commodity_unique_reports_seen != null) {
    metrics.push(`<div>商品研报候选：<strong>${cat.commodity_unique_reports_seen} 份</strong></div>`);
  }
  if (cat.folders_discovered != null) {
    metrics.push(`<div>目录文件夹：<strong>${cat.folders_completed ?? 0} / ${cat.folders_discovered}</strong></div>`);
  }
  if (cat.current_folder && curIdx === 0 && isRunning) {
    metrics.push(`<div>当前目录：<strong>${esc(cat.current_folder)}</strong></div>`);
  }
  if (sel.pending_downloads != null) {
    metrics.push(`<div>${isDone ? "剩余未下载" : "待下载新增"}：<strong>${sel.pending_downloads} 份</strong></div>`);
  }
  if (dlTotal > 0) {
    const extraSkip = dlUnattempted > 0 ? ` / 未尝试 ${dlUnattempted}` : "";
    metrics.push(`<div>PDF 下载：<strong>成功 ${dlSucceeded} / 跳过 ${dlFailed}${extraSkip} / 共 ${dlTotal}</strong> (${fmtBytes(dl.bytes)})</div>`);
  }
  if (dl.current_title && curIdx === 2 && isRunning) {
    metrics.push(`<div style="grid-column:1/-1;">正在下载：<strong>${esc(dl.current_title)}</strong></div>`);
  }
  if (counts.pg_reports) {
    metrics.push(`<div style="grid-column:1/-1;">数据库回读：<strong>${counts.pg_reports} 条目录 / ${counts.pg_unique_sha256 ?? "—"} 份唯一原件</strong></div>`);
  }

  const errNote = prog.error && prog.error.message && stateStr !== "succeeded"
    ? `<div class="ima-job-note" style="color:var(--amber);">${esc(prog.error.message)}</div>`
    : "";

  return `
    <div class="ima-job-top">
      <span class="ima-job-stage">${esc(job.message || `任务状态：${stateStr}`)}</span>
      <span class="ima-job-elapsed">${esc(elapsedText)}</span>
    </div>
    <div class="ima-steps">${stepHtml}</div>
    <div class="ima-bar-wrap">
      <div class="ima-bar-head">
        <span>${esc(barLabel)}</span>
        <span>${pct}%</span>
      </div>
      <div class="ima-bar-track">
        <div class="ima-bar-fill ${barClass}" style="width:${pct}%;"></div>
      </div>
    </div>
    ${metrics.length ? `<div class="ima-job-metrics">${metrics.join("")}</div>` : ""}
    ${errNote}
    ${prog.note ? `<div class="ima-job-note">${esc(prog.note)}</div>` : ""}
  `;
}

function syncImaPolling(isRunning) {
  const modal = document.getElementById("ima-modal");
  const modalOpen = Boolean(modal && modal.open);

  if (modalOpen && isRunning) {
    if (!state.imaPollTimer) {
      state.imaPollTimer = setInterval(() => {
        if (modal.open) refreshImaStatus();
      }, 3500);
    }
  } else if (state.imaPollTimer) {
    clearInterval(state.imaPollTimer);
    state.imaPollTimer = null;
  }

  // Keep polling lightly in background while a sync job is running so the topbar badge updates
  if (isRunning && !modalOpen) {
    if (!state.imaBgPollTimer) {
      state.imaBgPollTimer = setInterval(() => {
        if (!document.getElementById("ima-modal").open) refreshImaStatus();
      }, 5000);
    }
  } else if (state.imaBgPollTimer) {
    clearInterval(state.imaBgPollTimer);
    state.imaBgPollTimer = null;
  }
}

function updateImaUi(payload) {
  const st = (payload && payload.status) || {};
  const auth = st.auth_state || "not_checked";
  const btn = document.getElementById("btn-ima-login");
  const btnLbl = document.getElementById("ima-btn-label");
  const badge = document.getElementById("ima-modal-badge");
  const msgBox = document.getElementById("ima-msg-box");
  const jobBox = document.getElementById("ima-job-box");
  const resumeBtn = document.getElementById("ima-act-resume");

  const isAuth = auth === "authenticated";
  const job = st.job;
  const isRunning = isImaJobRunning(job);

  btn.classList.toggle("ok", isAuth && !isRunning);
  btn.classList.toggle("warn", isRunning || (!isAuth && auth !== "not_checked"));
  if (isRunning) {
    const p = (job.progress || {});
    const dl = p.download || {};
    const cat = p.catalog || {};
    if (dl.total > 0) btnLbl.textContent = `IMA 同步 ${dl.completed ?? 0}/${dl.total}`;
    else if (cat.pages != null) btnLbl.textContent = `IMA 扫描 ${cat.pages}页`;
    else btnLbl.textContent = "IMA 同步中…";
  } else {
    btnLbl.textContent = isAuth ? "IMA 已登录" : (auth === "expired" ? "IMA 重扫登录" : "IMA 扫码登录");
  }

  badge.textContent = isRunning ? "同步进行中" : (IMA_AUTH_LABELS[auth] || auth);
  badge.className = `tag ${isRunning ? "kind-view" : (isAuth ? "dir-up" : (auth === "expired" || auth === "auth_required" ? "dir-range" : ""))}`;

  const lastOk = st.last_success && st.last_success.at ? ` · 上次同步 ${st.last_success.at.replace("T", " ").slice(0, 16)}` : "";
  if (payload && payload.message) {
    msgBox.textContent = `${payload.message}${lastOk}`;
  } else if (isAuth) {
    msgBox.textContent = `IMA 官方会话已登录就绪，可直接点击「拉取最新研报」执行增量同步${lastOk}`;
  } else {
    msgBox.textContent = `当前状态：${IMA_AUTH_LABELS[auth] || auth}。请点击「获取 / 刷新二维码」，微信扫码后点击「检查登录态」${lastOk}`;
  }

  const qrImg = document.getElementById("ima-qr-img");
  const qrEmpty = document.getElementById("ima-qr-empty");
  const qrMeta = document.getElementById("ima-qr-meta");
  if (isAuth) {
    if (qrImg) qrImg.hidden = true;
    if (qrEmpty) {
      qrEmpty.hidden = false;
      qrEmpty.textContent = "✓ 微信已扫码登录成功（会话在内存中保活）";
    }
    if (qrMeta) qrMeta.textContent = "登录态有效 · 可直接拉取最新研报";
  } else if (payload && payload.qr_base64) {
    renderImaQrBase64(payload.qr_base64, payload.generated_at || st.qr_generated_at);
  }

  const canResume = Boolean(
    st.capabilities && st.capabilities.resume_only && job && ["partial", "failed", "interrupted"].includes(job.state)
  );
  resumeBtn.hidden = !canResume;

  if (job) {
    jobBox.hidden = false;
    jobBox.innerHTML = renderImaJobProgress(job);
  } else {
    jobBox.hidden = true;
  }

  state.imaJobRunning = isRunning;
  syncImaPolling(isRunning);
}

async function ensureImaCsrf() {
  if (state.imaCsrf) return state.imaCsrf;
  const res = await fetch("/api/ima/session", { credentials: "same-origin" });
  const data = await res.json();
  state.imaCsrf = data.csrf || null;
  return state.imaCsrf;
}

async function refreshImaStatus({ tryExistingQr = false } = {}) {
  try {
    const res = await fetch("/api/ima/status", { credentials: "same-origin" });
    const data = await res.json();
    updateImaUi(data);
    if (tryExistingQr && data.status && data.status.qr_available && data.status.auth_state !== "authenticated") {
      const qrRes = await fetch("/api/ima/qr", { credentials: "same-origin" });
      if (qrRes.ok) updateImaUi(await qrRes.json());
    }
    return data;
  } catch (_) {
    updateImaUi({ ok: false, message: "本地 IMA 会话服务暂未连接", status: { auth_state: "unavailable" } });
    return null;
  }
}

async function postImaAction(endpoint, busyLabel) {
  const msgBox = document.getElementById("ima-msg-box");
  msgBox.textContent = busyLabel;
  try {
    const csrf = await ensureImaCsrf();
    const res = await fetch(endpoint, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-IMA-CSRF": csrf || "",
      },
      body: "{}",
    });
    const data = await res.json();
    updateImaUi(data);
    return data;
  } catch (err) {
    msgBox.textContent = `请求失败：${err.message || err}`;
    return null;
  }
}

function bindImaModalEvents() {
  const modal = document.getElementById("ima-modal");
  document.getElementById("btn-ima-login").addEventListener("click", async () => {
    modal.showModal();
    await ensureImaCsrf();
    await refreshImaStatus({ tryExistingQr: true });
  });
  const stopModalPoll = () => {
    if (state.imaPollTimer) {
      clearInterval(state.imaPollTimer);
      state.imaPollTimer = null;
    }
  };
  document.getElementById("ima-modal-close").addEventListener("click", () => {
    modal.close();
  });
  modal.addEventListener("close", () => {
    stopModalPoll();
    syncImaPolling(Boolean(state.imaJobRunning));
  });
  document.getElementById("ima-act-qr").addEventListener("click", () => postImaAction("/api/ima/qr", "正在向 IMA 官网申请最新微信登录二维码…"));
  document.getElementById("ima-act-check").addEventListener("click", () => postImaAction("/api/ima/check", "正在核验 IMA 登录状态…"));
  document.getElementById("ima-act-sync").addEventListener("click", () => postImaAction("/api/ima/sync", "正在启动增量研报同步…"));
  document.getElementById("ima-act-resume").addEventListener("click", () => postImaAction("/api/ima/resume", "正在恢复未完成下载队列…"));
}

(async function init() {
  bindEvents();
  refreshImaStatus();
  state.calendarProduct = "螺纹钢";
  await Promise.all([loadOverview(), loadProductMatrix()]);
})();
