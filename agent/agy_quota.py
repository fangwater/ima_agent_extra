"""Read the remaining Gemini allowance from `agy usage` (no model call)."""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from typing import Any

from .paths import ROOT

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
_WEEKLY_RE = re.compile(
    r'Gemini Models\s+Weekly Limit Remaining\s+(\d+)%(?:\s+([^\r\n]+))?',
    re.I,
)
_FIVE_HOUR_RE = re.compile(
    r'Gemini Models\s+Five Hour Limit Remaining\s+(\d+)%(?:\s+([^\r\n]+))?',
    re.I,
)


def parse_gemini_quota(output: str) -> dict[str, Any] | None:
    """Extract Gemini weekly and 5-hour remaining percentages from `agy usage` output."""
    cleaned = _ANSI_RE.sub('', output or '').replace('\r', '\n')
    m_week = _WEEKLY_RE.search(cleaned)
    m_5h = _FIVE_HOUR_RE.search(cleaned)
    if not m_week or not m_5h:
        return None
    return {
        'weekly_pct': int(m_week.group(1)),
        'weekly_reset': (m_week.group(2) or '').strip() or None,
        'five_hour_pct': int(m_5h.group(1)),
        'five_hour_reset': (m_5h.group(2) or '').strip() or None,
    }


def query_agy_usage(*, timeout: float = 30.0) -> dict[str, Any] | None:
    env = {k: v for k, v in os.environ.items() if not k.startswith('ANTIGRAVITY_')}
    env.setdefault('TMPDIR', str(ROOT / 'tmp'))
    try:
        res = subprocess.run(
            ['agy', '--log-file', os.devnull, 'usage'],
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    return parse_gemini_quota(res.stdout)


_CHECK_LOCK = threading.Lock()
_LAST_CHECK: tuple[float, bool] | None = None


def quota_is_exhausted(*, max_age: float = 60.0) -> bool:
    """True only when `agy usage` confirms an empty limit. Concurrent callers share one recent answer."""
    global _LAST_CHECK
    with _CHECK_LOCK:
        if _LAST_CHECK is None or time.monotonic() - _LAST_CHECK[0] > max_age:
            quota = query_agy_usage()
            empty = quota is not None and min(quota['weekly_pct'], quota['five_hour_pct']) <= 0
            _LAST_CHECK = (time.monotonic(), empty)
        return _LAST_CHECK[1]
