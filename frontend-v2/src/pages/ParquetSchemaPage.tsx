import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  Check,
  Code2,
  Copy,
  Database,
  Download,
  FileSpreadsheet,
  FileText,
  Filter,
  FolderTree,
  Layers,
  RefreshCw,
  Search,
  Server,
  Sparkles,
  Table2,
  Terminal,
  X,
} from 'lucide-react';
import {
  actionLabels,
  convictionLabels,
  fmtInt,
  fmtPct,
  stanceMeta,
} from '../lib/format';

export interface ParquetColumnGroup {
  id: string;
  label: string;
  description: string;
}

export interface ParquetColumnDef {
  name: string;
  cn_label: string;
  group: string;
  tier: string;
  arrow_type: string;
  parquet_physical: string;
  nullable: boolean;
  partition_key: boolean;
  pg_source: string;
  enum_values?: string[];
  sample_fill_rate?: number | null;
  live_fill_rate?: number | null;
  example_value?: unknown;
  description: string;
}

export interface ParquetSamplePartition {
  product_code: string;
  product_name: string;
  dt: string;
  row_count: number;
  path: string;
}

export interface ParquetQuerySnippet {
  title: string;
  lang: string;
  code: string;
}

export interface ParquetDesignDecision {
  title: string;
  recommendation: string;
  rationale: string;
}

export interface ParquetPreviewData {
  dataset_name?: string;
  schema_version: string;
  generated_at: string;
  dataset_summary: {
    total_latest_views: number;
    admitted_views: number;
    total_reports: number;
    canonical_products: number;
    date_range: string[];
    sample_row_count: number;
    sample_parquet_url: string;
    sample_parquet_bytes: number;
    compression: string;
    column_count: number;
  };
  delivery: {
    ssh_alias: string;
    host_ip: string;
    recommended_remote_root: string;
    partition_pattern: string;
    sync_method: string;
    directory_tree: string[];
    continuous_extraction_notes: string[];
    query_snippets: ParquetQuerySnippet[];
  };
  column_groups: ParquetColumnGroup[];
  columns: ParquetColumnDef[];
  sample_partitions: ParquetSamplePartition[];
  sample_rows: Array<Record<string, unknown>>;
  design_decisions: ParquetDesignDecision[];
}

type MainTab = 'schema' | 'samples' | 'delivery';
type ColumnPreset = 'core_subjective' | 'strategy' | 'time_pit' | 'evidence' | 'all' | 'custom';

const TIER_META: Record<string, { label: string; badgeClass: string }> = {
  core: {
    label: '核心 core',
    badgeClass: 'border-[#1f2937] bg-[#1f2937] text-white',
  },
  standard: {
    label: '标准 standard',
    badgeClass: 'border-[#bfdbfe] bg-[#eff6ff] text-[#1d4ed8]',
  },
};

const STANCE_TYPE_LABELS: Record<string, string> = {
  price_outlook: '价格展望',
  trading_strategy: '交易策略',
  fundamental_driver: '基本面驱动',
  risk_watch: '风险提示',
  spread_view: '价差观点',
  inventory_outlook: '库存展望',
  supply_demand: '供需平衡',
  macro_view: '宏观观点',
};

const ATTRIBUTION_LABELS: Record<string, { label: string; cls: string }> = {
  author: {
    label: '原文作者 author',
    cls: 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]',
  },
  cited_source: {
    label: '转引来源 cited',
    cls: 'border-[#fde68a] bg-[#fefce8] text-[#a16207]',
  },
  quoted_source: {
    label: '转引来源 quoted',
    cls: 'border-[#fde68a] bg-[#fefce8] text-[#a16207]',
  },
  unknown: {
    label: '来源未明',
    cls: 'border-[#dfe3e8] bg-[#f4f5f7] text-[#6b7280]',
  },
};

function fmtBytes(bytes: number | undefined | null): string {
  if (!bytes || bytes <= 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function fmtTimestamp(iso: string | undefined): string {
  if (!iso) return '—';
  return iso.replace('T', ' ').replace(/\.\d+/, '').replace('Z', ' UTC');
}

function isEmptyVal(v: unknown): boolean {
  if (v === null || v === undefined || v === '') return true;
  if (Array.isArray(v) && v.length === 0) return true;
  return false;
}

function formatCellText(v: unknown): string {
  if (v === null || v === undefined) return '—';
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  if (typeof v === 'number') {
    if (!Number.isFinite(v)) return String(v);
    return Number.isInteger(v) ? String(v) : Number(v.toFixed(4)).toString();
  }
  if (Array.isArray(v)) {
    if (v.length === 0) return '[]';
    return v.map((item) => (typeof item === 'object' ? JSON.stringify(item) : String(item))).join(', ');
  }
  if (typeof v === 'object') return JSON.stringify(v);
  return String(v);
}

function arrowTypeBadgeClass(arrowType: string): string {
  const t = arrowType.toLowerCase();
  if (t.includes('timestamp') || t.includes('date')) {
    return 'border-[#bae6fd] bg-[#f0f9ff] text-[#0369a1]';
  }
  if (t.includes('bool')) {
    return 'border-[#ddd6fe] bg-[#f5f3ff] text-[#6d28d9]';
  }
  if (t.includes('int') || t.includes('float') || t.includes('double') || t.includes('decimal')) {
    return 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]';
  }
  if (t.includes('list') || t.includes('struct') || t.includes('map')) {
    return 'border-[#fde68a] bg-[#fefce8] text-[#a16207]';
  }
  return 'border-[#dfe3e8] bg-[#f4f5f7] text-[#374151]';
}

function strField(row: Record<string, unknown>, ...keys: string[]): string {
  for (const k of keys) {
    const val = row[k];
    if (typeof val === 'string' && val.trim() !== '') return val;
  }
  return '';
}

function CopyButton({
  text,
  label = '复制',
  compact = false,
}: {
  text: string;
  label?: string;
  compact?: boolean;
}) {
  const [copied, setCopied] = useState(false);

  const handleCopy = () => {
    if (!text) return;
    navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    }).catch(() => {
      // Fallback for non-HTTPS LAN origins where clipboard API may be restricted
      const ta = document.createElement('textarea');
      ta.value = text;
      ta.style.position = 'fixed';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand('copy');
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1800);
      } finally {
        document.body.removeChild(ta);
      }
    });
  };

  return (
    <button
      type="button"
      onClick={handleCopy}
      className={`inline-flex items-center gap-1 rounded-[4px] border font-semibold transition ${
        compact ? 'px-2 py-0.5 text-[11px]' : 'px-2.5 py-1 text-xs'
      } ${
        copied
          ? 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]'
          : 'border-[#c4cbd4] bg-white text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]'
      }`}
    >
      {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
      {copied ? '已复制' : label}
    </button>
  );
}

