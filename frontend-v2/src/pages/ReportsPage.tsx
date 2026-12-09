import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useSearchParams } from 'react-router-dom';
import {
  ChevronLeft,
  ChevronRight,
  Database,
  ExternalLink,
  FileText,
  Filter,
  MessageSquareText,
  Search,
} from 'lucide-react';
import { analystDb, mediaPdfUrl } from '../api/client';
import type { LightboxTarget } from '../components/PdfLightbox';
import { fmtInt, horizonLabel, viewPriceMeta, reviewLabels, convictionLabels, actionLabels } from '../lib/format';

interface ReportsPageProps {
  products: string[];
  publishers: string[];
  onOpenLightbox: (target: LightboxTarget) => void;
}

const viewSubjects = [
  '铜矿', '铜精矿', '精铜', '精铜杆', '废铜', '粗铜', '铜现货', '伦铜', '美铜', '铜产业链',
  '锗', '有色金属', '基本金属', 'macro_or_sector', '其他',
];

export function ReportsPage({ products, publishers, onOpenLightbox }: ReportsPageProps) {
  const [searchParams, setSearchParams] = useSearchParams();
  const [subMode, setSubMode] = useState<'reports' | 'views' | 'facts'>('reports');

  const [query, setQuery] = useState('');
  const [product, setProduct] = useState('');
  const [institution, setInstitution] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [asOfPit, setAsOfPit] = useState('');
  const [sort, setSort] = useState('date_desc');
  const [hasViews, setHasViews] = useState(false);
  const [hasFacts, setHasFacts] = useState(false);
  const [viewStatus, setViewStatus] = useState('');
  const [conviction, setConviction] = useState('');
  const [action, setAction] = useState('');
  const [implication, setImplication] = useState('');
  const [horizonGroup, setHorizonGroup] = useState('');
  const [timeRole, setTimeRole] = useState('');
  const [timeGranularity, setTimeGranularity] = useState('');
  const [pageIdx, setPageIdx] = useState(0);
  const pageSize = 40;

  const [selectedSha, setSelectedSha] = useState(searchParams.get('sha') || '');
  const [detailTab, setDetailTab] = useState<'views' | 'facts' | 'skipped'>('views');
  const [detailStatus, setDetailStatus] = useState('');

  function switchMode(mode: typeof subMode) {
    setSubMode(mode);
    setPageIdx(0);
    if (mode !== 'views' && product && !products.includes(product)) setProduct('');
  }

  const reportsQuery = useQuery({
    queryKey: [
      'reports-list',
      query,
      product,
      institution,
      dateFrom,
      dateTo,
      asOfPit,
      sort,
      hasViews,
      hasFacts,
      pageIdx,
    ],
    queryFn: () =>
      analystDb.listReports({
        query,
        product,
        institution,
        dateFrom,
        dateTo,
        asOfAvailableAt: asOfPit,
        sort,
        hasViews,
        hasFacts,
        limit: pageSize,
        offset: pageIdx * pageSize,
      }),
    enabled: subMode === 'reports',
    staleTime: 30_000,
  });

  const activeSha = useMemo(() => {
    if (selectedSha) return selectedSha;
    const first = reportsQuery.data?.reports[0];
    return first ? first.pdfSha256 : '';
  }, [selectedSha, reportsQuery.data]);

  const detailQuery = useQuery({
    queryKey: ['report-detail', activeSha],
    queryFn: () => analystDb.getReportDetail({ pdfSha256: activeSha }),
    enabled: subMode === 'reports' && Boolean(activeSha),
    staleTime: 60_000,
  });

  const viewsQuery = useQuery({
    queryKey: ['query-views', query, product, institution, implication, viewStatus, conviction, action, horizonGroup, timeRole, timeGranularity, dateFrom, dateTo, asOfPit, pageIdx],
    queryFn: () =>
      analystDb.queryViews({
        query,
        product,
        institution,
        priceImplication: implication,
        reviewStatus: viewStatus, conviction, strategyAction: action,
        horizonGroup,
        timeReferenceRole: timeRole,
        timeGranularity,
        dateFrom,
        dateTo,
        asOfAvailableAt: asOfPit,
        limit: pageSize,
        offset: pageIdx * pageSize,
      }),
    enabled: subMode === 'views',
    staleTime: 30_000,
  });

  const factsQuery = useQuery({
    queryKey: ['query-facts', query, product, institution, dateFrom, dateTo, asOfPit, pageIdx],
    queryFn: () =>
      analystDb.queryFacts({
        query,
        canonicalProduct: product,
        institution,
        dateFrom,
        dateTo,
        asOfAvailableAt: asOfPit,
        limit: pageSize,
        offset: pageIdx * pageSize,
      }),
    enabled: subMode === 'facts',
    staleTime: 30_000,
  });

  const detail = detailQuery.data;
  const filteredViews = useMemo(() => {
    const list = detail?.views || [];
    if (!detailStatus) return list;
    return list.filter((v) => v.reviewStatus === detailStatus);
  }, [detail, detailStatus]);

  const filteredFacts = useMemo(() => {
    const list = detail?.facts || [];
    if (!detailStatus) return list;
    return list.filter((f) => f.reviewStatus === detailStatus);
  }, [detail, detailStatus]);

  const pickReport = (sha: string) => {
    setSelectedSha(sha);
    setDetailTab('views');
    setSearchParams({ sha }, { replace: true });
  };

  return (
    <div className="flex h-[calc(100vh-55px)] flex-col bg-[#f8f8f6]">
      {/* Unified Filter Bar */}
      <div className="flex flex-wrap items-center gap-2 border-b border-[#dfe3e8] bg-[#fcfcfb] px-4 py-2 text-xs">
        <div className="inline-flex rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5">
          <button
            type="button"
            onClick={() => switchMode('reports')}
            className={`inline-flex items-center gap-1 rounded-[3px] border px-2.5 py-1 font-semibold ${
              subMode === 'reports' ? 'border-[#c4cbd4] bg-white text-[#111827]' : 'border-transparent text-[#4b5563]'
            }`}
          >
            <FileText className="h-3.5 w-3.5" /> 逐篇研报
          </button>
          <button
            type="button"
            onClick={() => switchMode('views')}
            className={`inline-flex items-center gap-1 rounded-[3px] border px-2.5 py-1 font-semibold ${
              subMode === 'views' ? 'border-[#c4cbd4] bg-white text-[#111827]' : 'border-transparent text-[#4b5563]'
            }`}
          >
            <MessageSquareText className="h-3.5 w-3.5" /> 观点检索
          </button>
          <button
            type="button"
            onClick={() => switchMode('facts')}
            className={`inline-flex items-center gap-1 rounded-[3px] border px-2.5 py-1 font-semibold ${
              subMode === 'facts' ? 'border-[#c4cbd4] bg-white text-[#111827]' : 'border-transparent text-[#4b5563]'
            }`}
          >
            <Database className="h-3.5 w-3.5" /> 事实检索
          </button>
        </div>

        <div className="relative min-w-48 flex-1">
          <Search className="pointer-events-none absolute top-2 left-2.5 h-3.5 w-3.5 text-slate-400" />
          <input
            type="search"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setPageIdx(0);
            }}
            placeholder="搜索标题、观点陈述、原文引文或指标…"
            className="w-full rounded-lg border border-slate-200 bg-slate-50 py-1.5 pr-2.5 pl-8 outline-none focus:border-slate-400 focus:bg-white"
          />
        </div>

        <select
          aria-label={subMode === 'views' ? '观点对象' : '品种'}
          value={product}
          onChange={(e) => {
            setProduct(e.target.value);
            setPageIdx(0);
          }}
          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-slate-700"
        >
          <option value="">{subMode === 'views' ? '全部观点对象' : '全部品种'}</option>
          {(subMode === 'views' ? [...new Set([...products, ...viewSubjects])] : products).map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>

        <select
          value={institution}
          onChange={(e) => {
            setInstitution(e.target.value);
            setPageIdx(0);
          }}
          className="max-w-40 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-slate-700"
        >
          <option value="">全部机构</option>
          {publishers.slice(0, 120).map((pub) => (
            <option key={pub} value={pub}>
              {pub}
            </option>
          ))}
        </select>

        <input
          type="date"
          value={dateFrom}
          onChange={(e) => {
            setDateFrom(e.target.value);
            setPageIdx(0);
          }}
          title="起始发布日"
          className="font-mono-num rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-700"
        />
        <span className="text-slate-400">~</span>
        <input
          type="date"
          value={dateTo}
          onChange={(e) => {
            setDateTo(e.target.value);
            setPageIdx(0);
          }}
          title="截止发布日"
          className="font-mono-num rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-700"
        />

        {subMode === 'views' && (
          <select
            value={implication}
            onChange={(e) => {
              setImplication(e.target.value);
              setPageIdx(0);
            }}
            className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-slate-700"
          >
            <option value="">全部立场</option>
            <option value="bullish">偏多 (bullish)</option>
            <option value="bearish">偏空 (bearish)</option>
            <option value="range">震荡 (range)</option>
            <option value="neutral">中性 (neutral)</option>
            <option value="two_sided">分歧 (two_sided)</option>
            <option value="unknown">方向未明 (unknown)</option>
          </select>
        )}

        {subMode === 'views' && (
          <>
            <select aria-label="核验状态" value={viewStatus}
              onChange={(e) => { setViewStatus(e.target.value); setPageIdx(0); }}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              <option value="">全部核验状态</option>
              {Object.entries(reviewLabels).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <select aria-label="确信程度" value={conviction}
              onChange={(e) => { setConviction(e.target.value); setPageIdx(0); }}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              <option value="">全部确信程度</option>
              {Object.entries(convictionLabels).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <select aria-label="操作建议" value={action}
              onChange={(e) => { setAction(e.target.value); setPageIdx(0); }}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5">
              <option value="">全部操作建议</option>
              {Object.entries(actionLabels).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <select
              aria-label="观点期限"
              value={horizonGroup}
              onChange={(e) => { setHorizonGroup(e.target.value); setPageIdx(0); }}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-slate-700"
            >
              <option value="">全部期限</option>
              <option value="short_term">短期</option>
              <option value="medium_term">中期</option>
              <option value="long_term">长期</option>
              <option value="unspecified">展望期限未明</option>
            </select>
            <select
              aria-label="时间含义"
              value={timeRole}
              onChange={(e) => { setTimeRole(e.target.value); setPageIdx(0); }}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-slate-700"
            >
              <option value="">全部时间含义</option>
              <option value="outlook">展望</option>
              <option value="lookback">回顾</option>
              <option value="unspecified">时间含义待核</option>
            </select>
            <select
              aria-label="时间粒度"
              value={timeGranularity}
              onChange={(e) => { setTimeGranularity(e.target.value); setPageIdx(0); }}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-slate-700"
            >
              <option value="">全部时间粒度</option>
              <option value="day">日</option>
              <option value="week">周</option>
              <option value="month">月</option>
              <option value="quarter">季度</option>
              <option value="unspecified">粒度未明</option>
            </select>
          </>
        )}

        {subMode === 'reports' && (
          <>
            <select
              value={sort}
              onChange={(e) => {
                setSort(e.target.value);
                setPageIdx(0);
              }}
              className="rounded-lg border border-slate-200 bg-white px-2 py-1.5 text-slate-700"
            >
              <option value="date_desc">最新日期</option>
              <option value="views_desc">观点最多</option>
              <option value="facts_desc">事实最多</option>
              <option value="available_desc">最新入库时间</option>
            </select>
            <label className="inline-flex cursor-pointer items-center gap-1 text-slate-600">
              <input
                type="checkbox"
                checked={hasViews}
                onChange={(e) => {
                  setHasViews(e.target.checked);
                  setPageIdx(0);
                }}
              />
              含观点
            </label>
            <label className="inline-flex cursor-pointer items-center gap-1 text-slate-600">
              <input
                type="checkbox"
                checked={hasFacts}
                onChange={(e) => {
                  setHasFacts(e.target.checked);
                  setPageIdx(0);
                }}
              />
              含事实
            </label>
          </>
        )}

        <input
          type="text"
          value={asOfPit}
          onChange={(e) => {
            setAsOfPit(e.target.value);
            setPageIdx(0);
          }}
          placeholder="PIT截止 (ISO8601)"
          title="严格 Point-in-Time 过滤：source_available_at <= as_of"
          className="font-mono-num w-36 rounded-lg border border-slate-200 bg-slate-50 px-2 py-1 text-[11px] text-slate-700"
        />
      </div>

      {/* Mode 1: Split Reports Reader */}
      {subMode === 'reports' ? (
        <div className="flex min-h-0 flex-1 overflow-hidden">
          <aside className="flex w-88 shrink-0 flex-col border-r border-slate-200 bg-white">
            <div className="flex items-center justify-between border-b border-slate-200 px-3 py-2 text-xs text-slate-500">
              <span>
                共 <strong className="font-mono-num text-slate-900">{fmtInt(reportsQuery.data?.totalCount)}</strong> 篇
              </span>
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  disabled={pageIdx === 0}
                  onClick={() => setPageIdx((p) => Math.max(0, p - 1))}
                  className="rounded border border-slate-200 p-1 hover:bg-slate-100 disabled:opacity-40"
                >
                  <ChevronLeft className="h-3.5 w-3.5" />
                </button>
                <span className="font-mono-num px-1">P{pageIdx + 1}</span>
                <button
                  type="button"
                  disabled={!reportsQuery.data?.hasMore}
                  onClick={() => setPageIdx((p) => p + 1)}
                  className="rounded border border-slate-200 p-1 hover:bg-slate-100 disabled:opacity-40"
                >
                  <ChevronRight className="h-3.5 w-3.5" />
                </button>
              </div>
            </div>

            <div className="flex-1 overflow-y-auto p-1.5">
              {(reportsQuery.data?.reports || []).map((r) => {
                const isSel = r.pdfSha256 === activeSha;
                return (
                  <button
                    key={r.pdfSha256}
                    type="button"
                    onClick={() => pickReport(r.pdfSha256)}
                    className={`mb-1 w-full rounded-lg border px-3 py-2.5 text-left transition ${
                      isSel
                        ? 'border-slate-900 bg-slate-900 text-white'
                        : 'border-transparent hover:bg-slate-100'
                    }`}
                  >
                    <div className="line-clamp-2 text-xs font-semibold">{r.title}</div>
                    <div className={`mt-1 flex items-center justify-between text-[11px] ${isSel ? 'text-slate-300' : 'text-slate-500'}`}>
                      <span className="truncate">{r.authorDisplay || r.institution || r.publishers[0] || '未知'}</span>
                      <span className="font-mono-num shrink-0">{r.reportDate}</span>
                    </div>
                    <div className="mt-1.5 flex flex-wrap items-center gap-1">
                      <span className={`font-mono-num rounded px-1.5 py-0.5 text-[10px] ${isSel ? 'bg-white/15 text-white' : 'bg-indigo-50 text-indigo-700'}`}>
                        观点 {r.counts?.viewsTotal ?? 0}
                      </span>
                      {!r.viewsOnly && (
                        <span className={`font-mono-num rounded px-1.5 py-0.5 text-[10px] ${isSel ? 'bg-white/15 text-white' : 'bg-emerald-50 text-emerald-700'}`}>
                          事实 {r.counts?.factsTotal ?? 0}
                        </span>
                      )}
                      {r.viewsOnly && (
                        <span className={`rounded px-1.5 py-0.5 text-[10px] ${isSel ? 'bg-white/10 text-slate-300' : 'bg-slate-100 text-slate-500'}`}>
                          纯观点
                        </span>
                      )}
                      {r.products.slice(0, 2).map((p) => (
                        <span
                          key={p}
                          className={`rounded px-1.5 py-0.5 text-[10px] ${isSel ? 'bg-white/15 text-white' : 'bg-slate-100 text-slate-600'}`}
                        >
                          {p}
                        </span>
                      ))}
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>

          {/* Right Detail Reader */}
          <section className="flex-1 overflow-y-auto p-5">
            {detail?.report ? (
              <div className="mx-auto max-w-4xl space-y-4">
                <div className="paper-hero p-5">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-1.5">
                        {detail.report.products.map((p) => (
                          <span key={p} className="rounded-[3px] bg-[#1f2937] px-2 py-0.5 text-[11px] font-semibold text-white">
                            {p}
                          </span>
                        ))}
                        {detail.report.viewsOnly && (
                          <span className="rounded-[3px] border border-[#fde68a] bg-[#fefce8] px-2 py-0.5 text-[11px] font-semibold text-[#a16207]">
                            纯观点模式 (views-only · 无事实表抽取)
                          </span>
                        )}
                      </div>
                      <h2 className="font-serif-paper mt-2 text-[17px] font-bold text-[#111827]">{detail.report.title}</h2>
                      <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-slate-500">
                        <Link
                          to={`/analysts?institution=${encodeURIComponent(detail.report.institution)}&analyst=${encodeURIComponent(detail.report.analystName)}`}
                          className="font-semibold text-indigo-700 hover:underline"
                        >
                          {detail.report.authorDisplay || detail.report.institution || '未知机构'}
                        </Link>
                        {detail.report.analystCert && (
                          <span className="font-mono-num">证号 {detail.report.analystCert}</span>
                        )}
                        <span className="font-mono-num">发布 {detail.report.reportDate}</span>
                        <span className="font-mono-num">{detail.report.pageCount} 页</span>
                        <span className="font-mono-num">{detail.report.model}</span>
                      </div>
                    </div>

                    <div className="flex shrink-0 items-center gap-2">
                      <button
                        type="button"
                        onClick={() =>
                          onOpenLightbox({
                            sha: detail.report!.pdfSha256,
                            title: detail.report!.title,
                            page: 1,
                            pageCount: detail.report!.pageCount || 1,
                          })
                        }
                        className="rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
                      >
                        整页原图
                      </button>
                      <a
                        href={mediaPdfUrl(detail.report.pdfSha256)}
                        target="_blank"
                        rel="noopener noreferrer"
                        className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
                      >
                        原 PDF <ExternalLink className="h-3.5 w-3.5" />
                      </a>
                    </div>
                  </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="inline-flex rounded-lg border border-slate-200 bg-white p-0.5 text-xs">
                    <button
                      type="button"
                      onClick={() => setDetailTab('views')}
                      className={`rounded-md px-3 py-1.5 font-medium ${
                        detailTab === 'views' ? 'bg-slate-900 text-white' : 'text-slate-600'
                      }`}
                    >
                      主观观点 ({detail.views.length})
                    </button>
                    {(!detail.report.viewsOnly || detail.facts.length > 0) && (
                      <button
                        type="button"
                        onClick={() => setDetailTab('facts')}
                        className={`rounded-md px-3 py-1.5 font-medium ${
                          detailTab === 'facts' ? 'bg-slate-900 text-white' : 'text-slate-600'
                        }`}
                      >
                        结构化事实 ({detail.facts.length})
                      </button>
                    )}
                    {detail.skippedPages.length > 0 && (
                      <button
                        type="button"
                        onClick={() => setDetailTab('skipped')}
                        className={`rounded-md px-3 py-1.5 font-medium ${
                          detailTab === 'skipped' ? 'bg-slate-900 text-white' : 'text-slate-600'
                        }`}
                      >
                        跳过页 ({detail.skippedPages.length})
                      </button>
                    )}
                  </div>

                  <div className="flex items-center gap-1.5 text-xs">
                    <Filter className="h-3.5 w-3.5 text-slate-400" />
                    <select
                      value={detailStatus}
                      onChange={(e) => setDetailStatus(e.target.value)}
                      className="rounded-lg border border-slate-200 bg-white px-2 py-1 text-slate-700"
                    >
                      <option value="">全部审核状态</option>
                      {Object.entries(reviewLabels).map(([k,v]) => <option key={k} value={k}>{v}</option>)}
                    </select>
                  </div>
                </div>

                {detailTab === 'views' && (
                  <div className="space-y-2.5">
                    {filteredViews.map((v) => {
                      const sm = viewPriceMeta(v);
                      return (
                        <div
                          key={v.itemId}
                          className="rounded-xl border border-slate-200 bg-white p-3.5 shadow-2xs"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              {(v.itemProduct || v.targetProduct) && (
                                <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-white">
                                  {v.itemProduct || v.targetProduct}
                                </span>
                              )}
                              <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${sm.badgeClass}`}>
                                {sm.label}
                              </span>
                              {v.topicSlot && (
                                <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                                  {v.topicSlot}
                                </span>
                              )}
                              {(v.horizonGroup || v.horizonBucket) && (
                                <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                                  {horizonLabel(v)}
                                </span>
                              )}
                              <span className="text-[10px] text-slate-600">确信程度 · {convictionLabels[v.effectiveConviction] || '未说明'} · {actionLabels[v.effectiveStrategyAction] || '未说明'}</span>
                              <span className="font-mono-num text-[10px] text-slate-400">
                                {reviewLabels[v.reviewStatus] || v.reviewStatus}
                              </span>
                            </div>
                            <button
                              type="button"
                              onClick={() =>
                                onOpenLightbox({
                                  sha: v.pdfSha256,
                                  title: detail.report!.title,
                                  page: v.pageNumber || 1,
                                  pageCount: detail.report!.pageCount || 1,
                                  bboxes: v.evidence?.bboxes,
                                  quote: v.quote,
                                })
                              }
                              className="inline-flex items-center gap-1 rounded border border-slate-200 bg-slate-50 px-2 py-0.5 text-[11px] font-medium text-slate-700 hover:bg-slate-100"
                            >
                              <FileText className="h-3 w-3" /> P{v.pageNumber} 红框定位
                            </button>
                          </div>
                          <p className="mt-2 text-xs font-medium leading-relaxed text-slate-900">
                            {v.statement || v.templateStatement}
                          </p>
                          {v.quote && (
                            <p className="mt-1.5 rounded bg-slate-50 px-2.5 py-1.5 text-[11.5px] leading-relaxed text-slate-600">
                              “{v.quote}”
                            </p>
                          )}
                          {v.driverTags.length > 0 && (
                            <div className="mt-2 flex flex-wrap gap-1">
                              {v.driverTags.map((t) => (
                                <span key={t} className="rounded bg-indigo-50 px-1.5 py-0.5 text-[10px] text-indigo-700">
                                  #{t}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}

                {detailTab === 'facts' && (
                  <div className="space-y-2">
                    {filteredFacts.map((f) => (
                      <div key={f.itemId} className="rounded-xl border border-slate-200 bg-white p-3.5 text-xs">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <span className="font-semibold text-slate-900">
                              {f.subject} · {f.metric}
                            </span>
                            <span className="font-mono-num rounded bg-emerald-50 px-2 py-0.5 font-bold text-emerald-800">
                              {f.rawValueText || `${f.value} ${f.unit}`}
                            </span>
                            {f.asof && <span className="font-mono-num text-slate-400">asof {f.asof}</span>}
                          </div>
                          <button
                            type="button"
                            onClick={() =>
                              onOpenLightbox({
                                sha: f.pdfSha256,
                                title: detail.report!.title,
                                page: f.pageNumber || 1,
                                pageCount: detail.report!.pageCount || 1,
                                bboxes: f.evidence?.bboxes,
                                fact: ['code_validated', 'verified'].includes(f.reviewStatus) ? { runId: f.runId, itemId: f.itemId } : undefined,
                                quote: f.quote,
                              })
                            }
                            className="rounded border border-slate-200 px-2 py-0.5 text-[11px] text-slate-600 hover:bg-slate-100"
                          >
                            P{f.pageNumber} 溯源
                          </button>
                        </div>
                        {f.quote && <p className="mt-1.5 text-[11px] text-slate-500">“{f.quote}”</p>}
                      </div>
                    ))}
                  </div>
                )}

                {detailTab === 'skipped' && (
                  <div className="rounded-xl border border-slate-200 bg-white p-4 text-xs">
                    {detail.skippedPages.map((sp) => (
                      <div key={sp.pageNumber} className="flex justify-between border-b border-slate-100 py-1.5">
                        <span className="font-mono-num">第 {sp.pageNumber} 页</span>
                        <span className="text-slate-500">{sp.reason}</span>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            ) : (
              <div className="flex h-full items-center justify-center text-sm text-slate-400">
                {detailQuery.isFetching ? '加载研报详情中…' : '从左侧选择一篇研报查看结构化观点与红框证据'}
              </div>
            )}
          </section>
        </div>
      ) : subMode === 'views' ? (
        /* Mode 2: Fine-grained Views Search */
        <div className="flex-1 overflow-y-auto p-4">
          <div className="mx-auto max-w-6xl space-y-3">
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>观点细粒度检索结果（当前页 {viewsQuery.data?.views.length ?? 0} 条，严格支持 PIT 过滤）</span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={pageIdx === 0}
                  onClick={() => setPageIdx((p) => Math.max(0, p - 1))}
                  className="rounded border border-slate-200 bg-white px-2 py-1 disabled:opacity-40"
                >
                  上一页
                </button>
                <span className="font-mono-num">第 {pageIdx + 1} 页</span>
                <button
                  type="button"
                  disabled={!viewsQuery.data?.hasMore}
                  onClick={() => setPageIdx((p) => p + 1)}
                  className="rounded border border-slate-200 bg-white px-2 py-1 disabled:opacity-40"
                >
                  下一页
                </button>
              </div>
            </div>

            {(viewsQuery.data?.views || []).map((v) => {
              const sm = viewPriceMeta(v);
              return (
                <div key={`${v.runId}-${v.itemId}`} className="rounded-xl border border-slate-200 bg-white p-3.5 text-xs shadow-2xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="font-mono-num text-slate-500">{v.reportDate}</span>
                      {(v.itemProduct || v.targetProduct) && (
                        <span className="rounded bg-slate-900 px-1.5 py-0.5 text-[10px] text-white">
                          {v.itemProduct || v.targetProduct}
                        </span>
                      )}
                      <span className={`rounded border px-1.5 py-0.5 text-[10px] font-semibold ${sm.badgeClass}`}>
                        {sm.label}
                      </span>
                      <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-600">
                        {horizonLabel(v)}
                      </span>
                      <span className="text-slate-600">{reviewLabels[v.reviewStatus] || v.reviewStatus} · 确信程度 · {convictionLabels[v.effectiveConviction] || '未说明'} · {actionLabels[v.effectiveStrategyAction] || '未说明'}</span>
                      <Link
                        to={`/analysts?institution=${encodeURIComponent(v.institution)}&analyst=${encodeURIComponent(v.analystName)}`}
                        className="font-semibold text-indigo-700 hover:underline"
                      >
                        {v.authorDisplay || v.institution}
                      </Link>
                    </div>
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
                      className="rounded border border-slate-200 px-2 py-0.5 text-[11px] text-slate-700 hover:bg-slate-100"
                    >
                      P{v.pageNumber} 证据
                    </button>
                  </div>
                  <p className="mt-1.5 font-medium text-slate-900">{v.statement || v.templateStatement}</p>
                  {v.quote && <p className="mt-1 text-[11px] text-slate-500">“{v.quote}”</p>}
                </div>
              );
            })}
          </div>
        </div>
      ) : (
        /* Mode 3: Fine-grained Facts Search */
        <div className="flex-1 overflow-y-auto p-4">
          <div className="mx-auto max-w-6xl space-y-3">
            <div className="flex items-center justify-between text-xs text-slate-500">
              <span>结构化事实检索结果（当前页 {factsQuery.data?.facts.length ?? 0} 条）</span>
              <div className="flex items-center gap-1.5">
                <button
                  type="button"
                  disabled={pageIdx === 0}
                  onClick={() => setPageIdx((p) => Math.max(0, p - 1))}
                  className="rounded border border-slate-200 bg-white px-2 py-1 disabled:opacity-40"
                >
                  上一页
                </button>
                <span className="font-mono-num">第 {pageIdx + 1} 页</span>
                <button
                  type="button"
                  disabled={!factsQuery.data?.hasMore}
                  onClick={() => setPageIdx((p) => p + 1)}
                  className="rounded border border-slate-200 bg-white px-2 py-1 disabled:opacity-40"
                >
                  下一页
                </button>
              </div>
            </div>

            <div className="overflow-x-auto rounded-xl border border-slate-200 bg-white shadow-xs">
              <table className="w-full text-left text-xs">
                <thead className="border-b border-slate-200 bg-slate-50 text-slate-600">
                  <tr>
                    <th className="px-3 py-2">日期</th>
                    <th className="px-3 py-2">品种 / 主体</th>
                    <th className="px-3 py-2">指标</th>
                    <th className="px-3 py-2 text-right">数值</th>
                    <th className="px-3 py-2">机构</th>
                    <th className="px-3 py-2 text-right">证据</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100">
                  {(factsQuery.data?.facts || []).map((f) => (
                    <tr key={`${f.runId}-${f.itemId}`} className="hover:bg-slate-50">
                      <td className="font-mono-num px-3 py-2 whitespace-nowrap text-slate-500">{f.reportDate}</td>
                      <td className="px-3 py-2 font-medium text-slate-900">
                        {f.canonicalProduct || f.subject}
                      </td>
                      <td className="px-3 py-2 text-slate-700">{f.canonicalMetric || f.metric}</td>
                      <td className="font-mono-num px-3 py-2 text-right font-semibold text-emerald-700">
                        {f.rawValueText || `${f.value} ${f.unit}`}
                      </td>
                      <td className="px-3 py-2 text-slate-600">{f.institution}</td>
                      <td className="px-3 py-2 text-right">
                        <button
                          type="button"
                          onClick={() =>
                            onOpenLightbox({
                              sha: f.pdfSha256,
                              title: `${f.subject} ${f.metric}`,
                              page: f.pageNumber || 1,
                              pageCount: 200,
                              bboxes: f.evidence?.bboxes,
                              fact: ['code_validated', 'verified'].includes(f.reviewStatus) ? { runId: f.runId, itemId: f.itemId } : undefined,
                              quote: f.quote,
                            })
                          }
                          className="text-indigo-600 hover:underline"
                        >
                          P{f.pageNumber}
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
