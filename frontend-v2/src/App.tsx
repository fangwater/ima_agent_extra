import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { NavLink, Route, Routes } from 'react-router-dom';
import { Code2 } from 'lucide-react';
import { analystDb } from './api/client';
import { ApiDocsModal } from './components/ApiDocsModal';
import { ImaModal } from './components/ImaModal';
import { PdfLightbox, type LightboxTarget } from './components/PdfLightbox';
import { AnalystsPage } from './pages/AnalystsPage';
import { MatrixPage } from './pages/MatrixPage';
import { NhciPage } from './pages/NhciPage';
import { ParquetSchemaPage } from './pages/ParquetSchemaPage';
import { ReportsPage } from './pages/ReportsPage';
import { fmtInt } from './lib/format';

export default function App() {
  const [lightbox, setLightbox] = useState<LightboxTarget | null>(null);
  const [imaOpen, setImaOpen] = useState(false);
  const [apiDocsOpen, setApiDocsOpen] = useState(false);

  const overviewQuery = useQuery({
    queryKey: ['overview'],
    queryFn: () => analystDb.getOverview({}),
    staleTime: 60_000,
  });

  const imaStatusQuery = useQuery({
    queryKey: ['ima-session-status'],
    queryFn: () => analystDb.getImaSessionStatus({}),
    staleTime: 30_000,
    refetchInterval: 60_000,
  });

  const stats = overviewQuery.data?.stats;
  const products = useMemo(
    () => (overviewQuery.data?.products || []).map((p) => p.product),
    [overviewQuery.data],
  );
  const publishers = useMemo(
    () => (overviewQuery.data?.publishers || []).map((p) => p.value),
    [overviewQuery.data],
  );

  const imaLoggedIn = Boolean(imaStatusQuery.data?.loggedIn);
  const imaSyncRunning = imaStatusQuery.data?.job?.state === 'running';

  const navClass = ({ isActive }: { isActive: boolean }) =>
    `rounded-[3px] border px-3 py-1 text-[12.5px] font-semibold transition whitespace-nowrap ${
      isActive
        ? 'border-[#c4cbd4] bg-white text-[#111827]'
        : 'border-transparent bg-transparent text-[#4b5563] hover:text-[#111827]'
    }`;

  return (
    <div className="min-h-screen bg-[#f8f8f6] text-[#111827]">
      <header className="sticky top-0 z-30 flex flex-wrap items-center justify-between gap-3 border-b-[1.5px] border-[#1f2937] bg-white px-5 py-2.5">
        <div className="flex flex-wrap items-center gap-4">
          <h1 className="font-serif-paper m-0 text-[16.5px] font-bold tracking-[0.01em] text-[#111827]">
            分析师观点数据库
          </h1>

          <nav className="inline-flex items-center gap-0.5 rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5">
            <NavLink to="/" end className={navClass}>
              品种因子 · 日历
            </NavLink>
            <NavLink to="/analysts" className={navClass}>
              分析师 & 机构库
            </NavLink>
            <NavLink to="/reports" className={navClass}>
              逐篇研报 · 检索
            </NavLink>
            <NavLink to="/parquet" className={navClass}>
              Parquet 样板
            </NavLink>
            <NavLink
              to="/nhci"
              className={({ isActive }) =>
                `rounded-[3px] border px-3 py-1 text-[12.5px] font-semibold transition whitespace-nowrap ${
                  isActive
                    ? 'border-[#1f2937] bg-white text-[#111827]'
                    : 'border-[#bfdbfe] bg-[#eff6ff] text-[#1d4ed8] hover:border-[#1f2937] hover:bg-white hover:text-[#111827]'
                }`
              }
            >
              南华指数超额 ↗
            </NavLink>
          </nav>
        </div>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            onClick={() => setImaOpen(true)}
            className={`inline-flex h-[31px] items-center gap-1.5 rounded-[4px] border px-2.5 text-xs font-semibold transition ${
              imaLoggedIn
                ? 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d] hover:border-[#15803d]'
                : 'border-[#fde68a] bg-[#fefce8] text-[#a16207] hover:border-[#a16207]'
            }`}
          >
            <span
              className={`inline-block h-[7px] w-[7px] rounded-full ${
                imaLoggedIn ? 'bg-[#15803d]' : 'bg-[#a16207]'
              }`}
            />
            {imaSyncRunning ? 'IMA 同步中…' : imaLoggedIn ? 'IMA 已登录' : 'IMA 扫码登录'}
          </button>

          <button
            type="button"
            onClick={() => setApiDocsOpen(true)}
            className="inline-flex h-[31px] items-center gap-1 rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 text-xs font-semibold text-[#4b5563] hover:border-[#1f2937] hover:bg-[#f4f5f7] hover:text-[#111827]"
          >
            <Code2 className="h-3.5 w-3.5" /> gRPC / PB
          </button>

          <div className="hidden items-center gap-1.5 xl:flex">
            <div className="rounded-[4px] border border-[#dfe3e8] bg-[#fcfcfb] px-2.5 py-0.5 text-right leading-tight">
              <span className="block text-[10px] text-[#6b7280]">研报</span>
              <strong className="font-mono-num text-[12px] text-[#111827]">
                {fmtInt(stats?.liveRuns || stats?.runs)}
              </strong>
            </div>
            <div className="rounded-[4px] border border-[#dfe3e8] bg-[#fcfcfb] px-2.5 py-0.5 text-right leading-tight">
              <span className="block text-[10px] text-[#6b7280]">分析师</span>
              <strong className="font-mono-num text-[12px] text-[#111827]">
                {fmtInt(stats?.analystsCount)}
              </strong>
            </div>
            <div className="rounded-[4px] border border-[#dfe3e8] bg-[#fcfcfb] px-2.5 py-0.5 text-right leading-tight">
              <span className="block text-[10px] text-[#6b7280]">机构</span>
              <strong className="font-mono-num text-[12px] text-[#111827]">
                {fmtInt(stats?.institutionsCount)}
              </strong>
            </div>
            <div className="rounded-[4px] border border-[#dfe3e8] bg-[#fcfcfb] px-2.5 py-0.5 text-right leading-tight">
              <span className="block text-[10px] text-[#6b7280]">观点</span>
              <strong className="font-mono-num text-[12px] text-[#111827]">
                {fmtInt(stats?.viewsTotal)}
              </strong>
            </div>
          </div>
        </div>
      </header>

      <main>
        <Routes>
          <Route
            path="/"
            element={
              <MatrixPage
                maxReportDate={stats?.maxReportDate || '2026-11-30'}
                onOpenLightbox={setLightbox}
              />
            }
          />
          <Route
            path="/analysts"
            element={<AnalystsPage products={products} onOpenLightbox={setLightbox} />}
          />
          <Route
            path="/reports"
            element={
              <ReportsPage
                products={products}
                publishers={publishers}
                onOpenLightbox={setLightbox}
              />
            }
          />
          <Route path="/nhci" element={<NhciPage />} />
          <Route path="/parquet" element={<ParquetSchemaPage />} />
        </Routes>
      </main>

      <PdfLightbox target={lightbox} onClose={() => setLightbox(null)} />
      <ImaModal open={imaOpen} onClose={() => setImaOpen(false)} />
      <ApiDocsModal open={apiDocsOpen} onClose={() => setApiDocsOpen(false)} />
    </div>
  );
}
