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

export function dateOffsetDays(baseIso: string, deltaDays: number): string {
  const dt = baseIso ? new Date(`${baseIso}T00:00:00Z`) : new Date();
  if (Number.isNaN(dt.getTime())) return '';
  dt.setUTCDate(dt.getUTCDate() + deltaDays);
  return dt.toISOString().slice(0, 10);
}
