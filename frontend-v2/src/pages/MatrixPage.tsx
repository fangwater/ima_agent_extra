import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { Calendar, FileText, Search, TrendingDown, TrendingUp } from 'lucide-react';
import { analystDb } from '../api/client';
import { StatusScope } from '../gen/analyst_db/v1/analyst_db_pb';
import { EChart } from '../components/EChart';
import type { LightboxTarget } from '../components/PdfLightbox';
import { dateOffsetDays, fmtInt, fmtNum, fmtSigned, stanceMeta } from '../lib/format';

interface MatrixPageProps {
  maxReportDate: string;
  onOpenLightbox: (target: LightboxTarget) => void;
}

type DatePreset = '30d' | '90d' | '180d' | '2026' | '2025' | 'all';

export function MatrixPage({ maxReportDate, onOpenLightbox }: MatrixPageProps) {
  const [preset, setPreset] = useState<DatePreset>('90d');
  const [admittedOnly, setAdmittedOnly] = useState(true);
  const [prodSearch, setProdSearch] = useState('');
  const [selectedProduct, setSelectedProduct] = useState<string>('铜');
  const [selectedDate, setSelectedDate] = useState<string>('');

  const { dateFrom, dateTo } = useMemo(() => {
    const anchor = maxReportDate || '2026-11-30';
    if (preset === '30d') return { dateFrom: dateOffsetDays(anchor, -30), dateTo: anchor };
    if (preset === '90d') return { dateFrom: dateOffsetDays(anchor, -90), dateTo: anchor };
    if (preset === '180d') return { dateFrom: dateOffsetDays(anchor, -180), dateTo: anchor };
    if (preset === '2026') return { dateFrom: '2026-01-01', dateTo: '2026-12-31' };
    if (preset === '2025') return { dateFrom: '2025-01-01', dateTo: '2025-12-31' };
    return { dateFrom: '2025-01-01', dateTo: anchor };
  }, [preset, maxReportDate]);

  const statusScope = admittedOnly ? StatusScope.VERIFIED : StatusScope.ALL;

  const gridQuery = useQuery({
    queryKey: ['product-grid', statusScope, dateFrom, dateTo],
    queryFn: () =>
      analystDb.getProductGrid({
        statusScope,
        dateFrom,
        dateTo,
      }),
    staleTime: 60_000,
  });

  const products = useMemo(() => {
    const list = gridQuery.data?.products || [];
    const q = prodSearch.trim().toLowerCase();
    if (!q) return list;
    return list.filter((p) => p.product.toLowerCase().includes(q));
  }, [gridQuery.data, prodSearch]);

  const activeProduct = useMemo(() => {
    const all = gridQuery.data?.products || [];
    if (all.length === 0) return selectedProduct;
    if (all.some((p) => p.product === selectedProduct)) return selectedProduct;
    return all[0].product;
  }, [gridQuery.data, selectedProduct]);

  const seriesQuery = useQuery({
    queryKey: ['product-series', activeProduct, statusScope, dateFrom, dateTo],
    queryFn: () =>
      analystDb.getProductSeries({
        product: activeProduct,
        statusScope,
        dateFrom,
        dateTo,
      }),
    enabled: Boolean(activeProduct),
    staleTime: 60_000,
  });

  const points = seriesQuery.data?.points || [];
  const cells = seriesQuery.data?.cells || [];

  const activeDate = useMemo(() => {
    if (selectedDate && cells.some((c) => c.reportDate === selectedDate)) {
      return selectedDate;
    }
    return cells.length > 0 ? cells[cells.length - 1].reportDate : '';
  }, [selectedDate, cells]);

  const dayDetailQuery = useQuery({
    queryKey: ['product-day-detail', activeProduct, activeDate, statusScope],
    queryFn: () =>
      analystDb.getProductDayDetail({
        product: activeProduct,
        reportDate: activeDate,
        statusScope,
        includeRawViews: false,
      }),
    enabled: Boolean(activeProduct && activeDate),
    staleTime: 60_000,
  });

  const latestPt = points.length > 0 ? points[points.length - 1] : undefined;

  const factorChartOption = useMemo(() => {
    const dates = points.map((p) => p.reportDate);
    const ratingMeans = points.map((p) =>
      p.ratingMeanEffective !== undefined ? Number(p.ratingMeanEffective.toFixed(3)) : null,
    );
    const ema20 = points.map((p) =>
      p.ratingEwm20 !== undefined ? Number(p.ratingEwm20.toFixed(3)) : null,
    );
    const gateLong = points.map((p) => Number(p.gateLong.toFixed(3)));

    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      legend: { top: 0, textStyle: { fontSize: 11, color: '#4b5563' } },
      grid: { left: 48, right: 50, top: 36, bottom: 30 },
      xAxis: {
        type: 'category',
        data: dates,
        axisLine: { lineStyle: { color: '#c4cbd4' } },
        axisLabel: { fontSize: 10, color: '#6b7280' },
      },
      yAxis: [
        {
          type: 'value',
          name: '观点得分',
          min: -2.2,
          max: 2.2,
          nameTextStyle: { fontSize: 10, color: '#6b7280' },
          axisLabel: { fontSize: 10, color: '#6b7280' },
          splitLine: { lineStyle: { color: '#eceef1' } },
        },
        {
          type: 'value',
          name: 'Gate Long',
          min: 0.2,
          max: 1.6,
          nameTextStyle: { fontSize: 10, color: '#6b7280' },
          axisLabel: { fontSize: 10, color: '#6b7280' },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: '日频均分 (Rating Mean)',
          type: 'bar',
          barMaxWidth: 10,
          data: ratingMeans,
          itemStyle: {
            color: (params: { value: number | null }) =>
              params.value !== null && params.value >= 0
                ? 'rgba(21, 128, 61, 0.34)'
                : 'rgba(185, 28, 28, 0.34)',
          },
        },
        {
          name: 'EMA20 趋势信号',
          type: 'line',
          smooth: 0.2,
          symbolSize: 4,
          data: ema20,
          lineStyle: { width: 2.3, color: '#1f2937' },
          itemStyle: { color: '#1f2937' },
        },
        {
          name: '多头控仓乘数 (Gate Long)',
          type: 'line',
          yAxisIndex: 1,
          smooth: 0.2,
          symbol: 'none',
          data: gateLong,
          lineStyle: { width: 1.7, type: 'dashed', color: '#1d4ed8' },
        },
      ],
    };
  }, [points]);

  return (
    <div className="flex h-[calc(100vh-55px)] flex-col bg-[#f8f8f6]">
      {/* Sub-toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[#dfe3e8] bg-[#fcfcfb] px-5 py-2">
        <div className="inline-flex items-center gap-0.5 rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5 text-xs">
          {(
            [
              ['30d', '近30天'],
              ['90d', '近90天'],
              ['180d', '近180天'],
              ['2026', '2026全年'],
              ['2025', '2025全年'],
              ['all', '全历史'],
            ] as [DatePreset, string][]
          ).map(([k, label]) => (
            <button
              key={k}
              type="button"
              onClick={() => setPreset(k)}
              className={`rounded-[3px] border px-2.5 py-1 font-semibold transition ${
                preset === k
                  ? 'border-[#c4cbd4] bg-white text-[#111827]'
                  : 'border-transparent text-[#4b5563] hover:text-[#111827]'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        <div className="flex items-center gap-3 text-xs">
          <label className="inline-flex h-[29px] cursor-pointer items-center gap-1.5 rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 font-medium text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]">
            <input
              type="checkbox"
              checked={admittedOnly}
              onChange={(e) => setAdmittedOnly(e.target.checked)}
              className="accent-[#1d4ed8]"
            />
            仅已准入（程序校验或模型复核）
          </label>
          <span className="font-mono-num rounded-[3px] border border-[#dfe3e8] bg-[#f4f5f7] px-2 py-1 text-[11px] font-semibold text-[#4b5563]">
            {gridQuery.data?.effectiveDateFrom || dateFrom} ~ {gridQuery.data?.effectiveDateTo || dateTo} ·{' '}
            {fmtInt(gridQuery.data?.products.length)} 品种
          </span>
        </div>
      </div>

      {/* Main Split Workspace */}
      <div className="flex min-h-0 flex-1 overflow-hidden">
        {/* Left Product Rail */}
        <aside className="flex w-60 shrink-0 flex-col border-r border-[#dfe3e8] bg-white">
          <div className="border-b border-[#dfe3e8] p-2.5">
            <div className="relative">
              <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-[#6b7280]" />
              <input
                type="search"
                value={prodSearch}
                onChange={(e) => setProdSearch(e.target.value)}
                placeholder="筛选品种…"
                className="h-[31px] w-full rounded-[4px] border border-[#c4cbd4] bg-white pr-2.5 pl-8 text-xs text-[#111827] outline-none focus:border-[#1d4ed8]"
              />
            </div>
          </div>
          <div className="flex-1 overflow-y-auto p-1.5">
            {products.map((p) => {
              const active = p.product === activeProduct;
              const sm = stanceMeta(p.latestStance);
              return (
                <button
                  key={p.product}
                  type="button"
                  onClick={() => {
                    setSelectedProduct(p.product);
                    setSelectedDate('');
                  }}
                  className={`mb-0.5 flex w-full items-center justify-between rounded-[4px] border px-2.5 py-2 text-left text-xs transition ${
                    active
                      ? 'border-[#1f2937] bg-[#1f2937] text-white'
                      : 'border-transparent text-[#111827] hover:border-[#dfe3e8] hover:bg-[#fcfcfb]'
                  }`}
                >
                  <div className="min-w-0">
                    <div className="truncate font-semibold">{p.product}</div>
                    <div
                      className={`font-mono-num text-[10.5px] ${
                        active ? 'text-[#d1d5db]' : 'text-[#6b7280]'
                      }`}
                    >
                      {fmtInt(p.totalViews)} 观点 · {p.dates} 日
                    </div>
                  </div>
                  <span
                    className={`shrink-0 rounded-[3px] border px-1.5 py-0.5 text-[10.5px] font-semibold ${
                      active ? 'border-white/30 bg-white/15 text-white' : sm.badgeClass
                    }`}
                  >
                    {sm.label}
                  </span>
                </button>
              );
            })}
          </div>
        </aside>

        {/* Right Editorial Canvas */}
        <section className="flex-1 space-y-4 overflow-y-auto p-5">
          {/* Paper Hero + KPI Row */}
          <div className="paper-hero p-4">
            <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2 border-b border-[#dfe3e8] pb-2.5">
              <div className="flex items-center gap-2.5">
                <h2 className="font-serif-paper m-0 text-[19px] font-bold text-[#111827]">
                  {activeProduct} · 主观观点研究台与日频因子
                </h2>
                {latestPt && (
                  <span
                    className={`rounded-[3px] border px-2 py-0.5 text-[11px] font-semibold ${
                      stanceMeta(latestPt.netStance).badgeClass
                    }`}
                  >
                    {stanceMeta(latestPt.netStance).label}
                  </span>
                )}
              </div>
              <span className="font-mono-num text-xs text-[#6b7280]">
                最新正文发布日：{latestPt?.reportDate || '—'} · 覆盖{' '}
                {fmtInt(seriesQuery.data?.summary?.coverage?.institutionCount)} 家机构
              </span>
            </div>

            <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-5">
              <div className="paper-subbox p-2.5">
                <div className="text-[11px] font-semibold text-[#6b7280]">EMA20 趋势信号</div>
                <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#111827]">
                  {fmtSigned(latestPt?.ratingEwm20, 3)}
                </div>
                <div className="font-mono-num text-[10.5px] text-[#6b7280]">
                  Norm: {fmtSigned(latestPt?.normSignal, 3)}
                </div>
              </div>

              <div className="paper-subbox p-2.5">
                <div className="text-[11px] font-semibold text-[#6b7280]">多空控仓乘数</div>
                <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#1d4ed8]">
                  {fmtNum(latestPt?.gateLong, 2)}×
                  <span className="ml-1.5 text-xs font-normal text-[#6b7280]">
                    / 空 {fmtNum(latestPt?.gateShort, 2)}×
                  </span>
                </div>
                <div className="font-mono-num text-[10.5px] text-[#6b7280]">
                  有效观测 {latestPt?.validObs ?? 0} 日
                </div>
              </div>

              <div className="paper-subbox p-2.5">
                <div className="text-[11px] font-semibold text-[#6b7280]">共识度 / 广度</div>
                <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#111827]">
                  {fmtNum(latestPt?.agreement, 2)}
                </div>
                <div className="font-mono-num text-[10.5px] text-[#6b7280]">
                  广度 {fmtNum(latestPt?.breadth, 2)} · 标准差 {fmtNum(latestPt?.ratingStd, 2)}
                </div>
              </div>

              <div className="paper-subbox p-2.5">
                <div className="text-[11px] font-semibold text-[#6b7280]">最新日立场转向</div>
                <div className="font-mono-num mt-0.5 flex items-center gap-2 text-[17px] font-bold">
                  <span className="inline-flex items-center text-[#15803d]">
                    <TrendingUp className="mr-0.5 h-4 w-4" />
                    {latestPt?.nUpgrades ?? 0}
                  </span>
                  <span className="inline-flex items-center text-[#b91c1c]">
                    <TrendingDown className="mr-0.5 h-4 w-4" />
                    {latestPt?.nDowngrades ?? 0}
                  </span>
                </div>
                <div className="font-mono-num text-[10.5px] text-[#6b7280]">
                  Turning: {fmtSigned(latestPt?.turningSignal, 3)}
                </div>
              </div>

              <div className="paper-subbox p-2.5">
                <div className="text-[11px] font-semibold text-[#6b7280]">窗口内样本量</div>
                <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#111827]">
                  {fmtInt(seriesQuery.data?.summary?.totalViews)} 观点
                </div>
                <div className="font-mono-num text-[10.5px] text-[#6b7280]">
                  {cells.length} 有效发布日
                </div>
              </div>
            </div>
          </div>

          {/* Factor Chart */}
          <div className="paper-card p-4">
            <div className="mb-2 flex items-baseline justify-between gap-2">
              <div>
                <h3 className="font-serif-paper m-0 text-[15px] font-bold text-[#111827]">
                  图 1：{activeProduct} 日频观点得分与 EMA20 时序平滑曲线
                </h3>
                <p className="m-0 text-[11.5px] text-[#6b7280]">
                  正文研报发布日 (T) 驱动 · 全历史预热 EMA20 (min_periods=3) · 点击任意日期定位下方明细
                </p>
              </div>
              {seriesQuery.isFetching && <span className="text-xs text-[#6b7280]">更新中…</span>}
            </div>
            <EChart
              option={factorChartOption}
              height={285}
              onClickPoint={(params) => {
                const p = params as { name?: string };
                if (p?.name) setSelectedDate(p.name);
              }}
            />
          </div>

          {/* Card Calendar Strip */}
          <div className="paper-card p-3.5">
            <div className="mb-2.5 flex items-center justify-between">
              <span className="font-serif-paper inline-flex items-center gap-1.5 text-[13.5px] font-bold text-[#111827]">
                <Calendar className="h-3.5 w-3.5 text-[#4b5563]" />
                卡片日历（点击日期按需加载当日研报明细）
              </span>
              <span className="font-mono-num text-[11px] text-[#6b7280]">
                当前选中：{activeDate || '—'}
              </span>
            </div>
            <div className="flex gap-1.5 overflow-x-auto pb-1">
              {cells
                .slice()
                .reverse()
                .slice(0, 45)
                .map((c) => {
                  const sm = stanceMeta(c.netStance);
                  const isSel = c.reportDate === activeDate;
                  return (
                    <button
                      key={c.reportDate}
                      type="button"
                      onClick={() => setSelectedDate(c.reportDate)}
                      className={`flex w-[86px] shrink-0 flex-col rounded-[4px] border px-2 py-1.5 text-left transition ${
                        isSel
                          ? 'border-[#1f2937] bg-[#1f2937] text-white'
                          : 'border-[#dfe3e8] bg-[#fcfcfb] hover:border-[#1f2937] hover:bg-white'
                      }`}
                    >
                      <span
                        className={`font-mono-num text-[10.5px] ${
                          isSel ? 'text-[#d1d5db]' : 'text-[#6b7280]'
                        }`}
                      >
                        {c.reportDate.slice(5)}
                      </span>
                      <div className="mt-1 flex items-center justify-between gap-1">
                        <span
                          className={`truncate text-[11px] font-semibold ${
                            isSel ? 'text-white' : sm.textColor
                          }`}
                        >
                          {sm.label}
                        </span>
                        <span
                          className={`font-mono-num shrink-0 text-[10px] ${
                            isSel ? 'text-[#d1d5db]' : 'text-[#6b7280]'
                          }`}
                        >
                          {c.reportCount}篇
                        </span>
                      </div>
                    </button>
                  );
                })}
            </div>
          </div>

          {/* Day Event Detail */}
          <div className="paper-card p-4">
            <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2 border-b border-[#dfe3e8] pb-2.5">
              <div>
                <h3 className="font-serif-paper m-0 text-[15px] font-bold text-[#111827]">
                  {activeProduct} · {activeDate || '—'} 当日研报观点明细
                </h3>
                <p className="m-0 mt-0.5 text-xs text-[#6b7280]">
                  共 {dayDetailQuery.data?.reportEvents.length ?? 0} 篇研报事件
                  {dayDetailQuery.data?.cell?.counts && (
                    <> · 程序校验 {fmtInt(dayDetailQuery.data.cell.counts.codeValidated)}
                      {' · '}模型复核 {fmtInt(dayDetailQuery.data.cell.counts.modelVerified)}
                      {' · '}未准入 {fmtInt(dayDetailQuery.data.cell.counts.notAdmitted)}</>
                  )}
                  {dayDetailQuery.data?.cell?.headline ? ` · ${dayDetailQuery.data.cell.headline}` : ''}
                </p>
              </div>
              {dayDetailQuery.isFetching && <span className="text-xs text-[#1d4ed8]">加载中…</span>}
            </div>

            <div className="space-y-2.5">
              {(dayDetailQuery.data?.reportEvents || []).map((ev, idx) => {
                const sm = stanceMeta(ev.implication);
                return (
                  <div
                    key={`${ev.pdfSha256}-${idx}`}
                    className="rounded-[4px] border border-[#dfe3e8] bg-[#fcfcfb] p-3 hover:border-[#c4cbd4] hover:bg-white"
                  >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={`rounded-[3px] border px-1.5 py-0.5 text-[11px] font-semibold ${sm.badgeClass}`}
                          >
                            {sm.label}{' '}
                            {fmtSigned(ev.conclusionScore ?? ev.conclusionScoreInclPending, 2)}
                            {ev.conclusionScore === undefined && ev.conclusionScoreInclPending !== undefined && " · 含未准入"}
                          </span>
                          {ev.stanceChange && ev.stanceChange !== 'unchanged' && (
                            <span
                              className={`rounded-[3px] border px-1.5 py-0.5 text-[10.5px] font-semibold ${
                                ev.stanceChange === 'upgrade'
                                  ? 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]'
                                  : 'border-[#fecaca] bg-[#fef2f2] text-[#b91c1c]'
                              }`}
                            >
                              {ev.stanceChange === 'upgrade' ? '↑ 调高' : '↓ 调低'}{' '}
                              {fmtSigned(ev.scoreDelta, 2)}
                            </span>
                          )}
                          <Link
                            to={`/analysts?institution=${encodeURIComponent(ev.institution)}&analyst=${encodeURIComponent(ev.analystName)}`}
                            className="text-xs font-semibold text-[#1d4ed8] hover:underline"
                          >
                            {ev.authorDisplay || ev.institution || '未知机构'}
                          </Link>
                          {ev.primaryHorizon && (
                            <span className="rounded-[3px] border border-[#dfe3e8] bg-[#f4f5f7] px-1.5 py-0.5 text-[10.5px] text-[#4b5563]">
                              {ev.primaryHorizon}
                            </span>
                          )}
                        </div>
                        <div className="mt-1.5 text-[13px] font-semibold text-[#111827]">
                          {ev.headline || ev.title}
                        </div>
                        {ev.primaryQuote && (
                          <p className="paper-quote mt-1.5 line-clamp-2 px-2.5 py-1.5 text-[12px] leading-relaxed text-[#4b5563]">
                            “{ev.primaryQuote}”
                          </p>
                        )}
                      </div>

                      <div className="flex shrink-0 items-center gap-1.5">
                        <button
                          type="button"
                          onClick={() =>
                            onOpenLightbox({
                              sha: ev.pdfSha256,
                              title: ev.title,
                              page: ev.headlinePage || 1,
                              pageCount: 200,
                              bboxes: ev.primaryBboxes,
                              quote: ev.primaryQuote,
                            })
                          }
                          className="inline-flex h-[28px] items-center gap-1 rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 text-[11.5px] font-semibold text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]"
                        >
                          <FileText className="h-3 w-3" /> P{ev.headlinePage || 1} 证据
                        </button>
                        <Link
                          to={`/reports?sha=${ev.pdfSha256}`}
                          className="inline-flex h-[28px] items-center rounded-[4px] bg-[#1f2937] px-2.5 text-[11.5px] font-semibold text-white hover:bg-[#374151]"
                        >
                          精读
                        </Link>
                      </div>
                    </div>
                  </div>
                );
              })}
              {!dayDetailQuery.isFetching && (dayDetailQuery.data?.reportEvents.length ?? 0) === 0 && (
                <p className="py-6 text-center text-xs text-[#6b7280]">当日暂无结构化研报事件。</p>
              )}
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
