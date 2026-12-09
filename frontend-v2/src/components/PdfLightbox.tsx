import { useEffect, useState } from 'react';
import { ChevronLeft, ChevronRight, ExternalLink, X } from 'lucide-react';
import { mediaPageImageUrl, mediaPdfUrl } from '../api/client';
import { fetchFactGeometry, type FactGeometrySupplement } from '../api/factGeometry';
import type { BBox } from '../gen/analyst_db/v1/analyst_db_pb';

export interface LightboxTarget {
  sha: string;
  title: string;
  page: number;
  pageCount: number;
  bboxes?: BBox[];
  fact?: { runId: string; itemId: string };
  quote?: string;
}

interface PdfLightboxProps {
  target: LightboxTarget | null;
  onClose: () => void;
}

export function PdfLightbox({ target, onClose }: PdfLightboxProps) {
  const [page, setPage] = useState(1);
  const [geometry, setGeometry] = useState<{ target: LightboxTarget; result: FactGeometrySupplement } | null>(null);
  useEffect(() => {
    if (!target?.fact || target.bboxes?.length) return;
    const controller = new AbortController();
    const identity = { pdfSha256: target.sha, ...target.fact };
    fetchFactGeometry(identity, controller.signal).then((result) => {
      if (!controller.signal.aborted && result?.pdf_sha256 === identity.pdfSha256
        && result.run_id === identity.runId && result.item_id === identity.itemId
        && result.supplement.review_status === 'not_independently_reviewed') {
        setGeometry({ target, result });
      }
    }).catch(() => { /* The original PDF is always available in the lightbox. */ });
    return () => controller.abort();
  }, [target]);

  useEffect(() => {
    if (target) {
      setPage(Math.max(1, target.page || 1));
    }
  }, [target]);

  useEffect(() => {
    if (!target) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
      if (e.key === 'ArrowLeft') setPage((p) => Math.max(1, p - 1));
      if (e.key === 'ArrowRight') setPage((p) => Math.min(Math.max(1, target.pageCount || 999), p + 1));
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [target, onClose]);

  if (!target) return null;

  const maxPage = Math.max(1, target.pageCount || page);
  const supplement = geometry?.target === target ? geometry.result.supplement.proof.evidence : undefined;
  const originalBoxes = page === target.page ? target.bboxes : undefined;
  const supplementaryBoxes = page === supplement?.page_number
    ? supplement.bboxes.map(([x0, y0, x1, y1]) => ({ x0, y0, x1, y1 }))
    : undefined;
  const boxes = originalBoxes?.length ? originalBoxes : supplementaryBoxes;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/70 p-4 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-3 border-b border-slate-200 bg-slate-50 px-4 py-3">
          <div className="min-w-0 flex-1">
            <h3 className="truncate text-sm font-semibold text-slate-900">{target.title}</h3>
            <p className="text-xs text-slate-500">
              {!!supplementaryBoxes?.length && <span className="mr-2 text-amber-800">程序补充定位 · 待独立复核</span>}
              SHA: <span className="font-mono-num">{target.sha.slice(0, 12)}</span> · 第 {page} / {maxPage} 页
            </p>
          </div>
          <div className="flex items-center gap-2">
            <div className="flex items-center rounded-lg border border-slate-200 bg-white">
              <button
                type="button"
                className="px-2 py-1 text-slate-600 hover:bg-slate-100 disabled:opacity-40"
                disabled={page <= 1}
                onClick={() => setPage((p) => Math.max(1, p - 1))}
              >
                <ChevronLeft className="h-4 w-4" />
              </button>
              <span className="font-mono-num px-2 text-xs text-slate-700">
                {page} / {maxPage}
              </span>
              <button
                type="button"
                className="px-2 py-1 text-slate-600 hover:bg-slate-100 disabled:opacity-40"
                disabled={page >= maxPage}
                onClick={() => setPage((p) => Math.min(maxPage, p + 1))}
              >
                <ChevronRight className="h-4 w-4" />
              </button>
            </div>
            <a
              href={mediaPdfUrl(target.sha)}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-lg bg-slate-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-slate-800"
            >
              打开原 PDF <ExternalLink className="h-3.5 w-3.5" />
            </a>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-slate-500 hover:bg-slate-200 hover:text-slate-900"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {target.quote && (
          <div className="border-b border-amber-200 bg-amber-50/70 px-4 py-2 text-xs text-amber-950">
            <span className="mr-2 font-semibold">原文证据摘录：</span>
            {target.quote}
          </div>
        )}

        <div className="flex-1 overflow-auto bg-slate-200/70 p-4">
          <div className="relative mx-auto w-fit overflow-hidden rounded border border-slate-300 bg-white shadow">
            <img
              src={mediaPageImageUrl(target.sha, page, 150)}
              alt={`第 ${page} 页`}
              className="block max-w-full"
            />
            {boxes?.map((b, i) => {
                const normalized = Math.max(b.x0, b.y0, b.x1, b.y1) <= 1.05;
                if (!normalized) return null;
                return (
                  <div
                    key={i}
                    className="pointer-events-none absolute border-2 border-rose-500 bg-rose-500/12"
                    style={{
                      left: `${b.x0 * 100}%`,
                      top: `${b.y0 * 100}%`,
                      width: `${Math.max(0.01, b.x1 - b.x0) * 100}%`,
                      height: `${Math.max(0.01, b.y1 - b.y0) * 100}%`,
                    }}
                  />
                );
              })}
          </div>
        </div>
      </div>
    </div>
  );
}
