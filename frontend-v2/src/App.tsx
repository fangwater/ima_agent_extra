import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { NavLink, Route, Routes } from 'react-router-dom';
import {
  Activity,
  BarChart3,
  BookOpen,
  Code2,
  QrCode,
  Users,
} from 'lucide-react';
import { analystDb } from './api/client';
import { ApiDocsModal } from './components/ApiDocsModal';
import { ImaModal } from './components/ImaModal';
import { PdfLightbox, type LightboxTarget } from './components/PdfLightbox';
import { AnalystsPage } from './pages/AnalystsPage';
import { MatrixPage } from './pages/MatrixPage';
import { NhciPage } from './pages/NhciPage';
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

  const stats = overviewQuery.data?.stats;
  const products = useMemo(
    () => (overviewQuery.data?.products || []).map((p) => p.product),
    [overviewQuery.data],
  );
  const publishers = useMemo(
    () => (overviewQuery.data?.publishers || []).map((p) => p.value),
    [overviewQuery.data],
  );

  const navClass = ({ isActive }: { isActive: boolean }) =>
    `inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
      isActive
        ? 'bg-slate-900 text-white shadow-xs'
        : 'text-slate-600 hover:bg-slate-100 hover:text-slate-900'
    }`;

  return (
    <div className="min-h-screen bg-slate-50 text-slate-900">
      <header className="sticky top-0 z-30 flex h-14 items-center justify-between gap-3 border-b border-slate-200 bg-white px-4 shadow-2xs">
        <div className="flex items-center gap-4">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-slate-900 text-xs font-bold tracking-tight text-white">
              LA
            </div>
            <div className="leading-tight">
              <div className="text-sm font-bold text-slate-900">Luna Analyst DB</div>
              <div className="text-[10.5px] text-slate-500">Rust gRPC + PB · 商品期货分析师观点库</div>
            </div>
          </div>

          <nav className="flex items-center gap-1">
            <NavLink to="/" end className={navClass}>
              <Activity className="h-3.5 w-3.5" /> 品种矩阵 · 因子
            </NavLink>
            <NavLink to="/analysts" className={navClass}>
              <Users className="h-3.5 w-3.5" /> 分析师 & 机构库
            </NavLink>
            <NavLink to="/reports" className={navClass}>
              <BookOpen className="h-3.5 w-3.5" /> 研报 · 观点 · 事实
            </NavLink>
            <NavLink to="/nhci" className={navClass}>
              <BarChart3 className="h-3.5 w-3.5" /> NHCI 超额评估
            </NavLink>
          </nav>
        </div>

        <div className="flex items-center gap-2">
          <div className="hidden items-center gap-2 xl:flex">
            <div className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px]">
              <span className="text-slate-500">实时研报 </span>
              <strong className="font-mono-num text-slate-900">
                {fmtInt(stats?.liveRuns || stats?.runs)}
              </strong>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px]">
              <span className="text-slate-500">分析师 </span>
              <strong className="font-mono-num text-slate-900">{fmtInt(stats?.analystsCount)}</strong>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px]">
              <span className="text-slate-500">机构 </span>
              <strong className="font-mono-num text-slate-900">
                {fmtInt(stats?.institutionsCount)}
              </strong>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 px-2.5 py-1 text-[11px]">
              <span className="text-slate-500">观点 </span>
              <strong className="font-mono-num text-slate-900">{fmtInt(stats?.viewsTotal)}</strong>
            </div>
          </div>

          <button
            type="button"
            onClick={() => setApiDocsOpen(true)}
            className="inline-flex items-center gap-1 rounded-lg border border-indigo-200 bg-indigo-50 px-2.5 py-1.5 text-xs font-medium text-indigo-800 hover:bg-indigo-100"
          >
            <Code2 className="h-3.5 w-3.5" /> gRPC / PB
          </button>

          <button
            type="button"
            onClick={() => setImaOpen(true)}
            className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-700 hover:bg-slate-100"
          >
            <QrCode className="h-3.5 w-3.5" /> IMA 同步
          </button>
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
        </Routes>
      </main>

      <PdfLightbox target={lightbox} onClose={() => setLightbox(null)} />
      <ImaModal open={imaOpen} onClose={() => setImaOpen(false)} />
      <ApiDocsModal open={apiDocsOpen} onClose={() => setApiDocsOpen(false)} />
    </div>
  );
}
