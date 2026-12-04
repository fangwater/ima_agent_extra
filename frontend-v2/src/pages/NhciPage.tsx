import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { analystDb } from '../api/client';
import { EChart } from '../components/EChart';
import { fmtInt, fmtNum, fmtPct, fmtSigned } from '../lib/format';

interface NhciSummary {
  n_days?: number;
  cum_strategy?: number;
  cum_benchmark?: number;
  cum_excess?: number;
  cum_excess_bp?: number;
  excess_win_days?: number;
  excess_win_rate?: number;
  mdd_strategy?: number;
  mdd_benchmark?: number;
  avg_exposure?: number;
  ir_ann?: number;
}

interface NhciDailyRow {
  trading_day: string;
  bench_ret: number;
  raw_ret: number;
  norm_ret: number;
  active_neutral_ret: number;
  raw_excess: number;
  norm_excess: number;
  nav_bench: number;
  nav_raw: number;
  nav_norm: number;
  nav_active_neutral: number;
  gross_exposure: number;
}

interface NhciConstituent {
  symbol: string;
  name: string;
  product: string;
  weight: number;
  status: string;
  reports_done: number;
  reports_total: number;
  latest_ema20?: number | null;
  latest_gate_long?: number;
  avg_gate_long?: number;
  bench_cum_ret?: number;
  raw_excess_contrib?: number;
  norm_excess_contrib?: number;
  active_neutral_excess_contrib?: number;
}

interface NhciPayload {
  index_meta?: {
    index_name?: string;
    effective_date?: string;
    covered_count?: number;
    constituent_count?: number;
    covered_weight?: number;
  };
  window?: {
    actual_days?: number;
    start_date?: string;
    end_date?: string;
    latest_market_date?: string;
  };
  summary_raw?: NhciSummary;
  summary_norm?: NhciSummary;
  summary_active_neutral?: NhciSummary;
  daily?: NhciDailyRow[];
  constituents?: NhciConstituent[];
}

