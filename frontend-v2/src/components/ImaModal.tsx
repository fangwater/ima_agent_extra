import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { RefreshCw, QrCode, Play, ShieldCheck, X } from 'lucide-react';
import { analystDb } from '../api/client';

interface ImaModalProps {
  open: boolean;
  onClose: () => void;
}

const stageLabels: Record<string, string> = {
  catalog: '正在读取目录',
  prepare: '正在比对本地文件',
  download: '正在下载 PDF',
  finalize: '正在汇总下载结果',
  pg_dry_run: '正在预检导入',
  pg_apply: '正在导入研报目录',
  pg_repeat: '正在复查导入结果',
  verify: '正在核对数据库',
};

export function ImaModal({ open, onClose }: ImaModalProps) {
  const qc = useQueryClient();

  const statusQuery = useQuery({
    queryKey: ['ima-session-status'],
    queryFn: () => analystDb.getImaSessionStatus({}),
    enabled: open,
    refetchInterval: open ? 4000 : false,
  });

  const actionMut = useMutation({
    mutationFn: (vars: { action: string; refresh?: boolean }) =>
      analystDb.triggerImaAction({ action: vars.action, refresh: Boolean(vars.refresh) }),
    onSuccess: (data) => {
      qc.setQueryData(['ima-session-status'], data);
    },
  });

  if (!open) return null;

  const st = statusQuery.data;
  const qrUrl = st?.qrAvailable && !st.loggedIn && (st.qrDataUrl || actionMut.data?.qrDataUrl);
  const job = st?.job;
  const scanning = job?.state === 'running' && (job.stage === 'catalog' || job.stage === 'prepare');

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        className="w-full max-w-2xl overflow-hidden rounded-xl border border-slate-200 bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-slate-200 bg-slate-50 px-5 py-3.5">
          <div className="flex items-center gap-2.5">
            <ShieldCheck className="h-4 w-4 text-slate-700" />
            <h3 className="text-sm font-semibold text-slate-900">IMA 微信扫码登录与增量同步</h3>
            <span
              className={`rounded-full px-2 py-0.5 text-xs font-medium ${
                st?.loggedIn
                  ? 'bg-emerald-50 text-emerald-700'
                  : 'bg-amber-50 text-amber-700'
              }`}
            >
              {st?.loggedIn ? '已登录' : st?.state || '检测中'}
            </span>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="rounded-lg p-1 text-slate-500 hover:bg-slate-200"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="grid grid-cols-1 gap-5 p-5 sm:grid-cols-2">
          <div className="flex flex-col items-center justify-center rounded-lg border border-slate-200 bg-slate-50 p-4">
            {qrUrl ? (
              <img src={qrUrl} alt="IMA 登录二维码" className="h-52 w-52 rounded border border-slate-200 bg-white p-2" />
            ) : (
              <div className="flex h-52 w-52 flex-col items-center justify-center rounded border border-dashed border-slate-300 bg-white p-4 text-center text-xs text-slate-500">
                <QrCode className="mb-2 h-8 w-8 text-slate-300" />
                点击右侧「获取 / 刷新二维码」加载微信扫码登录
              </div>
            )}
            <p className="mt-2.5 text-center text-[11px] text-slate-500">
              登录态仅保存在本地内存浏览器，不会落盘或暴露凭证
            </p>
          </div>

          <div className="flex flex-col justify-between gap-4">
            <div className="space-y-2">
              <div className="rounded-lg border border-slate-200 bg-slate-50 p-3 text-xs text-slate-700">
                <div className="font-semibold text-slate-900">当前状态</div>
                <p className="mt-1 leading-relaxed">
                  {st?.message ||
                    (statusQuery.isError
                      ? '本地 IMA 会话服务暂不可用，请稍后重试。'
                      : '已连接本地 ima-session.sock 控制通道。')}
                </p>
              </div>

              {job && (job.state || job.message) && (
                <div className="rounded-lg border border-blue-200 bg-blue-50/60 p-3 text-xs text-blue-950">
                  <div className="font-semibold">
                    同步任务：{job.state === 'running' ? stageLabels[job.stage] || job.stage : job.state}
                  </div>
                  {job.state !== 'running' && job.message && <p className="mt-1">{job.message}</p>}
                  <div className="font-mono-num mt-1.5 flex flex-wrap gap-3 text-[11px] text-blue-800">
                    {scanning ? <>
                      <span>已读 {job.catalogPages} 页目录</span>
                      <span>{job.catalogEntries} 个目录条目</span>
                    </> : <>
                      {job.newReports !== undefined && <span>新增 {job.newReports}</span>}
                      {job.downloadTotal !== undefined && <span>下载队列 {job.downloadTotal}</span>}
                      <span>已下 {job.downloaded}</span>
                      <span>失败 {job.failed}</span>
                    </>}
                  </div>
                </div>
              )}
            </div>

            <div className="grid grid-cols-2 gap-2">
              <button
                type="button"
                disabled={actionMut.isPending}
                onClick={() => actionMut.mutate({ action: 'qr', refresh: true })}
                className="inline-flex items-center justify-center gap-1.5 rounded-lg bg-slate-900 px-3 py-2 text-xs font-medium text-white hover:bg-slate-800 disabled:opacity-50"
              >
                <QrCode className="h-3.5 w-3.5" /> 刷新二维码
              </button>
              <button
                type="button"
                disabled={actionMut.isPending}
                onClick={() => actionMut.mutate({ action: 'check' })}
                className="inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50"
              >
                <RefreshCw className="h-3.5 w-3.5" /> 检查登录态
              </button>
              <button
                type="button"
                disabled={actionMut.isPending}
                onClick={() => actionMut.mutate({ action: 'sync_start' })}
                className="col-span-2 inline-flex items-center justify-center gap-1.5 rounded-lg border border-emerald-200 bg-emerald-50 px-3 py-2 text-xs font-semibold text-emerald-800 hover:bg-emerald-100 disabled:opacity-50"
              >
                <Play className="h-3.5 w-3.5" /> 拉取最新研报
              </button>
              {st?.resumeOnly && (
                <button
                  type="button"
                  disabled={actionMut.isPending}
                  onClick={() => actionMut.mutate({ action: 'sync_resume' })}
                  className="col-span-2 inline-flex items-center justify-center gap-1.5 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs font-semibold text-amber-800 hover:bg-amber-100 disabled:opacity-50"
                >
                  继续未完成下载
                </button>
              )}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
