import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import {
  Activity,
  Calendar,
  FileText,
  Grid3x3,
  Search,
  TrendingDown,
  TrendingUp,
} from 'lucide-react';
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
  const [onlyVerified, setOnlyVerified] = useState(false);
  const [subTab, setSubTab] = useState<'series' | 'heatmap'>('series');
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

  const statusScope = onlyVerified ? StatusScope.VERIFIED : StatusScope.ALL;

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

  // Ensure selectedProduct exists in list once loaded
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
    enabled: Boolean(activeProduct) && subTab === 'series',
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
    enabled: Boolean(activeProduct && activeDate) && subTab === 'series',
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
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
      },
      legend: {
        top: 0,
        textStyle: { fontSize: 11, color: '#475569' },
      },
      grid: { left: 48, right: 50, top: 36, bottom: 32 },
      xAxis: {
        type: 'category',
        data: dates,
        axisLabel: { fontSize: 10, color: '#64748b' },
      },
      yAxis: [
        {
          type: 'value',
          name: '观点得分',
          min: -2.2,
          max: 2.2,
          axisLabel: { fontSize: 10, color: '#64748b' },
          splitLine: { lineStyle: { color: '#f1f5f9' } },
        },
        {
          type: 'value',
          name: 'Gate Long',
          min: 0.2,
          max: 1.6,
          axisLabel: { fontSize: 10, color: '#64748b' },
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
                ? 'rgba(225, 29, 72, 0.32)'
                : 'rgba(16, 185, 129, 0.32)',
          },
        },
        {
          name: 'EMA20 趋势信号',
          type: 'line',
          smooth: 0.25,
          symbolSize: 4,
          data: ema20,
          lineStyle: { width: 2.5, color: '#0f172a' },
          itemStyle: { color: '#0f172a' },
        },
        {
          name: '多头控仓乘数 (Gate Long)',
          type: 'line',
          yAxisIndex: 1,
          smooth: 0.2,
          symbol: 'none',
          data: gateLong,
          lineStyle: { width: 1.8, type: 'dashed', color: '#4f46e5' },
        },
      ],
    };
  }, [points]);

  // Heatmap lookup map
  const heatmapLookup = useMemo(() => {
    const map = new Map<string, { stance: string; mean?: number; reports: number }>();
    for (const c of gridQuery.data?.cells || []) {
      map.set(`${c.product}::${c.reportDate}`, {
        stance: c.netStance,
        mean: c.quant?.ratingMean ?? c.quant?.conclusionScoreInclPending,
        reports: c.reportCount,
      });
    }
    return map;
  }, [gridQuery.data]);

  const heatmapDates = useMemo(() => (gridQuery.data?.dates || []).slice(0, 35), [gridQuery.data]);

  return (
    <div className="flex h-[calc(100vh-57px)] flex-col">
      {/* Sub-toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 py-2.5">
        <div className="flex items-center gap-2">
          <div className="inline-flex rounded-lg border border-slate-200 bg-slate-100/80 p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setSubTab('series')}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 font-medium transition ${
                subTab === 'series' ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Activity className="h-3.5 w-3.5" /> 单品种因子 & 懒加载日历
            </button>
            <button
              type="button"
              onClick={() => setSubTab('heatmap')}
              className={`inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 font-medium transition ${
                subTab === 'heatmap' ? 'bg-white text-slate-900 shadow-xs' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Grid3x3 className="h-3.5 w-3.5" /> 全品种热力矩阵
            </button>
          </div>

          <div className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 text-xs">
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
                className={`rounded-md px-2 py-1 font-medium transition ${
                  preset === k
                    ? 'bg-slate-900 text-white'
                    : 'text-slate-600 hover:bg-slate-100'
                }`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-3 text-xs">
          <label className="inline-flex cursor-pointer items-center gap-1.5 text-slate-600">
            <input
              type="checkbox"
              checked={onlyVerified}
              onChange={(e) => setOnlyVerified(e.target.checked)}
              className="rounded border-slate-300"
            />
            仅已核验 (verified)
          </label>
          <span className="font-mono-num rounded-md bg-slate-100 px-2 py-1 text-slate-600">
            窗口: {gridQuery.data?.effectiveDateFrom || dateFrom} ~ {gridQuery.data?.effectiveDateTo || dateTo} ·{' '}
            {fmtInt(gridQuery.data?.products.length)} 品种
          </span>
        </div>
      </div>

      {/* Main Content */}
      {subTab === 'heatmap' ? (
        <div className="flex-1 overflow-auto p-4">
          <div className="overflow-auto rounded-xl border border-slate-200 bg-white shadow-xs">
            <table className="w-full border-collapse text-xs">
              <thead className="sticky top-0 z-10 bg-slate-50">
                <tr>
                  <th className="sticky left-0 z-20 border-b border-r border-slate-200 bg-slate-50 px-3 py-2 text-left font-semibold text-slate-700">
                    品种 ({products.length})
                  </th>
                  {heatmapDates.map((d) => (
                    <th
                      key={d}
                      className="font-mono-num border-b border-slate-200 px-1.5 py-2 text-center font-medium text-slate-500"
                    >
                      {d.slice(5)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {products.slice(0, 60).map((p) => (
                  <tr key={p.product} className="hover:bg-slate-50/70">
                    <td className="sticky left-0 z-10 border-b border-r border-slate-100 bg-white px-3 py-1.5 font-medium text-slate-900">
                      <button
                        type="button"
                        onClick={() => {
                          setSelectedProduct(p.product);
                          setSubTab('series');
                        }}
                        className="hover:text-indigo-600 hover:underline"
                      >
                        {p.product}
                      </button>
                      <span className="font-mono-num ml-1.5 text-[10px] text-slate-400">
                        {p.dates}d
                      </span>
                    </td>
                    {heatmapDates.map((d) => {
                      const cell = heatmapLookup.get(`${p.product}::${d}`);
                      if (!cell) {
                        return (
                          <td key={d} className="border-b border-slate-100 p-1 text-center">
                            <span className="inline-block h-4 w-4 rounded-xs bg-slate-100/70" />
                          </td>
                        );
                      }
                      const m = stanceMeta(cell.stance);
                      return (
                        <td key={d} className="border-b border-slate-100 p-1 text-center">
                          <button
                            type="button"
                            title={`${p.product} ${d} · ${m.label} · 均分=${fmtSigned(cell.mean)} · ${cell.reports}篇`}
                            onClick={() => {
                              setSelectedProduct(p.product);
                              setSelectedDate(d);
                              setSubTab('series');
                            }}
                            className={`inline-flex h-5 w-6 items-center justify-center rounded-xs text-[10px] font-semibold text-white transition hover:scale-110 ${m.bgCell}`}
                          >
                            {cell.reports}
                          </button>
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 overflow-hidden">
          {/* Left Product Rail */}
          <aside className="flex w-60 shrink-0 flex-col border-r border-slate-200 bg-white">
            <div className="border-b border-slate-200 p-2.5">
              <div className="relative">
                <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-slate-400" />
                <input
                  type="search"
                  value={prodSearch}
                  onChange={(e) => setProdSearch(e.target.value)}
                  placeholder="筛选品种…"
                  className="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pr-2.5 pl-8 text-xs outline-none focus:border-slate-400 focus:bg-white"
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
                    className={`mb-0.5 flex w-full items-center justify-between rounded-lg px-2.5 py-2 text-left text-xs transition ${
                      active
                        ? 'bg-slate-900 text-white'
                        : 'text-slate-700 hover:bg-slate-100'
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="truncate font-semibold">{p.product}</div>
                      <div
                        className={`font-mono-num text-[10px] ${
                          active ? 'text-slate-300' : 'text-slate-400'
                        }`}
                      >
                        {fmtInt(p.totalViews)} 观点 · {p.dates} 日
                      </div>
                    </div>
                    <span
                      className={`shrink-0 rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                        active ? 'border-white/25 bg-white/15 text-white' : sm.badgeClass
                      }`}
                    >
                      {sm.label}
                    </span>
                  </button>
                );
              })}
            </div>
          </aside>

          {/* Right Product Workspace */}
          <section className="flex-1 space-y-4 overflow-y-auto p-4">
            {/* KPI Row */}
            <div className="grid grid-cols-2 gap-3 lg:grid-cols-6">
              <div className="rounded-xl border border-slate-200 bg-white p-3">
                <div className="text-[11px] font-medium text-slate-500">当前品种</div>
                <div className="mt-1 flex items-center gap-2">
                  <span className="text-lg font-bold text-slate-900">{activeProduct}</span>
                  {latestPt && (
                    <span className={`rounded border px-1.5 py-0.5 text-[11px] font-medium ${stanceMeta(latestPt.netStance).badgeClass}`}>
                      {stanceMeta(latestPt.netStance).label}
                    </span>
                  )}
                </div>
                <div className="font-mono-num mt-0.5 text-[11px] text-slate-400">
                  最新 {latestPt?.reportDate || '—'}
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3">
                <div className="text-[11px] font-medium text-slate-500">EMA20 趋势信号</div>
                <div className="font-mono-num mt-1 text-lg font-bold text-slate-900">
                  {fmtSigned(latestPt?.ratingEwm20, 3)}
                </div>
                <div className="font-mono-num mt-0.5 text-[11px] text-slate-400">
                  Norm: {fmtSigned(latestPt?.normSignal, 3)}
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3">
                <div className="text-[11px] font-medium text-slate-500">多空控仓乘数</div>
                <div className="font-mono-num mt-1 text-lg font-bold text-indigo-700">
                  {fmtNum(latestPt?.gateLong, 2)}×
                  <span className="ml-1.5 text-xs font-normal text-slate-400">
                    / 空 {fmtNum(latestPt?.gateShort, 2)}×
                  </span>
                </div>
                <div className="font-mono-num mt-0.5 text-[11px] text-slate-400">
                  有效观测 {latestPt?.validObs ?? 0} 日
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3">
                <div className="text-[11px] font-medium text-slate-500">最新日共识度</div>
                <div className="font-mono-num mt-1 text-lg font-bold text-slate-900">
                  {fmtNum(latestPt?.agreement, 2)}
                </div>
                <div className="font-mono-num mt-0.5 text-[11px] text-slate-400">
                  广度 {fmtNum(latestPt?.breadth, 2)} · 标准差 {fmtNum(latestPt?.ratingStd, 2)}
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3">
                <div className="text-[11px] font-medium text-slate-500">最新日立场转向</div>
                <div className="font-mono-num mt-1 flex items-center gap-2 text-lg font-bold">
                  <span className="inline-flex items-center text-rose-600">
                    <TrendingUp className="mr-0.5 h-4 w-4" />
                    {latestPt?.nUpgrades ?? 0}
                  </span>
                  <span className="inline-flex items-center text-emerald-600">
                    <TrendingDown className="mr-0.5 h-4 w-4" />
                    {latestPt?.nDowngrades ?? 0}
                  </span>
                </div>
                <div className="font-mono-num mt-0.5 text-[11px] text-slate-400">
                  Turning: {fmtSigned(latestPt?.turningSignal, 3)}
                </div>
              </div>

              <div className="rounded-xl border border-slate-200 bg-white p-3">
                <div className="text-[11px] font-medium text-slate-500">窗口内覆盖</div>
                <div className="font-mono-num mt-1 text-lg font-bold text-slate-900">
                  {fmtInt(seriesQuery.data?.summary?.coverage?.institutionCount)} 机构
                </div>
                <div className="font-mono-num mt-0.5 text-[11px] text-slate-400">
                  {fmtInt(seriesQuery.data?.summary?.totalViews)} 观点 · {cells.length} 交易日
                </div>
              </div>
            </div>

            {/* ECharts Factor Chart */}
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="mb-2 flex items-center justify-between">
                <div>
                  <h2 className="text-sm font-semibold text-slate-900">
                    {activeProduct} · 日频分析师观点因子与 EMA20 趋势（点击任意日期柱/点懒加载当日研报）
                  </h2>
                  <p className="text-[11px] text-slate-500">
                    全历史预热 EMA20 (min_periods=3) 后切片展示 · 通过 gRPC-Web Protobuf 秒级下发
                  </p>
                </div>
                {seriesQuery.isFetching && (
                  <span className="text-xs text-slate-400">加载因子序列…</span>
                )}
              </div>
              <EChart
                option={factorChartOption}
                height={290}
                onClickPoint={(params) => {
                  const p = params as { name?: string };
                  if (p?.name) setSelectedDate(p.name);
                }}
              />
            </div>

            {/* Interactive Date Strip */}
            <div className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-xs">
              <div className="mb-2 flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-slate-800">
                  <Calendar className="h-3.5 w-3.5 text-slate-500" />
                  近期观点日历（点击日期按需加载当日研报明细）
                </span>
                <span className="font-mono-num text-[11px] text-slate-500">
                  已选：{activeDate || '—'}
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
                        className={`flex w-20 shrink-0 flex-col rounded-lg border px-2 py-1.5 text-left transition ${
                          isSel
                            ? 'border-slate-900 bg-slate-900 text-white shadow-xs'
                            : 'border-slate-200 bg-slate-50/70 hover:border-slate-400 hover:bg-white'
                        }`}
                      >
                        <span className={`font-mono-num text-[10px] ${isSel ? 'text-slate-300' : 'text-slate-500'}`}>
                          {c.reportDate.slice(5)}
                        </span>
                        <div className="mt-1 flex items-center justify-between">
                          <span className={`text-[11px] font-semibold ${isSel ? 'text-white' : sm.textColor}`}>
                            {sm.label}
                          </span>
                          <span className={`font-mono-num text-[10px] ${isSel ? 'text-slate-300' : 'text-slate-500'}`}>
                            {c.reportCount}篇
                          </span>
                        </div>
                      </button>
                    );
                  })}
              </div>
            </div>

            {/* Lazy-Loaded Day Events Drawer */}
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2.5">
                <div>
                  <h3 className="text-sm font-semibold text-slate-900">
                    {activeProduct} · {activeDate || '—'} 当日研报观点明细（按日主键懒加载）
                  </h3>
                  <p className="text-xs text-slate-500">
                    共 {dayDetailQuery.data?.reportEvents.length ?? 0} 篇有效研报事件 ·{' '}
                    {dayDetailQuery.data?.cell?.headline || ''}
                  </p>
                </div>
                {dayDetailQuery.isFetching && (
                  <span className="text-xs text-indigo-600">正在加载当日明细…</span>
                )}
              </div>

              <div className="space-y-2.5">
                {(dayDetailQuery.data?.reportEvents || []).map((ev, idx) => {
                  const sm = stanceMeta(ev.implication);
                  return (
                    <div
                      key={`${ev.pdfSha256}-${idx}`}
                      className="rounded-lg border border-slate-200 bg-slate-50/50 p-3 hover:border-slate-300 hover:bg-white"
                    >
                      <div className="flex flex-wrap items-start justify-between gap-2">
                        <div className="min-w-0 flex-1">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className={`rounded border px-1.5 py-0.5 text-[11px] font-semibold ${sm.badgeClass}`}>
                              {sm.label} {fmtSigned(ev.conclusionScore ?? ev.conclusionScoreInclPending, 2)}
                            </span>
                            {ev.stanceChange && ev.stanceChange !== 'unchanged' && (
                              <span
                                className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${
                                  ev.stanceChange === 'upgrade'
                                    ? 'bg-rose-100 text-rose-800'
                                    : 'bg-emerald-100 text-emerald-800'
                                }`}
                              >
                                {ev.stanceChange === 'upgrade' ? '↑ 调高' : '↓ 调低'}{' '}
                                {fmtSigned(ev.scoreDelta, 2)}
                              </span>
                            )}
                            <Link
                              to={`/analysts?institution=${encodeURIComponent(ev.institution)}&analyst=${encodeURIComponent(ev.analystName)}`}
                              className="text-xs font-semibold text-indigo-700 hover:underline"
                            >
                              {ev.authorDisplay || ev.institution || '未知机构'}
                            </Link>
                            {ev.primaryHorizon && (
                              <span className="rounded bg-slate-200/70 px-1.5 py-0.5 text-[10px] text-slate-600">
                                {ev.primaryHorizon}
                              </span>
                            )}
                          </div>
                          <div className="mt-1 text-xs font-medium text-slate-900">
                            {ev.headline || ev.title}
                          </div>
                          {ev.primaryQuote && (
                            <p className="mt-1 line-clamp-2 text-[11.5px] leading-relaxed text-slate-600">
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
                            className="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                          >
                            <FileText className="h-3 w-3" /> P{ev.headlinePage || 1} 证据
                          </button>
                          <Link
                            to={`/reports?sha=${ev.pdfSha256}`}
                            className="rounded-md bg-slate-900 px-2 py-1 text-[11px] font-medium text-white hover:bg-slate-800"
                          >
                            精读
                          </Link>
                        </div>
                      </div>
                    </div>
                  );
                })}
                {!dayDetailQuery.isFetching && (dayDetailQuery.data?.reportEvents.length ?? 0) === 0 && (
                  <p className="py-6 text-center text-xs text-slate-400">
                    当日暂无结构化研报事件。
                  </p>
                )}
              </div>
            </div>
          </section>
        </div>
      )}
    </div>
  );
}