function FillRateBar({
  rate,
  label,
  tone = 'dark',
}: {
  rate: number | null | undefined;
  label: string;
  tone?: 'dark' | 'blue';
}) {
  if (rate === null || rate === undefined || Number.isNaN(rate)) {
    return (
      <div className="flex items-center justify-between gap-2 text-[11px] text-[#9ca3af]">
        <span>{label}</span>
        <span className="font-mono-num">—</span>
      </div>
    );
  }
  const pct = Math.max(0, Math.min(100, rate * 100));
  const barColor =
    pct >= 95
      ? 'bg-[#15803d]'
      : pct >= 50
        ? tone === 'blue'
          ? 'bg-[#1d4ed8]'
          : 'bg-[#374151]'
        : pct > 0
          ? 'bg-[#d97706]'
          : 'bg-[#d1d5db]';

  return (
    <div className="space-y-0.5">
      <div className="flex items-center justify-between gap-2 text-[10.5px]">
        <span className="text-[#6b7280]">{label}</span>
        <span className="font-mono-num font-semibold text-[#111827]">{pct.toFixed(1)}%</span>
      </div>
      <div className="h-1.5 w-full overflow-hidden rounded-full bg-[#e5e7eb]">
        <div className={`h-full rounded-full ${barColor}`} style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function SemanticCell({ colName, value }: { colName: string; value: unknown }) {
  if (isEmptyVal(value)) {
    return <span className="font-mono-num text-[11.5px] text-[#9ca3af]">null</span>;
  }

  const lower = colName.toLowerCase();

  // Direction / price implication badges matching frontend-v2 conventions
  if (
    lower === 'price_implication' ||
    lower === 'metric_direction' ||
    lower === 'price_direction' ||
    lower === 'direction'
  ) {
    const raw = String(value);
    const meta = stanceMeta(raw);
    return (
      <span
        className={`inline-flex items-center gap-1 rounded-[3px] border px-1.5 py-0.5 text-[11px] font-semibold whitespace-nowrap ${meta.badgeClass}`}
        title={raw}
      >
        {meta.label}
        <span className="font-mono-num text-[10px] opacity-75">({raw})</span>
      </span>
    );
  }

  if (lower === 'view_score' && typeof value === 'number') {
    const cls =
      value > 0
        ? 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]'
        : value < 0
          ? 'border-[#fecaca] bg-[#fef2f2] text-[#b91c1c]'
          : 'border-[#dfe3e8] bg-[#f4f5f7] text-[#4b5563]';
    const sign = value > 0 ? '+' : '';
    return (
      <span className={`font-mono-num inline-flex rounded-[3px] border px-1.5 py-0.5 text-[11px] font-bold ${cls}`}>
        {sign}
        {value.toFixed(2)}
      </span>
    );
  }

  if (lower === 'stance_type' || lower === 'view_type') {
    const raw = String(value);
    const cn = STANCE_TYPE_LABELS[raw];
    return (
      <span
        className="inline-flex items-center gap-1 rounded-[3px] border border-[#dfe3e8] bg-[#f4f5f7] px-1.5 py-0.5 text-[11px] font-semibold text-[#1f2937] whitespace-nowrap"
        title={raw}
      >
        {cn ? `${cn}` : raw}
        {cn && <span className="font-mono-num text-[10px] font-normal text-[#6b7280]">{raw}</span>}
      </span>
    );
  }

  if (lower === 'conviction') {
    const raw = String(value);
    const cn = convictionLabels[raw] || raw;
    const cls =
      raw === 'strong'
        ? 'border-[#1f2937] bg-[#1f2937] text-white'
        : raw === 'moderate'
          ? 'border-[#bfdbfe] bg-[#eff6ff] text-[#1d4ed8]'
          : 'border-[#dfe3e8] bg-[#f4f5f7] text-[#4b5563]';
    return (
      <span className={`inline-flex rounded-[3px] border px-1.5 py-0.5 text-[11px] font-semibold whitespace-nowrap ${cls}`}>
        {cn}
      </span>
    );
  }

  if (lower === 'attribution_kind' || lower === 'source_role') {
    const raw = String(value);
    const meta = ATTRIBUTION_LABELS[raw] || {
      label: raw,
      cls: 'border-[#dfe3e8] bg-[#f4f5f7] text-[#4b5563]',
    };
    return (
      <span className={`inline-flex rounded-[3px] border px-1.5 py-0.5 text-[11px] font-semibold whitespace-nowrap ${meta.cls}`}>
        {meta.label}
      </span>
    );
  }

  if (lower === 'strategy_action') {
    const raw = String(value);
    const cn = actionLabels[raw] || raw;
    const cls =
      raw === 'long'
        ? 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]'
        : raw === 'short'
          ? 'border-[#fecaca] bg-[#fef2f2] text-[#b91c1c]'
          : 'border-[#dfe3e8] bg-[#f4f5f7] text-[#374151]';
    return (
      <span className={`inline-flex rounded-[3px] border px-1.5 py-0.5 text-[11px] font-semibold whitespace-nowrap ${cls}`}>
        {cn}
      </span>
    );
  }

  if (typeof value === 'boolean') {
    return (
      <span
        className={`font-mono-num inline-flex rounded-[3px] border px-1.5 py-0.5 text-[11px] font-semibold ${
          value
            ? 'border-[#bbf7d0] bg-[#f0fdf4] text-[#15803d]'
            : 'border-[#dfe3e8] bg-[#f4f5f7] text-[#6b7280]'
        }`}
      >
        {value ? 'true' : 'false'}
      </span>
    );
  }

  if (Array.isArray(value)) {
    return (
      <div className="flex max-w-[240px] flex-wrap gap-1">
        {value.slice(0, 4).map((item, idx) => (
          <span
            key={idx}
            className="inline-flex rounded-[3px] border border-[#dfe3e8] bg-[#fcfcfb] px-1.5 py-0.5 text-[11px] text-[#374151]"
          >
            {String(item)}
          </span>
        ))}
        {value.length > 4 && (
          <span className="text-[11px] text-[#6b7280]">+{value.length - 4}</span>
        )}
      </div>
    );
  }

  const text = formatCellText(value);
  const isLongText =
    lower.includes('statement') ||
    lower.includes('quote') ||
    lower.includes('title') ||
    lower.includes('rationale') ||
    lower.includes('condition') ||
    lower.includes('driver') ||
    lower.includes('note') ||
    text.length > 48;

  if (isLongText) {
    return (
      <div className="max-w-[300px] truncate text-[12px] text-[#111827]" title={text}>
        {text}
      </div>
    );
  }

  const isMono =
    lower === 'dt' ||
    lower === 'effective_trading_day' ||
    lower === 'analyst_id' ||
    lower.includes('date') ||
    lower.includes('_at') ||
    lower.includes('code') ||
    typeof value === 'number';

  return (
    <span
      className={`${isMono ? 'font-mono-num text-[11.5px]' : 'text-[12px]'} whitespace-nowrap text-[#111827]`}
      title={text}
    >
      {text}
    </span>
  );
}

function QuerySnippetsModal({
  open,
  onClose,
  snippets,
  sampleParquetUrl,
  remoteRoot,
}: {
  open: boolean;
  onClose: () => void;
  snippets: ParquetQuerySnippet[];
  sampleParquetUrl: string;
  remoteRoot: string;
}) {
  const [activeIdx, setActiveIdx] = useState(0);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [open, onClose]);

  if (!open) return null;
  const active = snippets[activeIdx] || snippets[0];

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/60 p-4 backdrop-blur-xs"
      onClick={onClose}
    >
      <div
        className="max-h-[90vh] w-full max-w-3xl overflow-hidden rounded-[6px] border border-[#c4cbd4] bg-white shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-[#dfe3e8] bg-[#fcfcfb] px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Code2 className="h-4 w-4 text-[#1f2937]" />
            <h3 className="font-serif-paper text-sm font-bold text-[#111827]">
              Parquet 消费读取代码模板（DuckDB / PyArrow / Polars）
            </h3>
          </div>
          <div className="flex items-center gap-2">
            <a
              href={sampleParquetUrl}
              download="cn-futures-views-extra-sample.parquet"
              className="inline-flex items-center gap-1 rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 py-1 text-xs font-semibold text-[#374151] hover:border-[#1f2937] hover:text-[#111827]"
            >
              <Download className="h-3.5 w-3.5" /> 下载样板 .parquet
            </a>
            <button
              type="button"
              onClick={onClose}
              className="rounded p-1 text-[#6b7280] hover:bg-[#f4f5f7] hover:text-[#111827]"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        <div className="space-y-3 p-5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="inline-flex flex-wrap gap-1 rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5">
              {snippets.map((s, idx) => (
                <button
                  key={s.title}
                  type="button"
                  onClick={() => setActiveIdx(idx)}
                  className={`rounded-[3px] border px-3 py-1 text-xs font-semibold transition ${
                    idx === activeIdx
                      ? 'border-[#c4cbd4] bg-white text-[#111827]'
                      : 'border-transparent text-[#4b5563] hover:text-[#111827]'
                  }`}
                >
                  {s.title}
                </button>
              ))}
            </div>
            {active && <CopyButton text={active.code} label="复制代码" />}
          </div>

          {active && (
            <pre className="max-h-[54vh] overflow-auto rounded-[5px] border border-[#1f2937] bg-[#111827] p-4 font-mono text-[12px] leading-relaxed text-[#f3f4f6]">
              {active.code}
            </pre>
          )}

          <div className="rounded-[4px] border border-[#dfe3e8] bg-[#fcfcfb] px-3 py-2 text-[11.5px] text-[#4b5563]">
            远端目标根目录：<code className="font-mono-num text-[#111827]">{remoteRoot}</code>
          </div>
        </div>
      </div>
    </div>
  );
}

