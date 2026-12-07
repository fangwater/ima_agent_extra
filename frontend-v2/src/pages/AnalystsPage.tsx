import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import { Award, Building2, FileText, Search, User } from 'lucide-react';
import { analystDb } from '../api/client';
import { EChart } from '../components/EChart';
import type { LightboxTarget } from '../components/PdfLightbox';
import { fmtInt, horizonLabel, stanceMeta } from '../lib/format';

interface AnalystsPageProps {
  products: string[];
  onOpenLightbox: (target: LightboxTarget) => void;
}

export function AnalystsPage({ products, onOpenLightbox }: AnalystsPageProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [mode, setMode] = useState<'analysts' | 'institutions'>(
    searchParams.get('analyst') ? 'analysts' : 'analysts',
  );
  const [query, setQuery] = useState('');
  const [productFilter, setProductFilter] = useState('');
  const [selectedInst, setSelectedInst] = useState(searchParams.get('institution') || '');
  const [selectedAnalyst, setSelectedAnalyst] = useState(searchParams.get('analyst') || '');

  const instQuery = useQuery({
    queryKey: ['institutions', query, productFilter],
    queryFn: () =>
      analystDb.listInstitutions({
        query,
        product: productFilter,
        limit: 120,
      }),
    enabled: mode === 'institutions',
    staleTime: 60_000,
  });

  const analystsQuery = useQuery({
    queryKey: ['analysts', query, productFilter],
    queryFn: () =>
      analystDb.listAnalysts({
        query,
        product: productFilter,
        limit: 120,
      }),
    enabled: mode === 'analysts',
    staleTime: 60_000,
  });

  // Auto-select top analyst/institution if none selected
  const effectiveSelection = useMemo(() => {
    if (selectedInst || selectedAnalyst) {
      return { institution: selectedInst, analystName: selectedAnalyst };
    }
    if (mode === 'analysts' && analystsQuery.data?.analysts.length) {
      const first = analystsQuery.data.analysts[0];
      return { institution: first.institution, analystName: first.analystName };
    }
    if (mode === 'institutions' && instQuery.data?.institutions.length) {
      const first = instQuery.data.institutions[0];
      return { institution: first.institution, analystName: '' };
    }
    return { institution: '', analystName: '' };
  }, [selectedInst, selectedAnalyst, mode, analystsQuery.data, instQuery.data]);

  const profileQuery = useQuery({
    queryKey: [
      'analyst-profile',
      effectiveSelection.institution,
      effectiveSelection.analystName,
      productFilter,
    ],
    queryFn: () =>
      analystDb.getAnalystProfile({
        institution: effectiveSelection.institution,
        analystName: effectiveSelection.analystName,
        product: productFilter,
        recentReportsLimit: 30,
        recentViewsLimit: 60,
      }),
    enabled: Boolean(effectiveSelection.institution || effectiveSelection.analystName),
    staleTime: 60_000,
  });

  const profile = profileQuery.data;

  const productChartOption = useMemo(() => {
    const items = (profile?.productBreakdown || []).slice(0, 12);
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      grid: { left: 72, right: 20, top: 12, bottom: 24 },
      xAxis: { type: 'value', axisLabel: { fontSize: 10, color: '#64748b' } },
      yAxis: {
        type: 'category',
        inverse: true,
        data: items.map((i) => i.product),
        axisLabel: { fontSize: 11, color: '#334155' },
      },
      series: [
        {
          name: '研报数',
          type: 'bar',
          barMaxWidth: 16,
          data: items.map((i) => Number(i.reportCount)),
          itemStyle: { color: '#1e293b', borderRadius: [0, 4, 4, 0] },
        },
      ],
    };
  }, [profile]);

  const stanceChartOption = useMemo(() => {
    const items = profile?.stanceBreakdown || [];
    const colorMap: Record<string, string> = {
      bullish: '#15803d',
      bearish: '#b91c1c',
      range: '#a16207',
      neutral: '#6b7280',
      two_sided: '#6d28d9',
      mixed: '#6d28d9',
      descriptive_only: '#0369a1',
      none: '#6b7280',
      unknown: '#9ca3af',
    };
    return {
      tooltip: { trigger: 'item' },
      series: [
        {
          type: 'pie',
          radius: ['42%', '74%'],
          label: { fontSize: 11, formatter: '{b}: {d}%' },
          data: items.map((s) => ({
            name: stanceMeta(s.implication).label,
            value: Number(s.count),
            itemStyle: { color: colorMap[s.implication.toLowerCase()] || '#64748b' },
          })),
        },
      ],
    };
  }, [profile]);

  const selectEntry = (institution: string, analystName: string) => {
    setSelectedInst(institution);
    setSelectedAnalyst(analystName);
    const next = new URLSearchParams();
    if (institution) next.set('institution', institution);
    if (analystName) next.set('analyst', analystName);
    setSearchParams(next, { replace: true });
  };

  return (
    <div className="flex h-[calc(100vh-55px)] overflow-hidden bg-[#f8f8f6]">
      {/* Left Directory Rail */}
      <aside className="flex w-80 shrink-0 flex-col border-r border-[#dfe3e8] bg-white">
        <div className="space-y-2.5 border-b border-[#dfe3e8] p-3">
          <div className="grid grid-cols-2 rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5 text-xs">
            <button
              type="button"
              onClick={() => setMode('analysts')}
              className={`inline-flex items-center justify-center gap-1 rounded-[3px] border py-1.5 font-semibold ${
                mode === 'analysts' ? 'border-[#c4cbd4] bg-white text-[#111827]' : 'border-transparent text-[#4b5563]'
              }`}
            >
              <User className="h-3.5 w-3.5" /> 分析师 (
              {fmtInt(analystsQuery.data?.totalCount)})
            </button>
            <button
              type="button"
              onClick={() => setMode('institutions')}
              className={`inline-flex items-center justify-center gap-1 rounded-[3px] border py-1.5 font-semibold ${
                mode === 'institutions' ? 'border-[#c4cbd4] bg-white text-[#111827]' : 'border-transparent text-[#4b5563]'
              }`}
            >
              <Building2 className="h-3.5 w-3.5" /> 机构 (
              {fmtInt(instQuery.data?.totalCount)})
            </button>
          </div>

          <div className="relative">
            <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-slate-400" />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder={mode === 'analysts' ? '搜索分析师姓名 / 机构 / 资格证号…' : '搜索期货机构名称…'}
              className="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pr-2.5 pl-8 text-xs outline-none focus:border-slate-400 focus:bg-white"
            />
          </div>

          <select
            value={productFilter}
            onChange={(e) => setProductFilter(e.target.value)}
            className="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-700 outline-none focus:border-slate-400"
          >
            <option value="">按覆盖品种筛选（全部）</option>
            {products.map((p) => (
              <option key={p} value={p}>
                {p}
              </option>
            ))}
          </select>
        </div>

        <div className="flex-1 overflow-y-auto p-1.5">
          {mode === 'analysts'
            ? (analystsQuery.data?.analysts || []).map((a) => {
                const isSel =
                  a.institution === effectiveSelection.institution &&
                  a.analystName === effectiveSelection.analystName;
                return (
                  <button
                    key={`${a.institution}::${a.analystName}`}
                    type="button"
                    onClick={() => selectEntry(a.institution, a.analystName)}
                    className={`mb-1 w-full rounded-lg border px-3 py-2 text-left transition ${
                      isSel
                        ? 'border-slate-900 bg-slate-900 text-white'
                        : 'border-transparent hover:bg-slate-100'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-semibold">{a.analystName}</span>
                      <span className={`font-mono-num text-[11px] ${isSel ? 'text-slate-300' : 'text-slate-500'}`}>
                        {fmtInt(a.reportCount)} 篇
                      </span>
                    </div>
                    <div className={`mt-0.5 flex items-center justify-between text-[11px] ${isSel ? 'text-slate-300' : 'text-slate-500'}`}>
                      <span className="truncate">{a.institution}</span>
                      {a.analystCert && (
                        <span className="font-mono-num ml-1 shrink-0 text-[10px] opacity-80">
                          {a.analystCert}
                        </span>
                      )}
                    </div>
                    {a.topProducts.length > 0 && (
                      <div className="mt-1.5 flex flex-wrap gap-1">
                        {a.topProducts.slice(0, 4).map((p) => (
                          <span
                            key={p}
                            className={`rounded px-1.5 py-0.5 text-[10px] ${
                              isSel ? 'bg-white/15 text-white' : 'bg-slate-200/70 text-slate-600'
                            }`}
                          >
                            {p}
                          </span>
                        ))}
                      </div>
                    )}
                  </button>
                );
              })
            : (instQuery.data?.institutions || []).map((inst) => {
                const isSel =
                  inst.institution === effectiveSelection.institution &&
                  !effectiveSelection.analystName;
                return (
                  <button
                    key={inst.institution}
                    type="button"
                    onClick={() => selectEntry(inst.institution, '')}
                    className={`mb-1 w-full rounded-lg border px-3 py-2 text-left transition ${
                      isSel
                        ? 'border-slate-900 bg-slate-900 text-white'
                        : 'border-transparent hover:bg-slate-100'
                    }`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="truncate text-xs font-semibold">{inst.institution}</span>
                      <span className={`font-mono-num text-[11px] ${isSel ? 'text-slate-300' : 'text-slate-500'}`}>
                        {fmtInt(inst.reportCount)} 篇
                      </span>
                    </div>
                    <div className={`font-mono-num mt-0.5 flex justify-between text-[11px] ${isSel ? 'text-slate-300' : 'text-slate-500'}`}>
                      <span>{fmtInt(inst.analystCount)} 位分析师</span>
                      <span>{fmtInt(inst.totalViews)} 观点</span>
                    </div>
                  </button>
                );
              })}
        </div>
      </aside>

      {/* Right Analyst/Institution Profile */}
      <section className="flex-1 space-y-4 overflow-y-auto p-5">
        {profile?.summary ? (
          <>
            <div className="paper-hero p-5">
              <div className="flex flex-wrap items-start justify-between gap-4">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <h2 className="font-serif-paper m-0 text-[19px] font-bold text-[#111827]">
                      {effectiveSelection.analystName || effectiveSelection.institution}
                    </h2>
                    {effectiveSelection.analystName && effectiveSelection.institution && (
                      <button
                        type="button"
                        onClick={() => selectEntry(effectiveSelection.institution, '')}
                        className="rounded-md bg-slate-100 px-2 py-0.5 text-xs font-medium text-slate-700 hover:bg-slate-200"
                      >
                        {effectiveSelection.institution}
                      </button>
                    )}
                    {profile.summary.analystCert && (
                      <span className="font-mono-num inline-flex items-center gap-1 rounded-md border border-indigo-200 bg-indigo-50 px-2 py-0.5 text-xs text-indigo-800">
                        <Award className="h-3 w-3" /> 资格证: {profile.summary.analystCert}
                      </span>
                    )}
                  </div>
                  <p className="font-mono-num mt-1 text-xs text-slate-500">
                    研报时间跨度：{profile.summary.firstReportDate || '—'} ~{' '}
                    {profile.summary.latestReportDate || '—'}
                  </p>
                </div>

                <div className="flex gap-3">
                  <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-2 text-right">
                    <div className="text-[11px] text-slate-500">累计研报</div>
                    <div className="font-mono-num text-base font-bold text-slate-900">
                      {fmtInt(profile.summary.reportCount)}
                    </div>
                  </div>
                  <div className="rounded-lg border border-slate-200 bg-slate-50 px-4 py-2 text-right">
                    <div className="text-[11px] text-slate-500">结构化观点</div>
                    <div className="font-mono-num text-base font-bold text-slate-900">
                      {fmtInt(profile.summary.totalViews)}
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
                <h3 className="mb-2 text-xs font-semibold text-slate-800">覆盖品种分布（按研报篇数）</h3>
                <EChart option={productChartOption} height={240} />
              </div>
              <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
                <h3 className="mb-2 text-xs font-semibold text-slate-800">近期观点多空立场结构</h3>
                <EChart option={stanceChartOption} height={240} />
              </div>
            </div>

            {/* Recent Views Stream */}
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <h3 className="mb-3 text-sm font-semibold text-slate-900">
                最新结构化观点流（{profile.recentViews.length} 条）
              </h3>
              <div className="space-y-2">
                {profile.recentViews.slice(0, 30).map((v) => {
                  const sm = stanceMeta(v.priceImplication || v.direction);
                  return (
                    <div
                      key={`${v.runId}-${v.itemId}`}
                      className="rounded-lg border border-slate-100 bg-slate-50/60 p-3 hover:border-slate-300 hover:bg-white"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono-num text-[11px] text-slate-500">
                            {v.reportDate}
                          </span>
                          {(v.itemProduct || v.targetProduct) && (
                            <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] font-medium text-white">
                              {v.itemProduct || v.targetProduct}
                            </span>
                          )}
                          <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${sm.badgeClass}`}>
                            {sm.label}
                          </span>
                          {(v.horizonGroup || v.horizonBucket) && (
                            <span className="rounded bg-slate-200/70 px-1.5 py-0.5 text-[10px] text-slate-600">
                              {horizonLabel(v)}
                            </span>
                          )}
                        </div>
                        <div className="flex items-center gap-1.5">
                          <button
                            type="button"
                            onClick={() =>
                              onOpenLightbox({
                                sha: v.pdfSha256,
                                title: v.title,
                                page: v.pageNumber || 1,
                                pageCount: 200,
                                bboxes: v.evidence?.bboxes,
                                quote: v.quote,
                              })
                            }
                            className="inline-flex items-center gap-1 rounded border border-slate-200 bg-white px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-100"
                          >
                            <FileText className="h-3 w-3" /> P{v.pageNumber}
                          </button>
                          <Link
                            to={`/reports?sha=${v.pdfSha256}`}
                            className="text-[11px] font-medium text-indigo-600 hover:underline"
                          >
                            研报详情 ↗
                          </Link>
                        </div>
                      </div>
                      <p className="mt-1.5 text-xs font-medium text-slate-900">
                        {v.statement || v.templateStatement}
                      </p>
                      {v.quote && (
                        <p className="mt-1 line-clamp-2 text-[11px] text-slate-500">“{v.quote}”</p>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Recent Reports Table */}
            <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-xs">
              <h3 className="mb-3 text-sm font-semibold text-slate-900">
                近期研报列表（{profile.recentReports.length} 篇）
              </h3>
              <div className="overflow-x-auto">
                <table className="w-full text-left text-xs">
                  <thead className="border-b border-slate-200 text-slate-500">
                    <tr>
                      <th className="py-2 pr-3">发布日</th>
                      <th className="py-2 pr-3">标题</th>
                      <th className="py-2 pr-3">品种</th>
                      <th className="py-2 pr-3 text-right">观点</th>
                      <th className="py-2 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-slate-100">
                    {profile.recentReports.map((r) => (
                      <tr key={r.pdfSha256} className="hover:bg-slate-50">
                        <td className="font-mono-num py-2 pr-3 whitespace-nowrap text-slate-500">
                          {r.reportDate}
                        </td>
                        <td className="max-w-md truncate py-2 pr-3 font-medium text-slate-900">
                          {r.title}
                        </td>
                        <td className="py-2 pr-3">
                          <div className="flex flex-wrap gap-1">
                            {r.products.slice(0, 3).map((p) => (
                              <span key={p} className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                                {p}
                              </span>
                            ))}
                          </div>
                        </td>
                        <td className="font-mono-num py-2 pr-3 text-right text-slate-700">
                          {r.counts?.viewsTotal ?? 0}
                        </td>
                        <td className="py-2 text-right">
                          <Link
                            to={`/reports?sha=${r.pdfSha256}`}
                            className="font-medium text-indigo-600 hover:underline"
                          >
                            精读
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          </>
        ) : (
          <div className="flex h-full items-center justify-center text-sm text-slate-400">
            {profileQuery.isFetching ? '加载画像中…' : '从左侧选择一位分析师或期货机构查看完整画像'}
          </div>
        )}
      </section>
    </div>
  );
}
