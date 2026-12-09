export function fmtInt(n: number | bigint | undefined | null): string {
  if (n === undefined || n === null) return '—';
  return Number(n).toLocaleString('zh-CN');
}

export function fmtNum(n: number | undefined | null, digits = 2): string {
  if (n === undefined || n === null || Number.isNaN(n)) return '—';
  return n.toFixed(digits);
}

export function fmtSigned(n: number | undefined | null, digits = 2): string {
  if (n === undefined || n === null || Number.isNaN(n)) return '—';
  const sign = n > 0 ? '+' : '';
  return `${sign}${n.toFixed(digits)}`;
}

export function fmtPct(n: number | undefined | null, digits = 1): string {
  if (n === undefined || n === null || Number.isNaN(n)) return '—';
  return `${(n * 100).toFixed(digits)}%`;
}

export function stanceMeta(stance: string | undefined): {
  label: string;
  badgeClass: string;
  bgCell: string;
  textColor: string;
} {
  const s = (stance || '').toLowerCase();
  if (s === 'bullish' || s === 'up' || s === '偏多' || s === '看多') {
    return {
      label: '偏多',
      badgeClass: 'bg-[#f0fdf4] text-[#15803d] border-[#bbf7d0]',
      bgCell: 'bg-[#15803d]',
      textColor: 'text-[#15803d]',
    };
  }
  if (s === 'bearish' || s === 'down' || s === '偏空' || s === '看空') {
    return {
      label: '偏空',
      badgeClass: 'bg-[#fef2f2] text-[#b91c1c] border-[#fecaca]',
      bgCell: 'bg-[#b91c1c]',
      textColor: 'text-[#b91c1c]',
    };
  }
  if (s === 'range' || s === 'oscillate' || s === '震荡') {
    return {
      label: '震荡',
      badgeClass: 'bg-[#fefce8] text-[#a16207] border-[#fde68a]',
      bgCell: 'bg-[#a16207]',
      textColor: 'text-[#a16207]',
    };
  }
  if (s === 'two_sided' || s === 'mixed' || s === '分歧' || s === '多空分歧') {
    return {
      label: s === 'mixed' ? '多空分歧' : '双向分歧',
      badgeClass: 'bg-[#f5f3ff] text-[#6d28d9] border-[#ddd6fe]',
      bgCell: 'bg-[#6d28d9]',
      textColor: 'text-[#6d28d9]',
    };
  }
  if (s === 'descriptive_only' || s === 'context_only') {
    return {
      label: '仅陈述',
      badgeClass: 'bg-[#f0f9ff] text-[#0369a1] border-[#bae6fd]',
      bgCell: 'bg-[#0369a1]',
      textColor: 'text-[#0369a1]',
    };
  }
  if (s === 'neutral' || s === '中性') {
    return {
      label: '中性',
      badgeClass: 'bg-[#f4f5f7] text-[#4b5563] border-[#dfe3e8]',
      bgCell: 'bg-[#6b7280]',
      textColor: 'text-[#4b5563]',
    };
  }
  if (s === 'none') {
    return {
      label: '仅风险',
      badgeClass: 'bg-[#f4f5f7] text-[#4b5563] border-[#dfe3e8]',
      bgCell: 'bg-[#6b7280]',
      textColor: 'text-[#4b5563]',
    };
  }
  if (s === 'unknown' || s === '') {
    return {
      label: '未定',
      badgeClass: 'bg-[#f4f5f7] text-[#6b7280] border-[#dfe3e8]',
      bgCell: 'bg-[#9ca3af]',
      textColor: 'text-[#6b7280]',
    };
  }
  return {
    label: stance || '未定',
    badgeClass: 'bg-[#f4f5f7] text-[#6b7280] border-[#dfe3e8]',
    bgCell: 'bg-[#9ca3af]',
    textColor: 'text-[#6b7280]',
  };
}

export function viewPriceMeta(view: {
  effectivePriceImplication?: string;
  priceEvidenceStatus?: string;
  priceImplication?: string;
  direction?: string;
  reviewStatus?: string;
}) {
  const holdLabels: Record<string, string> = {
    disputed: '价格判断有冲突',
    unproven_product: '品种归属待核对',
    no_price_evidence: '无已核实价格证据',
    unproven: '价格判断待核实',
  };
  const hold = holdLabels[view.priceEvidenceStatus || ''];
  if (hold) return { ...stanceMeta('unknown'), label: hold };
  if (view.effectivePriceImplication) return stanceMeta(view.effectivePriceImplication);
  // An older server does not send diagnostic-aware display fields.
  if (view.reviewStatus !== 'verified' && view.reviewStatus !== 'code_validated') {
    return stanceMeta('unknown');
  }
  return stanceMeta(view.priceImplication || view.direction);
}

export function dateOffsetDays(baseIso: string, deltaDays: number): string {
  const dt = baseIso ? new Date(`${baseIso}T00:00:00Z`) : new Date();
  if (Number.isNaN(dt.getTime())) return '';
  dt.setUTCDate(dt.getUTCDate() + deltaDays);
  return dt.toISOString().slice(0, 10);
}

export function horizonLabel(view: {
  horizonGroup: string; horizonBucket: string; timeReferenceRole: string; timeReferenceText: string; timeGranularity: string;
}): string {
  if (view.timeReferenceRole === 'lookback') return `回顾 · ${view.timeReferenceText}`;
  const group = view.horizonGroup || view.horizonBucket;
  const label = ({ short_term: '短期', medium_term: '中期', long_term: '长期' } as Record<string, string>)[group];
  const ref = view.timeReferenceRole === 'outlook' ? view.timeReferenceText : '';
  if (!label && ref) return `${ref} · 展望期限未明`;
  if (!label && view.timeGranularity !== 'unspecified' && view.timeReferenceText) return `${view.timeReferenceText} · 时间含义待核`;
  if (!label && view.horizonBucket === 'daily') return '原标单日 · 期限待核';
  if (!label) return '期限未说明';
  return ref && ref !== label ? `${label} · ${ref}` : label;
}

export const reviewLabels: Record<string, string> = {
  verified: '模型复核通过', code_validated: '程序校验通过', needs_code_repair: '程序校验待修',
  needs_revision: '复核待修', rejected: '已拒绝', review_required: '待复核', pending: '待处理',
};
export const convictionLabels: Record<string, string> = {
  strong: '强', moderate: '中等', hedged: '有保留', unknown: '未说明',
};
export const actionLabels: Record<string, string> = {
  long: '做多', short: '做空', reduce: '减仓', hold: '持有', wait_and_see: '观望',
  range_trade: '区间交易', spread: '价差交易', none: '未给操作建议',
};