function RowDetailDrawer({
  row,
  rowIndex,
  columns,
  groups,
  onClose,
}: {
  row: Record<string, unknown> | null;
  rowIndex: number;
  columns: ParquetColumnDef[];
  groups: ParquetColumnGroup[];
  onClose: () => void;
}) {
  const [showRawJson, setShowRawJson] = useState(false);

  useEffect(() => {
    if (!row) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [row, onClose]);

  if (!row) return null;

  const productName = strField(row, 'product_name', 'canonical_product', 'product');
  const productCode = strField(row, 'product_code');
  const dt = strField(row, 'dt');
  const statement = strField(row, 'statement', 'view_statement', 'summary');
  const quote = strField(row, 'quote');
  const title = strField(row, 'report_title', 'title');
  const institution = strField(row, 'institution', 'publisher');
  const priceImpl = strField(row, 'price_implication');
  const attribution = strField(row, 'attribution_kind', 'source_role');

  const colsByGroup = new Map<string, ParquetColumnDef[]>();
  for (const col of columns) {
    const arr = colsByGroup.get(col.group) || [];
    arr.push(col);
    colsByGroup.set(col.group, arr);
  }
  const knownColNames = new Set(columns.map((c) => c.name));
  const extraKeys = Object.keys(row).filter((k) => !knownColNames.has(k));

  const prettyJson = JSON.stringify(row, null, 2);

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-slate-900/50 backdrop-blur-[1px]"
      onClick={onClose}
    >
      <div
        className="flex h-full w-full max-w-2xl flex-col border-l border-[#c4cbd4] bg-[#f8f8f6] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Drawer Header */}
        <div className="border-b-[1.5px] border-[#1f2937] bg-white px-5 py-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="rounded-[3px] bg-[#1f2937] px-2 py-0.5 text-[11px] font-bold text-white">
                  {productName || productCode || '未知品种'}
                  {productCode ? ` (${productCode})` : ''}
                </span>
                {dt && (
                  <span className="font-mono-num rounded-[3px] border border-[#dfe3e8] bg-[#f4f5f7] px-2 py-0.5 text-[11px] font-semibold text-[#374151]">
                    dt={dt}
                  </span>
                )}
                {priceImpl && <SemanticCell colName="price_implication" value={priceImpl} />}
                {attribution && <SemanticCell colName="attribution_kind" value={attribution} />}
              </div>
              <h3 className="font-serif-paper mt-2 text-[15px] font-bold text-[#111827]">
                {title || `Parquet 样板行 #${rowIndex + 1}`}
              </h3>
              <p className="mt-0.5 text-[11.5px] text-[#6b7280]">
                {[institution, `样板行 #${rowIndex + 1}`].filter(Boolean).join(' · ')}
              </p>
            </div>

            <button
              type="button"
              onClick={onClose}
              className="rounded-[4px] p-1.5 text-[#6b7280] hover:bg-[#f4f5f7] hover:text-[#111827]"
              title="关闭 (Esc)"
            >
              <X className="h-4 w-4" />
            </button>
          </div>

          <div className="mt-3 flex flex-wrap items-center gap-2">
            <CopyButton text={prettyJson} label="复制整行 JSON" />
            <button
              type="button"
              onClick={() => setShowRawJson((v) => !v)}
              className="inline-flex items-center gap-1 rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 py-1 text-xs font-semibold text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]"
            >
              <Code2 className="h-3.5 w-3.5" /> {showRawJson ? '隐藏原始 JSON' : '查看原始 JSON'}
            </button>
          </div>
        </div>

        {/* Drawer Body */}
        <div className="flex-1 space-y-4 overflow-y-auto p-5">
          {(statement || quote) && (
            <div className="paper-quote space-y-2 p-3.5">
              {statement && (
                <div>
                  <div className="text-[11px] font-semibold text-[#6b7280]">观点摘要 (statement)</div>
                  <p className="mt-0.5 text-[13px] font-medium leading-relaxed text-[#111827]">
                    {statement}
                  </p>
                </div>
              )}
              {quote && (
                <div className="border-t border-[#dfe3e8] pt-2">
                  <div className="text-[11px] font-semibold text-[#6b7280]">
                    原文证据摘录 (quote)
                  </div>
                  <p className="mt-0.5 text-[12px] leading-relaxed text-[#374151]">“{quote}”</p>
                </div>
              )}
            </div>
          )}

          {showRawJson && (
            <div className="paper-card overflow-hidden">
              <div className="flex items-center justify-between border-b border-[#dfe3e8] bg-[#fcfcfb] px-3.5 py-2">
                <span className="text-xs font-semibold text-[#111827]">Raw Parquet Row JSON</span>
                <CopyButton text={prettyJson} compact />
              </div>
              <pre className="max-h-72 overflow-auto bg-[#111827] p-3.5 font-mono text-[11.5px] leading-relaxed text-[#f3f4f6]">
                {prettyJson}
              </pre>
            </div>
          )}

          {groups.map((grp) => {
            const gCols = colsByGroup.get(grp.id) || [];
            if (gCols.length === 0) return null;
            const nonNullCount = gCols.filter((c) => !isEmptyVal(row[c.name])).length;

            return (
              <div key={grp.id} className="paper-card overflow-hidden">
                <div className="flex items-center justify-between border-b border-[#dfe3e8] bg-[#fcfcfb] px-3.5 py-2">
                  <div>
                    <span className="text-xs font-bold text-[#111827]">{grp.label}</span>
                    <span className="ml-2 text-[11px] text-[#6b7280]">{grp.description}</span>
                  </div>
                  <span className="font-mono-num text-[11px] text-[#6b7280]">
                    {nonNullCount}/{gCols.length} 有值
                  </span>
                </div>
                <div className="divide-y divide-[#eef0f3]">
                  {gCols.map((col) => {
                    const val = row[col.name];
                    const empty = isEmptyVal(val);
                    return (
                      <div
                        key={col.name}
                        className={`grid grid-cols-1 gap-1 px-3.5 py-2 sm:grid-cols-[200px_1fr] sm:items-start sm:gap-3 ${
                          empty ? 'bg-[#fcfcfb]/70 opacity-65' : 'bg-white'
                        }`}
                      >
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-1">
                            <span className="font-mono-num text-[11.5px] font-semibold text-[#111827]">
                              {col.name}
                            </span>
                            {col.partition_key && (
                              <span className="rounded bg-[#eff6ff] px-1 text-[9.5px] font-bold text-[#1d4ed8]">
                                分区
                              </span>
                            )}
                          </div>
                          <div className="text-[11px] text-[#6b7280]">
                            {col.cn_label} ·{' '}
                            <span className="font-mono-num text-[10px]">{col.arrow_type}</span>
                          </div>
                        </div>
                        <div className="min-w-0 break-words text-[12.5px] text-[#111827]">
                          {empty ? (
                            <span className="font-mono-num text-[11.5px] text-[#9ca3af]">null</span>
                          ) : typeof val === 'string' && val.length > 60 ? (
                            <p className="whitespace-pre-wrap leading-relaxed text-[#111827]">{val}</p>
                          ) : (
                            <SemanticCell colName={col.name} value={val} />
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            );
          })}

          {extraKeys.length > 0 && (
            <div className="paper-card overflow-hidden">
              <div className="border-b border-[#dfe3e8] bg-[#fcfcfb] px-3.5 py-2 text-xs font-bold text-[#111827]">
                扩展字段 ({extraKeys.length})
              </div>
              <div className="divide-y divide-[#eef0f3]">
                {extraKeys.map((k) => (
                  <div
                    key={k}
                    className="grid grid-cols-1 gap-1 px-3.5 py-2 sm:grid-cols-[200px_1fr]"
                  >
                    <span className="font-mono-num text-[11.5px] font-semibold text-[#111827]">
                      {k}
                    </span>
                    <span className="break-words text-[12px] text-[#374151]">
                      {formatCellText(row[k])}
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function ParquetSchemaPage() {
  const [activeTab, setActiveTab] = useState<MainTab>('schema');
  const [snippetsModalOpen, setSnippetsModalOpen] = useState(false);

  // Tab 1 (Column Schema Dictionary) filters
  const [schemaSearch, setSchemaSearch] = useState('');
  const [selectedGroup, setSelectedGroup] = useState<string>('all');
  const [selectedTier, setSelectedTier] = useState<string>('all');
  const [nullableFilter, setNullableFilter] = useState<'all' | 'not_null' | 'nullable'>('all');

  // Tab 2 (Live Sample Rows Explorer) filters
  const [selectedPartitionKey, setSelectedPartitionKey] = useState<string>('all');
  const [stanceTypeFilter, setStanceTypeFilter] = useState<string>('');
  const [priceImplFilter, setPriceImplFilter] = useState<string>('');
  const [attributionFilter, setAttributionFilter] = useState<string>('');
  const [rowSearch, setRowSearch] = useState<string>('');
  const [columnPreset, setColumnPreset] = useState<ColumnPreset>('core_subjective');
  const [customGroupIds, setCustomGroupIds] = useState<string[]>([]);
  const [inspectedRow, setInspectedRow] = useState<{
    row: Record<string, unknown>;
    idx: number;
  } | null>(null);

  // Tab 3 (Delivery) snippet selector
  const [deliverySnippetIdx, setDeliverySnippetIdx] = useState(0);

  const previewQuery = useQuery<ParquetPreviewData>({
    queryKey: ['parquet-spec-preview'],
    queryFn: async () => {
      const res = await fetch('/parquet-spec/preview.json', { cache: 'no-cache' });
      if (!res.ok) {
        throw new Error(`无法加载 /parquet-spec/preview.json (HTTP ${res.status})`);
      }
      return (await res.json()) as ParquetPreviewData;
    },
    staleTime: 60_000,
  });

  const data = previewQuery.data;
  const groups = data?.column_groups || [];
  const columns = data?.columns || [];
  const samplePartitions = data?.sample_partitions || [];
  const sampleRows = data?.sample_rows || [];
  const snippets = data?.delivery?.query_snippets || [];
  const decisions = data?.design_decisions || [];

  const groupMap = useMemo(() => {
    const m = new Map<string, ParquetColumnGroup>();
    for (const g of groups) m.set(g.id, g);
    return m;
  }, [groups]);

  const groupCounts = useMemo(() => {
    const m = new Map<string, number>();
    for (const c of columns) {
      m.set(c.group, (m.get(c.group) || 0) + 1);
    }
    return m;
  }, [columns]);

  const tierCounts = useMemo(() => {
    const m: Record<string, number> = { core: 0, standard: 0 };
    for (const c of columns) {
      m[c.tier] = (m[c.tier] || 0) + 1;
    }
    return m;
  }, [columns]);

  // Filtered columns for Tab 1
  const filteredColumns = useMemo(() => {
    const q = schemaSearch.trim().toLowerCase();
    return columns.filter((col) => {
      if (selectedGroup !== 'all' && col.group !== selectedGroup) return false;
      if (selectedTier !== 'all' && col.tier !== selectedTier) return false;
      if (nullableFilter === 'not_null' && col.nullable) return false;
      if (nullableFilter === 'nullable' && !col.nullable) return false;
      if (!q) return true;
      const haystack = [
        col.name,
        col.cn_label,
        col.pg_source,
        col.description,
        col.arrow_type,
        col.parquet_physical,
        ...(col.enum_values || []),
      ]
        .join(' ')
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [columns, schemaSearch, selectedGroup, selectedTier, nullableFilter]);

  // Dynamic filter options for Tab 2 derived from actual sample_rows
  const rowFilterOptions = useMemo(() => {
    const stanceTypes = new Set<string>();
    const priceImpls = new Set<string>();
    const attributions = new Set<string>();

    for (const r of sampleRows) {
      const st = strField(r, 'stance_type', 'view_type');
      if (st) stanceTypes.add(st);
      const pi = strField(r, 'price_implication');
      if (pi) priceImpls.add(pi);
      const at = strField(r, 'attribution_kind', 'source_role');
      if (at) attributions.add(at);
    }

    return {
      stanceTypes: Array.from(stanceTypes).sort(),
      priceImpls: Array.from(priceImpls).sort(),
      attributions: Array.from(attributions).sort(),
    };
  }, [sampleRows]);

  const activePartition = useMemo(() => {
    if (selectedPartitionKey === 'all') return null;
    return (
      samplePartitions.find((p) => `${p.product_code}::${p.dt}` === selectedPartitionKey) || null
    );
  }, [selectedPartitionKey, samplePartitions]);

  const filteredRows = useMemo(() => {
    const q = rowSearch.trim().toLowerCase();
    return sampleRows.filter((r) => {
      if (activePartition) {
        const pCode = strField(r, 'product_code');
        const dt = strField(r, 'dt');
        if (pCode !== activePartition.product_code || dt !== activePartition.dt) return false;
      }
      if (stanceTypeFilter) {
        const st = strField(r, 'stance_type', 'view_type');
        if (st !== stanceTypeFilter) return false;
      }
      if (priceImplFilter) {
        const pi = strField(r, 'price_implication');
        if (pi !== priceImplFilter) return false;
      }
      if (attributionFilter) {
        const at = strField(r, 'attribution_kind', 'source_role');
        if (at !== attributionFilter) return false;
      }
      if (!q) return true;
      const joined = Object.values(r)
        .map((v) => (v === null || v === undefined ? '' : formatCellText(v)))
        .join(' ')
        .toLowerCase();
      return joined.includes(q);
    });
  }, [
    sampleRows,
    activePartition,
    stanceTypeFilter,
    priceImplFilter,
    attributionFilter,
    rowSearch,
  ]);

  // Visible columns for Tab 2 based on preset or custom group toggles
  const visibleSampleColumns = useMemo(() => {
    if (columns.length === 0) return [];
    const pinNames = new Set(['product_code', 'product_name', 'dt']);

    if (columnPreset === 'all') return columns;

    if (columnPreset === 'custom') {
      if (customGroupIds.length === 0) return columns.filter((c) => c.tier === 'core');
      const gSet = new Set(customGroupIds);
      return columns.filter((c) => pinNames.has(c.name) || gSet.has(c.group));
    }

    if (columnPreset === 'core_subjective') {
      const preferredNames = [
        'product_name',
        'product_code',
        'dt',
        'effective_trading_day',
        'stance_type',
        'price_implication',
        'conviction',
        'view_score',
        'statement',
        'horizon_group',
        'strategy_action',
        'institution',
        'analyst_id',
        'analyst_name',
        'attribution_kind',
        'cited_source_name',
        'quote',
      ];
      const byName = new Map(columns.map((c) => [c.name, c]));
      const picked: ParquetColumnDef[] = [];
      for (const name of preferredNames) {
        const found = byName.get(name);
        if (found) picked.push(found);
      }
      if (picked.length >= 6) return picked;
      return columns.filter((c) => c.tier === 'core');
    }

    if (columnPreset === 'strategy') {
      return columns.filter(
        (c) =>
          pinNames.has(c.name) ||
          c.group.includes('strategy') ||
          c.group.includes('horizon') ||
          c.group.includes('stance') ||
          c.group.includes('view') ||
          c.name.includes('strategy') ||
          c.name.includes('option') ||
          c.name.includes('target') ||
          c.name.includes('horizon') ||
          c.name.includes('price_implication'),
      );
    }

    if (columnPreset === 'time_pit') {
      return columns.filter(
        (c) =>
          pinNames.has(c.name) ||
          c.group.includes('time') ||
          c.group.includes('pit') ||
          c.group.includes('horizon') ||
          c.name === 'effective_trading_day' ||
          c.name.includes('horizon') ||
          c.name === 'price_implication' ||
          c.name === 'statement',
      );
    }

    if (columnPreset === 'evidence') {
      return columns.filter(
        (c) =>
          pinNames.has(c.name) ||
          c.group.includes('evidence') ||
          c.group.includes('attribution') ||
          c.group.includes('source'),
      );
    }

    return columns;
  }, [columns, columnPreset, customGroupIds]);

  const toggleCustomGroup = (gid: string) => {
    setColumnPreset('custom');
    setCustomGroupIds((prev) =>
      prev.includes(gid) ? prev.filter((id) => id !== gid) : [...prev, gid],
    );
  };

  const hasRowFilters = Boolean(
    selectedPartitionKey !== 'all' ||
      stanceTypeFilter ||
      priceImplFilter ||
      attributionFilter ||
      rowSearch.trim(),
  );

  const resetRowFilters = () => {
    setSelectedPartitionKey('all');
    setStanceTypeFilter('');
    setPriceImplFilter('');
    setAttributionFilter('');
    setRowSearch('');
  };

  const summary = data?.dataset_summary;
  const delivery = data?.delivery;
  const admissionRate =
    summary && summary.total_latest_views > 0
      ? summary.admitted_views / summary.total_latest_views
      : null;

  return (
    <div className="mx-auto max-w-[1460px] space-y-4 p-5">
      {/* Top Hero Summary Banner */}
      <section className="paper-hero p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="min-w-0 flex-1 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
              <h1 className="font-serif-paper m-0 text-[20px] font-bold text-[#111827]">
                {data?.dataset_name || 'cn-futures-views-extra'} · 主观观点 Parquet 导出规范与真实样板
              </h1>
              {data?.schema_version && (
                <span className="font-mono-num rounded-[3px] border border-[#1f2937] bg-[#1f2937] px-2 py-0.5 text-[11px] font-semibold text-white">
                  {data.schema_version}
                </span>
              )}
              {summary?.compression && (
                <span className="font-mono-num rounded-[3px] border border-[#bfdbfe] bg-[#eff6ff] px-2 py-0.5 text-[11px] font-semibold uppercase text-[#1d4ed8]">
                  {summary.compression}
                </span>
              )}
              <span className="rounded-[3px] border border-[#bbf7d0] bg-[#f0fdf4] px-2 py-0.5 text-[11px] font-semibold text-[#15803d]">
                品种 × 业务日分区
              </span>
            </div>

            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-[#4b5563]">
              {delivery && (
                <>
                  <span className="inline-flex items-center gap-1.5">
                    <Server className="h-3.5 w-3.5 text-[#1f2937]" />
                    <span>同步目标：</span>
                    <code className="font-mono-num rounded border border-[#dfe3e8] bg-[#f4f5f7] px-1.5 py-0.5 text-[11.5px] font-semibold text-[#111827]">
                      ssh {delivery.ssh_alias} ({delivery.host_ip})
                    </code>
                  </span>
                  <span className="inline-flex items-center gap-1.5">
                    <FolderTree className="h-3.5 w-3.5 text-[#1f2937]" />
                    <span>分区路径：</span>
                    <code className="font-mono-num rounded border border-[#dfe3e8] bg-[#fcfcfb] px-1.5 py-0.5 text-[11.5px] text-[#111827]">
                      {delivery.partition_pattern}
                    </code>
                    <CopyButton text={delivery.partition_pattern} label="复制" compact />
                  </span>
                </>
              )}
            </div>

            {data?.generated_at && (
              <p className="text-[11px] text-[#6b7280]">
                数据集：<code className="font-mono-num font-semibold text-[#111827]">{data.dataset_name || 'cn-futures-views-extra'}</code>
                {' · '}样板构建时间：<span className="font-mono-num">{fmtTimestamp(data.generated_at)}</span>
                {' · '}数据来源：商品期货研报最新已准入主观观点（只读采样，已脱敏无凭据）
              </p>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {summary?.sample_parquet_url && (
              <a
                href={summary.sample_parquet_url}
                download="cn-futures-views-extra-sample.parquet"
                className="inline-flex items-center gap-1.5 rounded-[4px] bg-[#1f2937] px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-[#111827]"
              >
                <Download className="h-3.5 w-3.5" />
                下载真实样板 .parquet
                <span className="font-mono-num ml-0.5 rounded bg-white/15 px-1.5 py-0.5 text-[10.5px]">
                  {fmtBytes(summary.sample_parquet_bytes)}
                </span>
              </a>
            )}
            <button
              type="button"
              onClick={() => setSnippetsModalOpen(true)}
              disabled={snippets.length === 0}
              className="inline-flex items-center gap-1.5 rounded-[4px] border border-[#c4cbd4] bg-white px-3 py-2 text-xs font-semibold text-[#1f2937] transition hover:border-[#1f2937] hover:bg-[#f4f5f7] disabled:opacity-40"
            >
              <Code2 className="h-3.5 w-3.5" /> DuckDB / Python 读取代码
            </button>
          </div>
        </div>

        {/* KPI Metric Strip */}
        {summary && (
          <div className="mt-4 grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-6">
            <div className="paper-subbox px-3 py-2.5">
              <div className="text-[11px] text-[#6b7280]">标准列总数</div>
              <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#111827]">
                {fmtInt(columns.length || summary.column_count)}
              </div>
              <div className="mt-0.5 text-[10.5px] text-[#6b7280]">
                {groups.length} 分组 · 核心 {tierCounts.core || 0} · 标准 {tierCounts.standard || 0}
              </div>
            </div>

            <div className="paper-subbox px-3 py-2.5">
              <div className="text-[11px] text-[#6b7280]">全库最新主观观点</div>
              <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#111827]">
                {fmtInt(summary.total_latest_views)}
              </div>
              <div className="mt-0.5 text-[10.5px] text-[#6b7280]">digest_v2_latest_runs</div>
            </div>

            <div className="paper-subbox px-3 py-2.5">
              <div className="text-[11px] text-[#6b7280]">已准入观点 (admitted)</div>
              <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#15803d]">
                {fmtInt(summary.admitted_views)}
              </div>
              <div className="mt-0.5 text-[10.5px] text-[#6b7280]">
                准入占比 {fmtPct(admissionRate, 1)}
              </div>
            </div>

            <div className="paper-subbox px-3 py-2.5">
              <div className="text-[11px] text-[#6b7280]">覆盖研报总数</div>
              <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#111827]">
                {fmtInt(summary.total_reports)}
              </div>
              <div className="mt-0.5 text-[10.5px] text-[#6b7280]">持续增量提取中</div>
            </div>

            <div className="paper-subbox px-3 py-2.5">
              <div className="text-[11px] text-[#6b7280]">规范品种数</div>
              <div className="font-mono-num mt-0.5 text-[17px] font-bold text-[#111827]">
                {fmtInt(summary.canonical_products)}
              </div>
              <div className="mt-0.5 text-[10.5px] text-[#6b7280]">
                样板含 {samplePartitions.length} 个分区
              </div>
            </div>

            <div className="paper-subbox px-3 py-2.5">
              <div className="text-[11px] text-[#6b7280]">业务日期跨度 (dt)</div>
              <div className="font-mono-num mt-1 text-[12.5px] font-bold text-[#111827]">
                {summary.date_range?.[0] || '—'}
              </div>
              <div className="font-mono-num text-[11px] text-[#4b5563]">
                → {summary.date_range?.[1] || '—'}
              </div>
            </div>
          </div>
        )}
      </section>

      {/* Loading / Error states */}
      {previewQuery.isLoading && (
        <div className="paper-card flex items-center justify-center gap-2 p-12 text-sm text-[#6b7280]">
          <RefreshCw className="h-4 w-4 animate-spin" />
          正在加载 Parquet 规范与真实样板数据…
        </div>
      )}

      {previewQuery.isError && (
        <div className="rounded-[6px] border border-[#fecaca] bg-[#fef2f2] p-5 text-xs text-[#b91c1c]">
          <div className="font-semibold">Parquet 样板数据暂未就绪或加载失败</div>
          <p className="mt-1 opacity-90">{(previewQuery.error as Error)?.message}</p>
          <button
            type="button"
            onClick={() => previewQuery.refetch()}
            className="mt-2.5 inline-flex items-center gap-1 rounded-[4px] border border-[#fecaca] bg-white px-2.5 py-1 font-semibold text-[#b91c1c] hover:bg-[#fef2f2]"
          >
            <RefreshCw className="h-3.5 w-3.5" /> 重新加载
          </button>
        </div>
      )}

      {data && (
        <>
          {/* Segmented Section Tabs */}
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="inline-flex flex-wrap items-center gap-1 rounded-[5px] border border-[#dfe3e8] bg-[#f4f5f7] p-1">
              <button
                type="button"
                onClick={() => setActiveTab('schema')}
                className={`inline-flex items-center gap-1.5 rounded-[4px] border px-3.5 py-1.5 text-[12.5px] font-semibold transition ${
                  activeTab === 'schema'
                    ? 'border-[#c4cbd4] bg-white text-[#111827] shadow-2xs'
                    : 'border-transparent text-[#4b5563] hover:text-[#111827]'
                }`}
              >
                <Layers className="h-3.5 w-3.5" />
                列格式字典
                <span className="font-mono-num rounded bg-[#f4f5f7] px-1.5 py-0.5 text-[10.5px] text-[#4b5563]">
                  {columns.length} 列
                </span>
              </button>

              <button
                type="button"
                onClick={() => setActiveTab('samples')}
                className={`inline-flex items-center gap-1.5 rounded-[4px] border px-3.5 py-1.5 text-[12.5px] font-semibold transition ${
                  activeTab === 'samples'
                    ? 'border-[#c4cbd4] bg-white text-[#111827] shadow-2xs'
                    : 'border-transparent text-[#4b5563] hover:text-[#111827]'
                }`}
              >
                <Table2 className="h-3.5 w-3.5" />
                真实样板数据预览
                <span className="font-mono-num rounded bg-[#f4f5f7] px-1.5 py-0.5 text-[10.5px] text-[#4b5563]">
                  {sampleRows.length} 行
                </span>
              </button>

              <button
                type="button"
                onClick={() => setActiveTab('delivery')}
                className={`inline-flex items-center gap-1.5 rounded-[4px] border px-3.5 py-1.5 text-[12.5px] font-semibold transition ${
                  activeTab === 'delivery'
                    ? 'border-[#c4cbd4] bg-white text-[#111827] shadow-2xs'
                    : 'border-transparent text-[#4b5563] hover:text-[#111827]'
                }`}
              >
                <FolderTree className="h-3.5 w-3.5" />
                分区结构与 agent_dev 同步
                <span className="font-mono-num rounded bg-[#eff6ff] px-1.5 py-0.5 text-[10.5px] text-[#1d4ed8]">
                  {delivery?.ssh_alias || 'agent_dev'}
                </span>
              </button>
            </div>

            <div className="text-[11.5px] text-[#6b7280]">
              {activeTab === 'schema' && (
                <span>
                  当前展示 <strong className="font-mono-num text-[#111827]">{filteredColumns.length}</strong> /{' '}
                  {columns.length} 列
                </span>
              )}
              {activeTab === 'samples' && (
                <span>
                  当前筛选 <strong className="font-mono-num text-[#111827]">{filteredRows.length}</strong> /{' '}
                  {sampleRows.length} 条真实观点 · 点击任意行查看完整字段明细
                </span>
              )}
              {activeTab === 'delivery' && (
                <span>支持持续提取增量刷新 · 原子发布 manifest-last 规范</span>
              )}
            </div>
          </div>

          {/* ================= TAB 1: COLUMN SCHEMA DICTIONARY ================= */}
          {activeTab === 'schema' && (
            <section className="space-y-3">
              {/* Filter Card */}
              <div className="paper-card space-y-3 p-4">
                <div className="flex flex-wrap items-center gap-2.5">
                  <div className="relative min-w-[240px] flex-1">
                    <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-[#6b7280]" />
                    <input
                      type="text"
                      value={schemaSearch}
                      onChange={(e) => setSchemaSearch(e.target.value)}
                      placeholder="搜索列名、中文名、PG 映射字段、枚举值或语义说明…"
                      className="w-full rounded-[4px] border border-[#c4cbd4] bg-white py-1.5 pr-8 pl-8 text-xs text-[#111827] placeholder-[#9ca3af] focus:border-[#1f2937] focus:outline-none"
                    />
                    {schemaSearch && (
                      <button
                        type="button"
                        onClick={() => setSchemaSearch('')}
                        className="absolute top-1/2 right-2 -translate-y-1/2 text-[#6b7280] hover:text-[#111827]"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>

                  {/* Tier Filter */}
                  <div className="inline-flex items-center gap-0.5 rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5 text-[11.5px]">
                    {(
                      [
                        ['all', '全部层级'],
                        ['core', '核心 core'],
                        ['standard', '标准 standard'],
                      ] as const
                    ).map(([tierVal, label]) => (
                      <button
                        key={tierVal}
                        type="button"
                        onClick={() => setSelectedTier(tierVal)}
                        className={`rounded-[3px] border px-2.5 py-1 font-semibold transition ${
                          selectedTier === tierVal
                            ? 'border-[#c4cbd4] bg-white text-[#111827]'
                            : 'border-transparent text-[#4b5563] hover:text-[#111827]'
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>

                  {/* Nullable Filter */}
                  <div className="inline-flex items-center gap-0.5 rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5 text-[11.5px]">
                    {(
                      [
                        ['all', '全部可空性'],
                        ['not_null', 'NOT NULL'],
                        ['nullable', '可空 NULL'],
                      ] as const
                    ).map(([nv, label]) => (
                      <button
                        key={nv}
                        type="button"
                        onClick={() => setNullableFilter(nv)}
                        className={`rounded-[3px] border px-2 py-1 font-semibold transition ${
                          nullableFilter === nv
                            ? 'border-[#c4cbd4] bg-white text-[#111827]'
                            : 'border-transparent text-[#4b5563] hover:text-[#111827]'
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>

                {/* Group Filter Pills */}
                <div className="flex flex-wrap items-center gap-1.5">
                  <button
                    type="button"
                    onClick={() => setSelectedGroup('all')}
                    className={`rounded-[4px] border px-2.5 py-1 text-xs font-semibold transition ${
                      selectedGroup === 'all'
                        ? 'border-[#1f2937] bg-[#1f2937] text-white'
                        : 'border-[#dfe3e8] bg-[#fcfcfb] text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]'
                    }`}
                  >
                    全部分组 <span className="font-mono-num opacity-75">({columns.length})</span>
                  </button>
                  {groups.map((g) => (
                    <button
                      key={g.id}
                      type="button"
                      onClick={() => setSelectedGroup(g.id)}
                      className={`rounded-[4px] border px-2.5 py-1 text-xs font-semibold transition ${
                        selectedGroup === g.id
                          ? 'border-[#1f2937] bg-[#1f2937] text-white'
                          : 'border-[#dfe3e8] bg-[#fcfcfb] text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]'
                      }`}
                    >
                      {g.label}{' '}
                      <span className="font-mono-num opacity-75">({groupCounts.get(g.id) || 0})</span>
                    </button>
                  ))}
                </div>

                {selectedGroup !== 'all' && groupMap.get(selectedGroup) && (
                  <div className="rounded-[4px] border border-[#dfe3e8] bg-[#fcfcfb] px-3 py-2 text-xs text-[#374151]">
                    <span className="font-bold text-[#111827]">
                      {groupMap.get(selectedGroup)?.label}：
                    </span>
                    {groupMap.get(selectedGroup)?.description}
                  </div>
                )}
              </div>

              {/* Schema Dictionary Table */}
              <div className="paper-card overflow-hidden">
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-xs">
                    <thead>
                      <tr className="border-b border-[#c4cbd4] bg-[#f4f5f7] text-[11px] font-bold tracking-wide text-[#374151]">
                        <th className="w-10 px-3 py-2.5 text-center">#</th>
                        <th className="min-w-[205px] px-3 py-2.5">列名 / 层级标识</th>
                        <th className="min-w-[140px] px-3 py-2.5">中文名 & 分组</th>
                        <th className="min-w-[165px] px-3 py-2.5">Arrow / Parquet 类型</th>
                        <th className="min-w-[145px] px-3 py-2.5">填充率 (全库 / 样板)</th>
                        <th className="min-w-[215px] px-3 py-2.5">枚举值 / 样板示例</th>
                        <th className="min-w-[270px] px-3 py-2.5">PG 来源映射 & 语义说明</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#eaedf0]">
                      {filteredColumns.map((col, idx) => {
                        const grp = groupMap.get(col.group);
                        const tierInfo = TIER_META[col.tier] || {
                          label: col.tier,
                          badgeClass: 'border-[#dfe3e8] bg-[#f4f5f7] text-[#4b5563]',
                        };
                        const enums = col.enum_values || [];

                        return (
                          <tr
                            key={col.name}
                            className="align-top transition hover:bg-[#fcfcfb]"
                          >
                            <td className="font-mono-num px-3 py-3 text-center text-[11px] text-[#9ca3af]">
                              {idx + 1}
                            </td>

                            {/* Column Name + Badges */}
                            <td className="px-3 py-3">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <code className="font-mono-num text-[12.5px] font-bold text-[#111827]">
                                  {col.name}
                                </code>
                                {col.partition_key && (
                                  <span className="rounded-[3px] border border-[#bfdbfe] bg-[#eff6ff] px-1.5 py-0.5 text-[10px] font-bold text-[#1d4ed8]">
                                    分区键
                                  </span>
                                )}
                              </div>
                              <div className="mt-1.5 flex flex-wrap items-center gap-1">
                                <span
                                  className={`rounded-[3px] border px-1.5 py-0.5 text-[10px] font-semibold ${tierInfo.badgeClass}`}
                                >
                                  {tierInfo.label}
                                </span>
                                <span
                                  className={`font-mono-num rounded-[3px] border px-1.5 py-0.5 text-[10px] font-semibold ${
                                    col.nullable
                                      ? 'border-[#dfe3e8] bg-white text-[#6b7280]'
                                      : 'border-[#fecaca] bg-[#fef2f2] text-[#b91c1c]'
                                  }`}
                                >
                                  {col.nullable ? 'NULL' : 'NOT NULL'}
                                </span>
                              </div>
                            </td>

                            {/* CN Label & Group */}
                            <td className="px-3 py-3">
                              <div className="font-semibold text-[#111827]">{col.cn_label}</div>
                              <div className="mt-1">
                                <button
                                  type="button"
                                  onClick={() => setSelectedGroup(col.group)}
                                  className="rounded-[3px] border border-[#dfe3e8] bg-[#f4f5f7] px-1.5 py-0.5 text-[10.5px] font-medium text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]"
                                >
                                  {grp?.label || col.group}
                                </button>
                              </div>
                            </td>

                            {/* Arrow / Parquet Physical Type */}
                            <td className="px-3 py-3">
                              <span
                                className={`font-mono-num inline-block rounded-[3px] border px-1.5 py-0.5 text-[11px] font-semibold ${arrowTypeBadgeClass(col.arrow_type)}`}
                              >
                                {col.arrow_type}
                              </span>
                              <div className="font-mono-num mt-1 text-[10.5px] text-[#6b7280]">
                                {col.parquet_physical}
                              </div>
                            </td>

                            {/* Fill Rates */}
                            <td className="px-3 py-3">
                              <div className="space-y-1.5">
                                <FillRateBar rate={col.live_fill_rate} label="全库" tone="dark" />
                                <FillRateBar rate={col.sample_fill_rate} label="样板" tone="blue" />
                              </div>
                            </td>

                            {/* Enum Values / Example Value */}
                            <td className="px-3 py-3">
                              {enums.length > 0 && (
                                <div className="mb-1.5 flex flex-wrap gap-1">
                                  {enums.slice(0, 6).map((ev) => (
                                    <span
                                      key={ev}
                                      className="font-mono-num rounded-[3px] border border-[#dfe3e8] bg-[#f4f5f7] px-1.5 py-0.5 text-[10px] text-[#374151]"
                                    >
                                      {ev}
                                    </span>
                                  ))}
                                  {enums.length > 6 && (
                                    <span
                                      className="rounded-[3px] border border-[#dfe3e8] bg-white px-1.5 py-0.5 text-[10px] text-[#6b7280]"
                                      title={enums.join(', ')}
                                    >
                                      +{enums.length - 6} 项
                                    </span>
                                  )}
                                </div>
                              )}
                              {!isEmptyVal(col.example_value) ? (
                                <div
                                  className="font-mono-num max-w-[230px] truncate rounded-[3px] border border-[#e5e7eb] bg-[#fcfcfb] px-2 py-1 text-[11px] text-[#374151]"
                                  title={formatCellText(col.example_value)}
                                >
                                  {formatCellText(col.example_value)}
                                </div>
                              ) : (
                                <span className="font-mono-num text-[11px] text-[#9ca3af]">
                                  示例：null
                                </span>
                              )}
                            </td>

                            {/* PG Source & Description */}
                            <td className="px-3 py-3">
                              {col.pg_source && (
                                <div className="font-mono-num mb-1 inline-block rounded-[3px] border border-[#e5e7eb] bg-[#f8f8f6] px-1.5 py-0.5 text-[10.5px] text-[#374151]">
                                  {col.pg_source}
                                </div>
                              )}
                              <p className="m-0 text-[12px] leading-relaxed text-[#374151]">
                                {col.description}
                              </p>
                            </td>
                          </tr>
                        );
                      })}

                      {filteredColumns.length === 0 && (
                        <tr>
                          <td colSpan={7} className="p-10 text-center text-sm text-[#6b7280]">
                            没有匹配当前筛选条件的列定义。
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          )}

          {/* ================= TAB 2: LIVE SAMPLE ROWS EXPLORER ================= */}
          {activeTab === 'samples' && (
            <section className="space-y-3">
              {/* Partition Chips Card */}
              <div className="paper-card space-y-3 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-bold text-[#111827]">
                    <Database className="h-3.5 w-3.5 text-[#1f2937]" />
                    按真实分区筛选（product × dt）
                  </div>
                  {activePartition && (
                    <div className="flex items-center gap-1.5">
                      <code className="font-mono-num rounded-[3px] border border-[#bfdbfe] bg-[#eff6ff] px-2 py-0.5 text-[11px] text-[#1d4ed8]">
                        {activePartition.path}
                      </code>
                      <CopyButton text={activePartition.path} label="复制路径" compact />
                    </div>
                  )}
                </div>

                <div className="flex flex-wrap gap-1.5">
                  <button
                    type="button"
                    onClick={() => setSelectedPartitionKey('all')}
                    className={`rounded-[4px] border px-2.5 py-1 text-xs font-semibold transition ${
                      selectedPartitionKey === 'all'
                        ? 'border-[#1f2937] bg-[#1f2937] text-white'
                        : 'border-[#dfe3e8] bg-[#fcfcfb] text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]'
                    }`}
                  >
                    全部分区 <span className="font-mono-num opacity-80">({sampleRows.length})</span>
                  </button>
                  {samplePartitions.map((part) => {
                    const pKey = `${part.product_code}::${part.dt}`;
                    const active = selectedPartitionKey === pKey;
                    return (
                      <button
                        key={pKey}
                        type="button"
                        onClick={() => setSelectedPartitionKey(active ? 'all' : pKey)}
                        className={`inline-flex items-center gap-1.5 rounded-[4px] border px-2.5 py-1 text-xs font-semibold transition ${
                          active
                            ? 'border-[#1d4ed8] bg-[#eff6ff] text-[#1d4ed8]'
                            : 'border-[#dfe3e8] bg-white text-[#374151] hover:border-[#1f2937] hover:text-[#111827]'
                        }`}
                        title={part.path}
                      >
                        <span>{part.product_name}</span>
                        <span className="font-mono-num text-[10.5px] opacity-75">
                          {part.product_code} · {part.dt}
                        </span>
                        <span
                          className={`font-mono-num rounded px-1 text-[10px] ${
                            active
                              ? 'bg-[#1d4ed8] text-white'
                              : 'bg-[#f4f5f7] text-[#4b5563]'
                          }`}
                        >
                          {part.row_count}
                        </span>
                      </button>
                    );
                  })}
                </div>

                {/* Semantic Dropdown Filters */}
                <div className="flex flex-wrap items-center gap-2 border-t border-[#eef0f3] pt-3">
                  <div className="relative min-w-[200px] flex-1">
                    <Search className="pointer-events-none absolute top-1/2 left-2.5 h-3.5 w-3.5 -translate-y-1/2 text-[#6b7280]" />
                    <input
                      type="text"
                      value={rowSearch}
                      onChange={(e) => setRowSearch(e.target.value)}
                      placeholder="搜索观点正文、标题、机构或任意字段值…"
                      className="w-full rounded-[4px] border border-[#c4cbd4] bg-white py-1.5 pr-7 pl-8 text-xs text-[#111827] placeholder-[#9ca3af] focus:border-[#1f2937] focus:outline-none"
                    />
                  </div>

                  <select
                    value={stanceTypeFilter}
                    onChange={(e) => setStanceTypeFilter(e.target.value)}
                    className="rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 py-1.5 text-xs text-[#111827] focus:border-[#1f2937] focus:outline-none"
                  >
                    <option value="">观点类型：全部</option>
                    {rowFilterOptions.stanceTypes.map((st) => (
                      <option key={st} value={st}>
                        {STANCE_TYPE_LABELS[st] ? `${STANCE_TYPE_LABELS[st]} (${st})` : st}
                      </option>
                    ))}
                  </select>

                  <select
                    value={priceImplFilter}
                    onChange={(e) => setPriceImplFilter(e.target.value)}
                    className="rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 py-1.5 text-xs text-[#111827] focus:border-[#1f2937] focus:outline-none"
                  >
                    <option value="">价格方向：全部</option>
                    {rowFilterOptions.priceImpls.map((pi) => (
                      <option key={pi} value={pi}>
                        {stanceMeta(pi).label} ({pi})
                      </option>
                    ))}
                  </select>

                  <select
                    value={attributionFilter}
                    onChange={(e) => setAttributionFilter(e.target.value)}
                    className="rounded-[4px] border border-[#c4cbd4] bg-white px-2.5 py-1.5 text-xs text-[#111827] focus:border-[#1f2937] focus:outline-none"
                  >
                    <option value="">归属角色：全部</option>
                    {rowFilterOptions.attributions.map((at) => (
                      <option key={at} value={at}>
                        {ATTRIBUTION_LABELS[at]?.label || at}
                      </option>
                    ))}
                  </select>

                  {hasRowFilters && (
                    <button
                      type="button"
                      onClick={resetRowFilters}
                      className="inline-flex items-center gap-1 rounded-[4px] border border-[#fecaca] bg-[#fef2f2] px-2.5 py-1.5 text-xs font-semibold text-[#b91c1c] hover:bg-[#fee2e2]"
                    >
                      <X className="h-3.5 w-3.5" /> 重置筛选
                    </button>
                  )}
                </div>

                {/* Column Visibility Presets & Group Toggles */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[#eef0f3] pt-3">
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="inline-flex items-center gap-1 text-[11.5px] font-semibold text-[#4b5563]">
                      <Filter className="h-3.5 w-3.5" /> 展示列视图：
                    </span>
                    {(
                      [
                        ['core_subjective', '核心主观字段'],
                        ['strategy', '交易策略与点位'],
                        ['time_pit', '时间与 PIT'],
                        ['evidence', '引证与机构归属'],
                        ['all', `全部列 (${columns.length})`],
                      ] as const
                    ).map(([presetKey, label]) => (
                      <button
                        key={presetKey}
                        type="button"
                        onClick={() => setColumnPreset(presetKey)}
                        className={`rounded-[4px] border px-2.5 py-1 text-[11.5px] font-semibold transition ${
                          columnPreset === presetKey
                            ? 'border-[#1f2937] bg-[#1f2937] text-white'
                            : 'border-[#dfe3e8] bg-[#f4f5f7] text-[#4b5563] hover:border-[#1f2937] hover:text-[#111827]'
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>

                  <div className="flex flex-wrap items-center gap-1">
                    <span className="text-[11px] text-[#6b7280]">自定义分组：</span>
                    {groups.map((g) => {
                      const active = columnPreset === 'custom' && customGroupIds.includes(g.id);
                      return (
                        <button
                          key={g.id}
                          type="button"
                          onClick={() => toggleCustomGroup(g.id)}
                          className={`rounded-[3px] border px-2 py-0.5 text-[11px] font-medium transition ${
                            active
                              ? 'border-[#1d4ed8] bg-[#eff6ff] text-[#1d4ed8]'
                              : 'border-[#dfe3e8] bg-white text-[#6b7280] hover:border-[#1f2937] hover:text-[#111827]'
                          }`}
                        >
                          {g.label}
                        </button>
                      );
                    })}
                  </div>
                </div>
              </div>

              {/* Sample Rows Table */}
              <div className="paper-card overflow-hidden">
                <div className="flex items-center justify-between border-b border-[#dfe3e8] bg-[#fcfcfb] px-4 py-2 text-[11.5px] text-[#4b5563]">
                  <span>
                    当前显示 <strong className="font-mono-num text-[#111827]">{visibleSampleColumns.length}</strong> 列 ×{' '}
                    <strong className="font-mono-num text-[#111827]">{filteredRows.length}</strong> 行
                  </span>
                  <span className="text-[#6b7280]">点击任意一行打开完整字段抽屉与原始 JSON</span>
                </div>

                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-xs">
                    <thead>
                      <tr className="border-b border-[#c4cbd4] bg-[#f4f5f7] text-[11px] text-[#374151]">
                        <th className="sticky left-0 z-10 w-16 border-r border-[#dfe3e8] bg-[#f4f5f7] px-3 py-2.5 text-center font-bold">
                          明细
                        </th>
                        {visibleSampleColumns.map((col) => (
                          <th key={col.name} className="whitespace-nowrap px-3 py-2 font-bold">
                            <div className="text-[#111827]">{col.cn_label}</div>
                            <div className="font-mono-num text-[10px] font-normal text-[#6b7280]">
                              {col.name}
                            </div>
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-[#eaedf0]">
                      {filteredRows.map((row, rIdx) => (
                        <tr
                          key={`${strField(row, 'product_code')}-${strField(row, 'dt')}-${rIdx}`}
                          onClick={() => setInspectedRow({ row, idx: rIdx })}
                          className="cursor-pointer transition hover:bg-[#eff6ff]/60"
                        >
                          <td className="sticky left-0 z-10 border-r border-[#eef0f3] bg-white px-2.5 py-2.5 text-center">
                            <span className="inline-flex items-center gap-1 rounded-[3px] border border-[#c4cbd4] bg-[#fcfcfb] px-1.5 py-0.5 text-[10.5px] font-semibold text-[#1f2937]">
                              <FileText className="h-3 w-3" /> #{rIdx + 1}
                            </span>
                          </td>
                          {visibleSampleColumns.map((col) => (
                            <td key={col.name} className="px-3 py-2.5 align-middle">
                              <SemanticCell colName={col.name} value={row[col.name]} />
                            </td>
                          ))}
                        </tr>
                      ))}

                      {filteredRows.length === 0 && (
                        <tr>
                          <td
                            colSpan={visibleSampleColumns.length + 1}
                            className="p-10 text-center text-sm text-[#6b7280]"
                          >
                            当前筛选条件下没有匹配的样板观点行。
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          )}

          {/* ================= TAB 3: PARTITIONING, DELIVERY & QUERY GUIDE ================= */}
          {activeTab === 'delivery' && delivery && (
            <section className="space-y-4">
              {/* Delivery Target Summary Cards */}
              <div className="grid grid-cols-1 gap-3 md:grid-cols-2 xl:grid-cols-4">
                <div className="paper-card p-4">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#6b7280]">
                    <Server className="h-3.5 w-3.5 text-[#1f2937]" /> 远端主机（免密 SSH）
                  </div>
                  <div className="font-mono-num mt-1.5 text-sm font-bold text-[#111827]">
                    ssh {delivery.ssh_alias}
                  </div>
                  <div className="font-mono-num mt-0.5 text-xs text-[#4b5563]">
                    LAN IP: {delivery.host_ip}
                  </div>
                </div>

                <div className="paper-card p-4">
                  <div className="flex items-center justify-between gap-2 text-[11px] font-semibold text-[#6b7280]">
                    <span>远端目标根目录</span>
                    <CopyButton text={delivery.recommended_remote_root} compact />
                  </div>
                  <div className="font-mono-num mt-1.5 break-all text-xs font-bold text-[#1d4ed8]">
                    {delivery.recommended_remote_root}
                  </div>
                  <div className="mt-0.5 text-[11px] text-[#6b7280]">28T RAID 卷 · 数据集 {data?.dataset_name || 'cn-futures-views-extra'}</div>
                </div>

                <div className="paper-card p-4">
                  <div className="flex items-center justify-between gap-2 text-[11px] font-semibold text-[#6b7280]">
                    <span>Hive 分区路径模式</span>
                    <CopyButton text={delivery.partition_pattern} compact />
                  </div>
                  <div className="font-mono-num mt-1.5 break-all text-xs font-bold text-[#111827]">
                    {delivery.partition_pattern}
                  </div>
                  <div className="mt-0.5 text-[11px] text-[#6b7280]">
                    支持 DuckDB / PyArrow / Polars 分区裁剪
                  </div>
                </div>

                <div className="paper-card p-4">
                  <div className="flex items-center gap-1.5 text-[11px] font-semibold text-[#6b7280]">
                    <RefreshCw className="h-3.5 w-3.5 text-[#15803d]" /> 增量同步与原子发布
                  </div>
                  <div className="mt-1.5 text-xs font-semibold leading-relaxed text-[#111827]">
                    {delivery.sync_method}
                  </div>
                </div>
              </div>

              {/* Directory Tree + Continuous Extraction Notes */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                <div className="paper-card flex flex-col overflow-hidden">
                  <div className="flex items-center justify-between border-b border-[#dfe3e8] bg-[#fcfcfb] px-4 py-2.5">
                    <div className="flex items-center gap-2">
                      <Terminal className="h-4 w-4 text-[#1f2937]" />
                      <h2 className="m-0 text-xs font-bold text-[#111827]">
                        远端目录与分区树结构（agent_dev）
                      </h2>
                    </div>
                    <CopyButton text={delivery.directory_tree.join('\n')} label="复制目录树" compact />
                  </div>
                  <pre className="m-0 flex-1 overflow-x-auto bg-[#111827] p-4 font-mono text-[12px] leading-relaxed text-[#e5e7eb]">
                    {delivery.directory_tree.join('\n')}
                  </pre>
                </div>

                <div className="paper-card flex flex-col overflow-hidden">
                  <div className="flex items-center gap-2 border-b border-[#dfe3e8] bg-[#fcfcfb] px-4 py-2.5">
                    <Sparkles className="h-4 w-4 text-[#1d4ed8]" />
                    <h2 className="m-0 text-xs font-bold text-[#111827]">
                      持续提取（Continuous Extraction）增量更新机制
                    </h2>
                  </div>
                  <ol className="m-0 flex-1 space-y-2.5 p-4 text-xs leading-relaxed text-[#374151]">
                    {delivery.continuous_extraction_notes.map((note, idx) => (
                      <li key={idx} className="flex items-start gap-2.5">
                        <span className="font-mono-num mt-0.5 inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-full border border-[#c4cbd4] bg-[#f4f5f7] text-[10.5px] font-bold text-[#111827]">
                          {idx + 1}
                        </span>
                        <span className="flex-1">{note}</span>
                      </li>
                    ))}
                  </ol>
                </div>
              </div>

              {/* Design Decisions Cards */}
              {decisions.length > 0 && (
                <div className="space-y-2.5">
                  <div className="flex items-center gap-2 text-xs font-bold text-[#111827]">
                    <FileSpreadsheet className="h-4 w-4 text-[#1f2937]" />
                    关键架构与 Schema 设计决策
                  </div>
                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    {decisions.map((d, idx) => (
                      <div key={idx} className="paper-card flex flex-col justify-between p-4">
                        <div>
                          <h3 className="m-0 text-[13px] font-bold text-[#111827]">{d.title}</h3>
                          <div className="mt-2 rounded-[4px] border border-[#bfdbfe] bg-[#eff6ff] px-2.5 py-1.5 text-xs font-semibold text-[#1d4ed8]">
                            推荐方案：{d.recommendation}
                          </div>
                          <p className="mt-2 mb-0 text-xs leading-relaxed text-[#4b5563]">
                            {d.rationale}
                          </p>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Copyable Query Snippets */}
              {snippets.length > 0 && (
                <div className="paper-card overflow-hidden">
                  <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#dfe3e8] bg-[#fcfcfb] px-4 py-2.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <Code2 className="h-4 w-4 text-[#1f2937]" />
                      <h2 className="m-0 text-xs font-bold text-[#111827]">
                        下游消费读取示例（零转换直读分区 Parquet）
                      </h2>
                      <div className="inline-flex rounded-[4px] border border-[#dfe3e8] bg-[#f4f5f7] p-0.5">
                        {snippets.map((s, idx) => (
                          <button
                            key={s.title}
                            type="button"
                            onClick={() => setDeliverySnippetIdx(idx)}
                            className={`rounded-[3px] border px-2.5 py-0.5 text-[11.5px] font-semibold transition ${
                              deliverySnippetIdx === idx
                                ? 'border-[#c4cbd4] bg-white text-[#111827]'
                                : 'border-transparent text-[#4b5563] hover:text-[#111827]'
                            }`}
                          >
                            {s.title}
                          </button>
                        ))}
                      </div>
                    </div>
                    {snippets[deliverySnippetIdx] && (
                      <CopyButton text={snippets[deliverySnippetIdx].code} label="复制代码" compact />
                    )}
                  </div>
                  {snippets[deliverySnippetIdx] && (
                    <pre className="m-0 overflow-x-auto bg-[#111827] p-4 font-mono text-[12px] leading-relaxed text-[#f3f4f6]">
                      {snippets[deliverySnippetIdx].code}
                    </pre>
                  )}
                </div>
              )}
            </section>
          )}
        </>
      )}

      {/* Row Detail Slide-Over Drawer */}
      <RowDetailDrawer
        row={inspectedRow?.row || null}
        rowIndex={inspectedRow?.idx ?? 0}
        columns={columns}
        groups={groups}
        onClose={() => setInspectedRow(null)}
      />

      {/* Quick Query Snippets Modal */}
      <QuerySnippetsModal
        open={snippetsModalOpen}
        onClose={() => setSnippetsModalOpen(false)}
        snippets={snippets}
        sampleParquetUrl={summary?.sample_parquet_url || '/parquet-spec/sample_subjective_views.parquet'}
        remoteRoot={delivery?.recommended_remote_root || '/mnt/Data/fanghaizhou/cn-futures-views-extra'}
      />
    </div>
  );
}
