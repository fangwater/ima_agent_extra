"""Read the remaining model allowances from `agy usage` (no model call)."""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from typing import Any

from .paths import ROOT

_ANSI_RE = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
# `agy` keeps one allowance for Gemini and a separate one shared by the Claude and GPT models.
GEMINI, CLAUDE_GPT = 'Gemini Models', 'Claude and GPT models'
_LIMIT_RE = r'\s+%s Limit Remaining[ \t]+(?:(\d+)%%|(disabled))(?:[ \t]+([^\r\n]+))?'


def quota_group(model: str) -> str:
    return CLAUDE_GPT if (model or '').lower().startswith(('claude', 'gpt')) else GEMINI


def parse_quota(output: str, group: str = GEMINI) -> dict[str, Any] | None:
    """Extract one group's weekly and 5-hour remaining percentages from `agy usage` output."""
    cleaned = _ANSI_RE.sub('', output or '').replace('\r', '\n')
    m_week, m_5h = (re.search(re.escape(group) + _LIMIT_RE % name, cleaned, re.I) for name in ('Weekly', 'Five Hour'))
    if not m_week or not m_5h or m_week.group(1) is None:
        return None
    weekly = int(m_week.group(1))
    return {
        'weekly_pct': weekly,
        'weekly_reset': (m_week.group(3) or '').strip() or None,
        # The short window is shown as "disabled" while it does not apply, e.g. once the week is used up.
        'five_hour_pct': weekly if m_5h.group(1) is None else int(m_5h.group(1)),
        'five_hour_reset': (m_5h.group(3) or '').strip() or None,
    }


def parse_gemini_quota(output: str) -> dict[str, Any] | None:
    return parse_quota(output, GEMINI)


def query_agy_usage(*, timeout: float = 30.0, group: str = GEMINI) -> dict[str, Any] | None:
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
    return parse_quota(res.stdout, group)


_CHECK_LOCK = threading.Lock()
_LAST_CHECK: dict[str, tuple[float, bool]] = {}


def quota_is_exhausted(*, max_age: float = 60.0, group: str = GEMINI) -> bool:
    """True only when `agy usage` confirms an empty limit. Concurrent callers share one recent answer."""
    with _CHECK_LOCK:
        last = _LAST_CHECK.get(group)
        if last is None or time.monotonic() - last[0] > max_age:
            quota = query_agy_usage(group=group)
            empty = quota is not None and min(quota['weekly_pct'], quota['five_hour_pct']) <= 0
            last = _LAST_CHECK[group] = (time.monotonic(), empty)
        return last[1]