export function NhciPage() {
  const [windowDays, setWindowDays] = useState(20);
  const [mode, setMode] = useState<'raw' | 'norm' | 'active_neutral'>('raw');
  const [sortBy, setSortBy] = useState<'weight' | 'excess'>('weight');

  const q = useQuery({
    queryKey: ['nhci-backtest', windowDays],
    queryFn: () => analystDb.getNhciBacktest({ windowDays }),
    staleTime: 120_000,
  });

  const data: NhciPayload | null = useMemo(() => {
    if (!q.data?.payloadJson) return null;
    try {
      return JSON.parse(q.data.payloadJson) as NhciPayload;
    } catch {
      return null;
    }
  }, [q.data]);

  const activeSummary: NhciSummary | undefined = useMemo(() => {
    if (!data) return undefined;
    if (mode === 'norm') return data.summary_norm;
    if (mode === 'active_neutral') return data.summary_active_neutral;
    return data.summary_raw;
  }, [data, mode]);

  const daily = data?.daily || [];

  const getContribBps = (c: NhciConstituent): number => {
    const val =
      mode === 'norm'
        ? c.norm_excess_contrib
        : mode === 'active_neutral'
          ? c.active_neutral_excess_contrib
          : c.raw_excess_contrib;
    return (val ?? 0) * 10000;
  };

  const constituents = useMemo(() => {
    const arr = [...(data?.constituents || [])];
    if (sortBy === 'excess') {
      arr.sort((a, b) => getContribBps(b) - getContribBps(a));
    } else {
      arr.sort((a, b) => (b.weight ?? 0) - (a.weight ?? 0));
    }
    return arr;
  }, [data, sortBy, mode]);

  const navChartOption = useMemo(() => {
    const stratNav = daily.map((d) =>
      Number(
        (mode === 'norm'
          ? d.nav_norm
          : mode === 'active_neutral'
            ? d.nav_active_neutral
            : d.nav_raw
        ).toFixed(4),
      ),
    );
    const excessBp = daily.map((d) => {
      const ex =
        mode === 'norm'
          ? d.norm_excess
          : mode === 'active_neutral'
            ? d.active_neutral_ret - d.bench_ret
            : d.raw_excess;
      return Number(((ex ?? 0) * 10000).toFixed(1));
    });

    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      grid: { left: 54, right: 54, top: 36, bottom: 28 },
      xAxis: {
        type: 'category',
        data: daily.map((d) => d.trading_day),
        axisLabel: { fontSize: 10, color: '#64748b' },
      },
      yAxis: [
        {
          type: 'value',
          name: '净值',
          scale: true,
          axisLabel: { fontSize: 10 },
          splitLine: { lineStyle: { color: '#f1f5f9' } },
        },
        {
          type: 'value',
          name: '日超额(bp)',
          axisLabel: { fontSize: 10 },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: 'NHCI 基准多头',
          type: 'line',
          data: daily.map((d) => Number((d.nav_bench ?? 1).toFixed(4))),
          lineStyle: { width: 2, color: '#64748b', type: 'dashed' },
          symbol: 'none',
        },
        {
          name: '分析师观点控仓',
          type: 'line',
          data: stratNav,
          lineStyle: { width: 2.5, color: '#0f172a' },
          symbolSize: 5,
        },
        {
          name: '逐日超额 (bp)',
          type: 'bar',
          yAxisIndex: 1,
          barMaxWidth: 14,
          data: excessBp,
          itemStyle: {
            color: (p: { value: number }) =>
              p.value >= 0 ? 'rgba(21, 128, 61, 0.45)' : 'rgba(185, 28, 28, 0.45)',
          },
        },
      ],
    };
  }, [daily, mode]);

  return (
    <div className="mx-auto max-w-6xl space-y-4 p-6">
      <div className="paper-hero flex flex-wrap items-center justify-between gap-3 p-5">
        <div>
          <h1 className="font-serif-paper m-0 text-[20px] font-bold text-[#111827]">
            {data?.index_meta?.index_name || '南华综合指数'}（NHCI）分析师观点多头控仓超额评估
          </h1>
          <p className="mt-1 text-xs text-[#6b7280]">
            严格防未来函数（T &lt; t）· 覆盖 {data?.index_meta?.covered_count ?? 20}/
            {data?.index_meta?.constituent_count ?? 20} 成分（权重{' '}
            {fmtPct(data?.index_meta?.covered_weight, 1)}）
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="inline-flex rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5">
            {(
              [
                ['raw', '原始控仓'],
                ['norm', '等权归一化'],
                ['active_neutral', '主动中性'],
              ] as const
            ).map(([k, label]) => (
              <button
                key={k}
                type="button"
                onClick={() => setMode(k)}
                className={`rounded-[3px] border px-2.5 py-1 font-semibold ${
                  mode === k ? 'border-[#c4cbd4] bg-white text-[#111827]' : 'border-transparent text-[#4b5563]'
                }`}
              >
                {label}
              </button>
            ))}
          </div>

          <div className="inline-flex items-center gap-1">
            {[10, 15, 20, 40, 60].map((w) => (
              <button
                key={w}
                type="button"
                onClick={() => setWindowDays(w)}
                className={`rounded-[4px] px-2.5 py-1.5 font-semibold ${
                  windowDays === w
                    ? 'bg-[#1f2937] text-white'
                    : 'border border-[#c4cbd4] bg-white text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]'
                }`}
              >
                {w}D
              </button>
            ))}
          </div>
        </div>
      </div>

      {q.isLoading && (
        <div className="rounded-xl border border-slate-200 bg-white p-10 text-center text-sm text-slate-500">
          正在计算 NHCI 20 成分严格 PIT 回测…
        </div>
      )}

      {q.isError && (
        <div className="rounded-xl border border-rose-200 bg-rose-50 p-4 text-xs text-rose-800">
          回测计算失败：{(q.error as Error).message}
        </div>
      )}

      {data && activeSummary && (
        <>
          <div className="grid grid-cols-2 gap-3 md:grid-cols-6">
            <div className="rounded-xl border border-slate-200 bg-white p-3.5">
              <div className="text-[11px] text-slate-500">基准累计收益</div>
              <div className="font-mono-num mt-1 text-lg font-bold text-slate-900">
                {fmtPct(activeSummary.cum_benchmark, 2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5">
              <div className="text-[11px] text-slate-500">观点控仓收益</div>
              <div className="font-mono-num mt-1 text-lg font-bold text-slate-900">
                {fmtPct(activeSummary.cum_strategy, 2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5">
              <div className="text-[11px] text-slate-500">累计超额 (bp)</div>
              <div
                className={`font-mono-num mt-1 text-lg font-bold ${
                  (activeSummary.cum_excess_bp ?? 0) >= 0 ? 'text-rose-600' : 'text-emerald-600'
                }`}
              >
                {fmtSigned(activeSummary.cum_excess_bp, 1)} bp
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5">
              <div className="text-[11px] text-slate-500">平均多头仓位</div>
              <div className="font-mono-num mt-1 text-lg font-bold text-indigo-700">
                {fmtNum(activeSummary.avg_exposure, 2)}×
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5">
              <div className="text-[11px] text-slate-500">策略最大回撤</div>
              <div className="font-mono-num mt-1 text-lg font-bold text-slate-900">
                {fmtPct(activeSummary.mdd_strategy, 2)}
              </div>
            </div>
            <div className="rounded-xl border border-slate-200 bg-white p-3.5">
              <div className="text-[11px] text-slate-500">日超额胜率 / IR</div>
              <div className="font-mono-num mt-1 text-lg font-bold text-slate-900">
                {fmtPct(activeSummary.excess_win_rate, 0)}
                <span className="ml-1.5 text-xs font-normal text-slate-500">
                  IR {fmtNum(activeSummary.ir_ann, 2)}
                </span>
              </div>
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <h2 className="mb-2 text-sm font-semibold text-slate-900">
              净值曲线与逐日超额收益（{data.window?.start_date} ~ {data.window?.end_date}）
            </h2>
            <EChart option={navChartOption} height={320} />
          </div>

          <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-900">
                20 个官方成分品种覆盖审计与超额归因
              </h2>
              <select
                value={sortBy}
                onChange={(e) => setSortBy(e.target.value as 'weight' | 'excess')}
                className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-xs"
              >
                <option value="weight">按官方权重排序</option>
                <option value="excess">按超额贡献排序</option>
              </select>
            </div>
            <div className="overflow-x-auto">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 text-slate-500">
                  <tr>
                    <th className="py-2 pr-3">品种 (代码)</th>
                    <th className="py-2 pr-3 text-right">官方权重</th>
                    <th className="py-2 pr-3 text-right">已消化研报</th>
                    <th className="py-2 pr-3 text-right">最新 EMA20</th>
                    <th className="py-2 pr-3 text-right">最新 Gate</th>
                    <th className="py-2 pr-3 text-right">均值 Gate</th>
                    <th className="py-2 text-right">超额贡献 (bp)</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {constituents.map((c) => {
                    const bps = getContribBps(c);
                    return (
                      <tr key={c.symbol} className="hover:bg-slate-50">
                        <td className="py-2 pr-3 font-medium text-slate-900">
                          {c.product}{' '}
                          <span className="font-mono-num text-[11px] text-slate-400">{c.symbol}</span>
                        </td>
                        <td className="font-mono-num py-2 pr-3 text-right">{fmtPct(c.weight, 2)}</td>
                        <td className="font-mono-num py-2 pr-3 text-right text-slate-600">
                          {fmtInt(c.reports_done)}
                        </td>
                        <td className="font-mono-num py-2 pr-3 text-right">
                          {fmtSigned(c.latest_ema20 ?? undefined, 3)}
                        </td>
                        <td className="font-mono-num py-2 pr-3 text-right">{fmtNum(c.latest_gate_long, 2)}×</td>
                        <td className="font-mono-num py-2 pr-3 text-right">{fmtNum(c.avg_gate_long, 2)}×</td>
                        <td
                          className={`font-mono-num py-2 text-right font-semibold ${
                            bps >= 0 ? 'text-rose-600' : 'text-emerald-600'
                          }`}
                        >
                          {fmtSigned(bps, 1)}
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
