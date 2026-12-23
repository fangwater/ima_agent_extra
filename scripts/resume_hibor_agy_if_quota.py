#!/usr/bin/env python3
"""Auto-resume `ima-digest-v2-hibor-history-agy.service` once Gemini quota recovers.

Designed to run every 15 minutes from a systemd user timer:
- Exits immediately (~10 ms) when the main service is already active.
- Skips when the queue is finished (`remaining == 0`) or manually stopped (`state == "stopped"`).
- Checks `agy --log-file /dev/null usage` (zero model calls, zero root-disk log writes).
- Starts the main service only when BOTH Gemini 5-hour and weekly limits are >= `--min-pct`.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

ROOT = Path('/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra')
DEFAULT_SERVICE = 'ima-digest-v2-hibor-history-agy.service'
DEFAULT_STATUS_PATH = ROOT / 'data/digest_v2/hibor-history-agy-status.json'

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


def decide_resume(
    *,
    service_state: str,
    status_doc: dict[str, Any] | None,
    quota: dict[str, Any] | None,
    min_pct: int = 5,
    force: bool = False,
) -> tuple[bool, str]:
    """Return `(should_start, reason)` deterministically."""
    if service_state in ('active', 'activating', 'reloading'):
        return False, 'already_active'

    if not force and isinstance(status_doc, dict):
        st = status_doc.get('state')
        remaining = status_doc.get('remaining')
        if st == 'finished' and remaining == 0:
            return False, 'queue_finished'
        if st == 'stopped' and service_state != 'failed':
            return False, 'manually_stopped'

    if quota is None:
        return False, 'quota_unavailable'

    if quota['weekly_pct'] < min_pct or quota['five_hour_pct'] < min_pct:
        return False, 'waiting_for_quota'

    return True, 'quota_recovered'


def query_service_state(service: str) -> str:
    res = subprocess.run(
        ['systemctl', '--user', 'is-active', service],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    return (res.stdout or res.stderr or '').strip() or 'unknown'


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


def read_status(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--service', default=DEFAULT_SERVICE)
    parser.add_argument('--status-path', type=Path, default=DEFAULT_STATUS_PATH)
    parser.add_argument('--min-pct', type=int, default=5)
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--force', action='store_true')
    args = parser.parse_args()

    now = datetime.now(timezone.utc).isoformat()
    svc_state = query_service_state(args.service)
    if svc_state in ('active', 'activating', 'reloading'):
        print(json.dumps({'ts': now, 'service': args.service, 'service_state': svc_state, 'action': 'noop', 'reason': 'already_active'}), flush=True)
        return 0

    status_doc = read_status(args.status_path)
    quota = query_agy_usage()
    should_start, reason = decide_resume(
        service_state=svc_state,
        status_doc=status_doc,
        quota=quota,
        min_pct=args.min_pct,
        force=args.force,
    )

    event: dict[str, Any] = {
        'ts': now,
        'service': args.service,
        'service_state': svc_state,
        'status_state': (status_doc or {}).get('state'),
        'remaining': (status_doc or {}).get('remaining'),
        'quota': quota,
        'reason': reason,
    }
    if not should_start:
        event['action'] = 'noop'
        print(json.dumps(event, ensure_ascii=False), flush=True)
        return 0

    if args.dry_run:
        event['action'] = 'would_start'
        print(json.dumps(event, ensure_ascii=False), flush=True)
        return 0

    res = subprocess.run(
        ['systemctl', '--user', 'start', args.service],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    event['action'] = 'started' if res.returncode == 0 else 'start_failed'
    event['start_rc'] = res.returncode
    print(json.dumps(event, ensure_ascii=False), flush=True)
    return 0 if res.returncode == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
