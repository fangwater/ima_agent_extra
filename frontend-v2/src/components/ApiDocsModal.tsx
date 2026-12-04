import { Code2, Download, X } from 'lucide-react';

interface ApiDocsModalProps {
  open: boolean;
  onClose: () => void;
}

export function ApiDocsModal({ open, onClose }: ApiDocsModalProps) {
  if (!open) return null;

  const host = window.location.hostname || '172.16.30.38';
  const pyExample = `from sdk.python.ima_analyst_db import AnalystDbClient

with AnalystDbClient("${host}:50055") as db:
    # 1. 全库总览
    ov = db.get_overview()
    print(f"研报={ov.stats.live_runs:,}, 机构={ov.stats.institutions_count}, 分析师={ov.stats.analysts_count}")

    # 2. 流式拉取严格 PIT 日频因子序列（支持多品种批量流式读取）
    for pt in db.iter_factor_series(products=["铜", "黄金"], date_from="2026-01-01"):
        print(pt.product, pt.report_date, pt.rating_ewm_20, pt.gate_long)

    # 3. 分析师与机构数据库检索
    res = db.list_analysts(institution="国泰君安期货", limit=20)
    for a in res.analysts:
        print(a.analyst_name, a.analyst_cert, a.report_count, list(a.top_products))

    # 4. 严格 PIT 细粒度观点流式导出
    for v in db.iter_views(product="铜", as_of_available_at="2026-11-30T09:00:00Z", limit=1000):
        print(v.report_date, v.institution, v.analyst_name, v.price_implication, v.statement)`;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        className="max-h-[90vh] w-full max-w-3xl overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50 px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Code2 className="h-4 w-4 text-slate-700" />
            <h3 className="text-sm font-semibold text-slate-900">
              分析师数据库 gRPC / Protobuf 接口契约与 SDK
            </h3>
          </div>
          <div className="flex items-center gap-2">
            <a
              href="/schema/analyst_db.proto"
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-xs font-medium text-slate-700 hover:bg-slate-100"
            >
              <Download className="h-3.5 w-3.5" /> 下载 .proto
            </a>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1 text-slate-500 hover:bg-slate-200"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="max-h-[78vh] space-y-4 overflow-y-auto p-5 text-xs text-slate-700">
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div className="font-semibold text-slate-900">原生 gRPC (HTTP/2 + Protobuf + Reflection)</div>
              <div className="font-mono-num mt-1 text-sm font-semibold text-indigo-700">
                {host}:50055
              </div>
              <p className="mt-1 text-slate-500">
                适用于 Python / Rust / Go 量化研究脚本，支持 gzip 压缩与 Server Streaming。
              </p>
            </div>
            <div className="rounded-lg border border-slate-200 bg-slate-50 p-3">
              <div className="font-semibold text-slate-900">Web gRPC-Web 通道（本平台使用）</div>
              <div className="font-mono-num mt-1 text-sm font-semibold text-emerald-700">
                {window.location.origin}
              </div>
              <p className="mt-1 text-slate-500">
                内置 Rust tonic-web 网关，同一套 <code>ima.analyst_db.v1.AnalystDbService</code> 契约。
              </p>
            </div>
          </div>

          <div>
            <div className="mb-1.5 font-semibold text-slate-900">
              Python 量化 SDK 调用示例（<code>sdk/python/ima_analyst_db</code>）
            </div>
            <pre className="overflow-x-auto rounded-lg bg-slate-900 p-3.5 font-mono text-[11.5px] leading-relaxed text-slate-100">
              {pyExample}
            </pre>
          </div>
        </div>
      </div>
    </div>
  );
}
