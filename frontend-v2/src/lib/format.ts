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
      badgeClass: 'bg-rose-50 text-rose-700 border-rose-200',
      bgCell: 'bg-rose-500',
      textColor: 'text-rose-600',
    };
  }
  if (s === 'bearish' || s === 'down' || s === '偏空' || s === '看空') {
    return {
      label: '偏空',
      badgeClass: 'bg-emerald-50 text-emerald-700 border-emerald-200',
      bgCell: 'bg-emerald-500',
      textColor: 'text-emerald-600',
    };
  }
  if (s === 'range' || s === 'oscillate' || s === '震荡') {
    return {
      label: '震荡',
      badgeClass: 'bg-amber-50 text-amber-700 border-amber-200',
      bgCell: 'bg-amber-400',
      textColor: 'text-amber-600',
    };
  }
  if (s === 'two_sided' || s === 'mixed' || s === '分歧' || s === '多空分歧') {
    return {
      label: s === 'mixed' ? '多空分歧' : '双向分歧',
      badgeClass: 'bg-purple-50 text-purple-700 border-purple-200',
      bgCell: 'bg-purple-400',
      textColor: 'text-purple-600',
    };
  }
  if (s === 'descriptive_only' || s === 'context_only') {
    return {
      label: '仅陈述',
      badgeClass: 'bg-sky-50 text-sky-700 border-sky-200',
      bgCell: 'bg-sky-300',
      textColor: 'text-sky-600',
    };
  }
  if (s === 'neutral' || s === '中性') {
    return {
      label: '中性',
      badgeClass: 'bg-slate-100 text-slate-600 border-slate-200',
      bgCell: 'bg-slate-300',
      textColor: 'text-slate-600',
    };
  }
  if (s === 'none') {
    return {
      label: '仅风险',
      badgeClass: 'bg-slate-100 text-slate-600 border-slate-200',
      bgCell: 'bg-slate-300',
      textColor: 'text-slate-600',
    };
  }
  if (s === 'unknown' || s === '') {
    return {
      label: '未定',
      badgeClass: 'bg-slate-100 text-slate-500 border-slate-200',
      bgCell: 'bg-slate-200',
      textColor: 'text-slate-500',
    };
  }
  return {
    label: stance || '未定',
    badgeClass: 'bg-slate-100 text-slate-500 border-slate-200',
    bgCell: 'bg-slate-200',
    textColor: 'text-slate-500',
  };
}

export function dateOffsetDays(baseIso: string, deltaDays: number): string {
  const dt = baseIso ? new Date(`${baseIso}T00:00:00Z`) : new Date();
  if (Number.isNaN(dt.getTime())) return '';
  dt.setUTCDate(dt.getUTCDate() + deltaDays);
  return dt.toISOString().slice(0, 10);
}
