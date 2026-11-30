"""Read the running digest queues and publish an hourly progress snapshot."""
import argparse
from collections import Counter
from datetime import datetime, timezone
import fcntl
import subprocess
import time

from .luna_digest_auto_service import INACTIVE_JOB_STATES, load
from .luna_digest_autopilot import _load
from .paths import ROOT, local_path, read_json, write_json
from .report_categories import title_parts

PRODUCTS = {
    '硅': ('工业硅', '多晶硅', '双硅'),
    '铜': ('铜',),
    '铝': ('铝',),
    '氧化铝': ('氧化铝',),
}


def read_units():
    names = ['ima-digest-autopilot.service', 'ima-digest-autopilot.timer']
    try:
        result = subprocess.run(
            ['systemctl', '--user', 'show', *names, '-p', 'Id', '-p', 'ActiveState',
             '-p', 'SubState', '-p', 'Result', '-p', 'NextElapseUSecRealtime'],
            capture_output=True, text=True, timeout=5, check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    units = {}
    for block in result.stdout.strip().split('\n\n'):
        row = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if row.get('Id') in names:
            units[row['Id']] = row
    return units


def read_database():
    import psycopg

    try:
        with psycopg.connect(service='ima_reports', connect_timeout=3,
                             options='-c default_transaction_read_only=on -c statement_timeout=5000') as connection:
            identity = connection.execute(
                "SELECT current_database(), current_setting('port'), inet_server_addr()"
            ).fetchone()
            if identity != ('ima_reports', '5435', None):
                return {'status': 'unexpected_database'}, None
            reports, pdfs = connection.execute(
                'SELECT count(*), count(DISTINCT sha256) FROM ima_reports.reports'
            ).fetchone()
            published = {sha for sha, in connection.execute(
                'SELECT DISTINCT pdf_sha256 FROM ima_reports.analysis_digest_runs'
            )}
    except psycopg.Error as error:
        return {'status': 'unavailable', 'error_type': type(error).__name__}, None
    return {'status': 'ok', 'catalog_records': reports, 'catalog_unique_pdfs': pdfs,
            'published_pdfs': len(published)}, published


def queue_counts(job_path):
    for attempt in range(3):
        try:
            queue = _load(job_path)
            break
        except (OSError, ValueError, KeyError):
            if attempt == 2:
                return {'status': 'checkpoint_unavailable'}
            # The queue writes its JSON and checksum separately.
            time.sleep(0.04)
    tasks = list(queue['tasks'].values())
    counts = Counter(task['state'] for task in tasks)
    return {
        'status': queue['status'],
        'ready_tasks': counts['ready'] + counts['replay_ready'],
        'succeeded_tasks': counts['succeeded'],
        'unresolved_failed_tasks': sum(
            task['state'] in {'failed_no_retry', 'interrupted_no_retry'} and not task.get('resolved_by')
            for task in tasks
        ),
        'running_phases': dict(Counter(task['phase'] for task in tasks if task['state'] == 'running')),
        'document_states': [document['state'] for document in queue['documents'].values()],
        'lifetime_reservations': queue['reserved_calls'],
    }


def status_label(paused, budget, units):
    service = units.get('ima-digest-autopilot.service', {})
    timer = units.get('ima-digest-autopilot.timer', {})
    if paused:
        return '消化已暂停'
    if budget.get('transport_failure'):
        return '模型传输暂停'
    if service.get('ActiveState') == 'failed' or service.get('Result') not in (None, '', 'success'):
        return '消化服务故障'
    if service.get('ActiveState') in {'active', 'activating'}:
        return '正在消化'
    if timer.get('ActiveState') not in (None, 'active'):
        return '定时调度已停止'
    if budget['remaining'] == 0:
        return '等待下一预算日'
    return '等待定时调度' if units else '调度服务状态未知'


def observe(folder, config, *, now, units, database, published):
    state = load(folder / 'service.json')
    index = load(folder / 'download-index.json')
    day = now.date().isoformat()
    daily = state['days'].get(day, {})
    active_config = state['identity']['config']
    limit = active_config['daily_call_limit']
    used = daily.get('reserved_calls', 0)
    budget = {'utc_day': day, 'limit': limit, 'reserved': used,
              'finished_reservations': daily.get('completed_reservations', 0),
              'remaining': max(0, limit - used),
              'transport_failure': (daily.get('transport_failure') or {}).get('category')}

    # Keep the previous matching scope labeled if sampling during a migration.
    keywords = index.get('filter', {}).get('keywords')
    scope_current = active_config == config and keywords == active_config['keywords']
    documents = index['documents']
    jobs = state['jobs']
    queued = set(documents) & set(jobs)
    published_here = set(documents) & published if published is not None else None
    pending = set(documents) - set(jobs) - (published_here or set())
    active = {digest for digest in queued if jobs[digest]['status'] not in INACTIVE_JOB_STATES}

    products = {}
    for label, aliases in PRODUCTS.items():
        selected = set()
        for digest, document in documents.items():
            body, _, _ = title_parts(document['title'])
            if label == '铝':
                body = body.replace('氧化铝', '')
            if any(alias in body for alias in aliases):
                selected.add(digest)
        products[label] = {'indexed': len(selected), 'waiting_for_job': len(selected & pending),
                           'active_jobs': len(selected & active),
                           'published': len(selected & published_here) if published_here is not None else None}

    running = []
    for digest in sorted(active, key=lambda d: jobs[d]['title']):
        entry = jobs[digest]
        path = local_path(entry['job'], must_exist=False)
        running.append({'title': entry['title'], 'job': entry['job'], 'controller_state': entry['status'],
                        **queue_counts(path)})
    return {
        'recorded_at': now.isoformat(),
        'health': status_label((folder / 'PAUSE').exists(), budget, units),
        'scope_current': scope_current, 'index_keywords': keywords,
        'budget': budget, 'products': products, 'database': database,
        'scope_totals': {'indexed': len(documents), 'waiting_for_job': len(pending),
                         'active_jobs': len(active), 'held_outside_scope': len(set(jobs)-set(documents)),
                         'published': len(published_here) if published_here is not None else None},
        'active_jobs': running, 'units': units,
    }


def markdown(snapshot):
    budget = snapshot['budget']
    totals = snapshot['scope_totals']
    display = lambda value: '未读到' if value is None else str(value)
    lines = [
        '# 研报消化进度',
        '',
        f"观测时间（UTC）{snapshot['recorded_at']}",
        '',
        f"状态为**{snapshot['health']}**。本日已预留 {budget['reserved']} / {budget['limit']} 次，"
        f"其中 {budget['finished_reservations']} 次已结束，剩余 {budget['remaining']} 次。",
        '',
        f"范围内共 {totals['indexed']} 份去重 PDF，{totals['active_jobs']} 份有活动任务，"
        f"{totals['waiting_for_job']} 份待建任务，{display(totals['published'])} 份正式入库。",
        '',
        '| 品种 | 候选 | 活动任务 | 待建任务 | 正式入库 |',
        '|---|---:|---:|---:|---:|',
    ]
    for name, row in snapshot['products'].items():
        lines.append(f"| {name} | {row['indexed']} | {row['active_jobs']} | "
                     f"{row['waiting_for_job']} | {display(row['published'])} |")
    lines.extend(['', '品种由标题识别，同一报告可命中多个品种。', ''])
    if not snapshot['scope_current']:
        lines.extend(['范围正在更新，表格使用上一次完成的标题索引。', ''])
    if budget['transport_failure']:
        lines.extend([f"传输暂停原因为 `{budget['transport_failure']}`。", ''])
    if snapshot['active_jobs']:
        lines.extend(['| 活动报告 | 当前阶段 | 已完成任务 | 待运行任务 | 未解决失败 |',
                      '|---|---|---:|---:|---:|'])
        for row in snapshot['active_jobs']:
            title = ' '.join(row['title'].split()).replace('|', '\\|')
            phase = '、'.join(row.get('running_phases', {}).keys()) or '等待续跑'
            if row['status'] == 'checkpoint_unavailable':
                phase = '检查点暂不可读'
            lines.append(f"| {title} | {phase} | {display(row.get('succeeded_tasks'))} | "
                         f"{display(row.get('ready_tasks'))} | {display(row.get('unresolved_failed_tasks'))} |")
        lines.append('')
    lines.append('「已完成任务」包括抽取和审核等阶段。正式入库以 PostgreSQL 的结构化记录为准。')
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('config')
    parser.add_argument('--output', default='data/digest_autopilot/monitor')
    args = parser.parse_args()
    config = read_json(local_path(args.config))
    folder = local_path(config['output'], must_exist=False)
    output = local_path(args.output, must_exist=False)
    output.mkdir(parents=True, exist_ok=True)
    with (output / '.monitor.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        now = datetime.now(timezone.utc)
        database, published = read_database()
        snapshot = observe(folder, config, now=now, units=read_units(),
                           database=database, published=published)
        write_json(output / 'history' / (now.strftime('%Y%m%dT%H')+'.json'), snapshot)
        write_json(output / 'latest.json', snapshot)
        temp = output / 'latest.md.tmp'
        temp.write_text(markdown(snapshot))
        temp.replace(output / 'latest.md')
    print(f"{snapshot['recorded_at']} {snapshot['health']}")


if __name__ == '__main__':
    main()
