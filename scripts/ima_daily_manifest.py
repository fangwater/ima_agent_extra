#!/usr/bin/env python3
"""Merge a fresh title catalog without dropping archived report references."""
import argparse
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from classify_reports import classify
from agent.ima_catalog_index import build_index, load_latest
from agent.paths import write_bytes_atomic, write_json as atomic_json

write_json = partial(atomic_json, temp_dir=ROOT / 'tmp')

DEFAULT_MISSING_FILE_URL_THRESHOLD = 2
DEFAULT_RETRY_COOLDOWN_DAYS = 14
MISSING_FILE_URL_KIND = 'MISSING_FILE_URL'
COOLDOWN_FIELDS = (
    'missing_file_url_failures',
    'missing_file_url_job_ids',
    'last_missing_file_url_at',
    'retry_cooldown_until',
    'retry_cooldown_reason',
    'source_status',
)
JOB_DIR_TS_RE = re.compile(r'^(\d{4}-\d{2}-\d{2})T(\d{2})-(\d{2})-(\d{2})-(\d{3})Z(?:_|$)')


def _env_positive_int(name, default):
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError:
        return default
    return value if value >= 1 else default


def parse_iso_utc(value):
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_job_dir_timestamp(job_dir):
    for rel, keys in (
        ('receipt.json', ('checked_at',)),
        ('sync_receipt.json', ('completed_at', 'finished_at', 'started_at')),
    ):
        path = job_dir / rel
        if path.is_file():
            try:
                data = json.loads(path.read_text())
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                for key in keys:
                    if (ts := parse_iso_utc(data.get(key))) is not None:
                        return ts
    match = JOB_DIR_TS_RE.match(job_dir.name)
    if match:
        date_part, hh, mm, ss, ms = match.groups()
        ts = parse_iso_utc(f'{date_part}T{hh}:{mm}:{ss}.{ms}Z')
        if ts is not None:
            return ts
    ledger = job_dir / 'download_ledger.jsonl'
    if ledger.is_file():
        return datetime.fromtimestamp(ledger.stat().st_mtime, tz=timezone.utc)
    return datetime.fromtimestamp(job_dir.stat().st_mtime, tz=timezone.utc)


def load_missing_file_url_history(jobs_dir, *, exclude_sync_dir=None):
    """Scan prior job download ledgers for per-media_id MISSING_FILE_URL streaks.

    Counts at most one MISSING_FILE_URL observation per distinct job directory.
    Transient/network/auth/HTTP errors are ignored; a subsequent success clears
    the streak for that media_id.
    """
    if jobs_dir is None or not Path(jobs_dir).is_dir():
        return {}
    excluded = Path(exclude_sync_dir).resolve() if exclude_sync_dir is not None else None
    candidates = []
    for entry in Path(jobs_dir).iterdir():
        if not entry.is_dir():
            continue
        resolved = entry.resolve()
        if excluded is not None and resolved == excluded:
            continue
        ledger = resolved / 'download_ledger.jsonl'
        if not ledger.is_file():
            continue
        candidates.append((parse_job_dir_timestamp(resolved), entry.name, ledger))
    candidates.sort(key=lambda row: (row[0], row[1]))

    history = {}
    for job_ts, job_id, ledger in candidates:
        per_job = {}
        try:
            lines = ledger.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            mid = row.get('media_id')
            if not isinstance(mid, str) or not mid:
                continue
            state = per_job.setdefault(mid, {'final_success': False, 'missing_file_url': False, 'ts': None})
            if row.get('success') is True:
                state['final_success'] = True
            else:
                state['final_success'] = False
                if row.get('error_kind') == MISSING_FILE_URL_KIND:
                    state['missing_file_url'] = True
                    row_ts = parse_iso_utc(row.get('failed_at')) or job_ts
                    if state['ts'] is None or row_ts > state['ts']:
                        state['ts'] = row_ts
        for mid, state in per_job.items():
            if state['final_success']:
                history.pop(mid, None)
            elif state['missing_file_url']:
                rec = history.setdefault(mid, {'job_ids': [], 'last_at': None})
                if job_id not in rec['job_ids']:
                    rec['job_ids'].append(job_id)
                if rec['last_at'] is None or state['ts'] > rec['last_at']:
                    rec['last_at'] = state['ts']
    return history


def clear_cooldown_state(item):
    for key in COOLDOWN_FIELDS:
        item.pop(key, None)


def is_active_cooldown(item, *, now):
    if item.get('download_status') == '已下载' or item.get('source_deleted'):
        return False
    until = parse_iso_utc(item.get('retry_cooldown_until'))
    return until is not None and now < until


def reconcile_cooldown_state(item, ledger_history, *, now, threshold, cooldown_days):
    """Merge persisted manifest cooldown metadata with prior job ledger history."""
    if item.get('download_status') == '已下载' or item.get('source_deleted'):
        return False, 0
    raw_job_ids = item.get('missing_file_url_job_ids')
    job_ids = {jid for jid in raw_job_ids if isinstance(jid, str) and jid} if isinstance(raw_job_ids, list) else set()
    try:
        persisted_count = max(int(item.get('missing_file_url_failures') or 0), 0)
    except (ValueError, TypeError):
        persisted_count = 0
    last_at = parse_iso_utc(item.get('last_missing_file_url_at'))
    cooldown_until = parse_iso_utc(item.get('retry_cooldown_until'))

    added_from_ledger = False
    for mid in item.get('source_media_ids') or ():
        entry = (ledger_history or {}).get(mid)
        if not entry:
            continue
        for jid in entry.get('job_ids') or ():
            if jid not in job_ids:
                job_ids.add(jid)
                added_from_ledger = True
        entry_ts = entry.get('last_at')
        if entry_ts is not None and (last_at is None or entry_ts > last_at):
            last_at = entry_ts
            added_from_ledger = True

    failures = max(persisted_count, len(job_ids))
    if failures >= threshold:
        if last_at is not None:
            derived_until = last_at + timedelta(days=cooldown_days)
            if cooldown_until is None:
                cooldown_until = derived_until
            elif added_from_ledger:
                cooldown_until = max(cooldown_until, derived_until)
        active = cooldown_until is not None and now < cooldown_until
    else:
        cooldown_until = None
        active = False

    has_existing_fields = any(key in item for key in COOLDOWN_FIELDS)
    if failures > 0:
        item['missing_file_url_failures'] = failures
        if job_ids:
            item['missing_file_url_job_ids'] = sorted(job_ids)
        if last_at is not None:
            item['last_missing_file_url_at'] = last_at.isoformat()
        if failures >= threshold and cooldown_until is not None:
            item['retry_cooldown_until'] = cooldown_until.isoformat()
            item['retry_cooldown_reason'] = MISSING_FILE_URL_KIND
            item['source_status'] = 'missing_file_url_cooldown' if active else 'missing_file_url_retry_due'
        else:
            item['retry_cooldown_until'] = None
            item['retry_cooldown_reason'] = None
            item['source_status'] = 'missing_file_url_pending_retry'
    elif has_existing_fields:
        clear_cooldown_state(item)
    return active, failures


def record_missing_file_url_failure(item, job_id, *, now, threshold, cooldown_days):
    """Record one MISSING_FILE_URL failure for this job_id and compute cooldown."""
    raw_job_ids = item.get('missing_file_url_job_ids')
    job_ids = {jid for jid in raw_job_ids if isinstance(jid, str) and jid} if isinstance(raw_job_ids, list) else set()
    try:
        prev_count = max(int(item.get('missing_file_url_failures') or 0), 0)
    except (ValueError, TypeError):
        prev_count = 0
    if job_id and job_id not in job_ids:
        job_ids.add(job_id)
        failures = max(prev_count + 1, len(job_ids))
    else:
        failures = max(prev_count, len(job_ids))
    item['missing_file_url_failures'] = failures
    if job_ids:
        item['missing_file_url_job_ids'] = sorted(job_ids)
    item['last_missing_file_url_at'] = now.isoformat()
    if failures >= threshold:
        item['retry_cooldown_until'] = (now + timedelta(days=cooldown_days)).isoformat()
        item['retry_cooldown_reason'] = MISSING_FILE_URL_KIND
        item['source_status'] = 'missing_file_url_cooldown'
        return True
    item['retry_cooldown_until'] = None
    item['retry_cooldown_reason'] = None
    item['source_status'] = 'missing_file_url_pending_retry'
    return False


def filename(title, media_id, taken_targets=(), *, directory=None, disambiguate=False):
    base = re.sub(r'\.pdf$', '', title, flags=re.I)
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', base).rstrip(' .')
    changed = disambiguate or base + '.pdf' != title or len(base.encode()) > 220
    base = base.encode()[:220].decode(errors='ignore')

    def taken(name):
        return (directory / name).resolve() in taken_targets if directory is not None else name in taken_targets

    name = base + '.pdf'
    if not changed and not taken(name):
        return name
    suffix = '__' + hashlib.sha256(media_id.encode()).hexdigest()[:12]
    name = base + suffix + '.pdf'
    counter = 2
    while taken(name):
        name = f'{base}{suffix}_{counter}.pdf'
        counter += 1
    return name


def _valid_md5(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9a-fA-F]{32}', value))


def md5_of(row):
    value = row.get('md5_sum')
    return value.lower() if _valid_md5(value) else None


def positive_size(value):
    try:
        return max(int(value or 0), 0)
    except (ValueError, TypeError, OverflowError):
        return 0


def archived_file(record, storage):
    if not record.get('local_path'):
        return None
    file = Path(record['local_path']).resolve()
    return file if file.is_relative_to(storage) and file.is_file() else None


def file_fingerprints(file):
    sha256, md5 = hashlib.sha256(), hashlib.md5(usedforsecurity=False)
    with file.open('rb') as stream:
        if stream.read(5) != b'%PDF-':
            return None, None, 0
        stream.seek(0)
        size = 0
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            sha256.update(block)
            md5.update(block)
            size += len(block)
    return sha256.hexdigest(), md5.hexdigest(), size


def bind_local(item, source):
    item.update({key: source[key] for key in ('local_path', 'relative_path', 'bytes', 'sha256', 'md5_sum')})
    item.update(download_status='已下载', local_sha256_verified=True, reused_local_md5=True, error=None)
    clear_cooldown_state(item)


def reused_receipt(item):
    return {'media_id': item['source_media_ids'][0], 'title': item['title'],
            'success': True, 'path': item['local_path'], 'bytes': item['bytes'],
            'sha256': item['sha256'], 'downloaded_at': datetime.now(timezone.utc).isoformat(),
            'reused_local_md5': True}


def load_prior_source_ids(root, sync):
    checkpoint = sync / 'prior_source_ids.json'
    if checkpoint.is_file():
        return set(json.loads(checkpoint.read_text()))
    try:
        latest = load_latest(root)
    except (OSError, ValueError):
        latest = None
    if latest is not None:
        ids = set(latest['records'])
    else:
        fallback = root / 'data/subscription_web_catalog.json'
        try:
            ids = {row['media_id'] for row in json.loads(fallback.read_text())['knowledge_list']}
        except (OSError, ValueError, KeyError, TypeError):
            ids = set()
    write_json(checkpoint, sorted(ids))
    return ids


def select_reports(
    catalog,
    records,
    prior_source_ids,
    storage,
    *,
    ledger_history=None,
    now=None,
    threshold=DEFAULT_MISSING_FILE_URL_THRESHOLD,
    cooldown_days=DEFAULT_RETRY_COOLDOWN_DAYS,
    include_cooled_down=False,
):
    now = now or datetime.now(timezone.utc)
    ledger_history = ledger_history or {}
    rows = catalog['knowledge_list']
    cat_by_mid = {row['media_id']: row for row in rows if isinstance(row.get('media_id'), str)}
    by_media_id, by_md5_size, by_norm_title = {}, defaultdict(list), defaultdict(list)
    backfilled = set()
    for record in records:
        md5 = md5_of(record)
        if not md5:
            for mid in record['source_media_ids']:
                if md5 := md5_of(cat_by_mid.get(mid, {})):
                    backfilled.add(record['source_media_ids'][0])
                    break
        if md5:
            record['md5_sum'] = md5
        for mid in record['source_media_ids']:
            by_media_id[mid] = record
        by_norm_title[re.sub(r'\s+', '', record['title'])].append(record)
        size = positive_size(record.get('bytes'))
        if (md5 and size and record.get('download_status') == '已下载' and record.get('sha256')
                and archived_file(record, storage)):
            by_md5_size[md5, size].append(record)

    fingerprints = {}

    def check_local(record):
        file = archived_file(record, storage)
        if not file:
            return None, None, 0
        if file not in fingerprints:
            fingerprints[file] = file_fingerprints(file)
        return fingerprints[file]

    new, primaries, deferred, reused = [], [], [], []
    retry, cooled_down, download_ids, batch_by_hash = {}, {}, {}, {}
    retry_priority, retry_order = {}, {}
    fresh_alias_selected = set()
    new_ids = set()

    def schedule_retry(item, mid):
        primary_id = item['source_media_ids'][0]
        if (item.get('download_status') != '已下载' and primary_id not in new_ids and
                (not item.get('source_deleted') or mid not in prior_source_ids)):
            active_cooldown, failures = reconcile_cooldown_state(
                item,
                ledger_history,
                now=now,
                threshold=threshold,
                cooldown_days=cooldown_days,
            )
            fresh_alias = (mid != primary_id and mid not in prior_source_ids and mid not in ledger_history)
            if active_cooldown and not include_cooled_down and not fresh_alias:
                if primary_id not in retry:
                    cooled_down[primary_id] = item
                return
            if primary_id in fresh_alias_selected and not fresh_alias:
                return
            cooled_down.pop(primary_id, None)
            if primary_id not in retry_order:
                retry_order[primary_id] = len(retry_order)
            retry[primary_id] = item
            download_ids[primary_id] = mid
            if fresh_alias:
                fresh_alias_selected.add(primary_id)
                retry_priority[primary_id] = 0
            else:
                retry_priority[primary_id] = failures

    def alias(item, mid):
        item['source_media_ids'].append(mid)
        by_media_id[mid] = item

    for row in rows:
        if row.get('media_type') != 1 or (classified := classify(row['title'])) is None:
            continue
        mid = row['media_id']
        if mid in by_media_id:
            schedule_retry(by_media_id[mid], mid)
            continue

        title = row['title']
        key = re.sub(r'\s+', '', title)
        md5 = md5_of(row)
        size = positive_size(row.get('file_size'))
        pair = (md5, size) if md5 and size else None
        same_title = by_norm_title[key]
        source = next((record for record in by_md5_size.get(pair, [])
                       if check_local(record) == (record['sha256'], md5, size)), None)
        if source is not None:
            existing = next((record for record in same_title if record.get('sha256') == source['sha256']), None)
            if existing is not None:
                alias(existing, mid)
                continue
        else:
            existing = None
            pending = None
            for candidate in same_title:
                candidate_md5 = md5_of(candidate)
                if candidate.get('download_status') != '已下载':
                    if pending is None and (not md5 or not candidate_md5 or md5 == candidate_md5):
                        pending = candidate
                    continue
                if md5 and (not candidate_md5 or candidate['source_media_ids'][0] in backfilled):
                    sha256, local_md5, candidate_size = check_local(candidate)
                    if local_md5:
                        candidate_md5 = local_md5
                        candidate['md5_sum'] = local_md5
                        backfilled.discard(candidate['source_media_ids'][0])
                        if sha256 == candidate.get('sha256') and candidate_size == positive_size(candidate.get('bytes')):
                            by_md5_size[local_md5, candidate_size].append(candidate)
                if not md5 or md5 == candidate_md5:
                    existing = candidate
                    break
            if existing is None:
                existing = pending
            if existing is not None:
                alias(existing, mid)
                schedule_retry(existing, mid)
                continue

        item = {'title': title, 'source_media_ids': [mid], **classified,
                'download_status': '待下载', 'source_deleted': False}
        if md5:
            item['md5_sum'] = md5
        records.append(item)
        new.append(item)
        new_ids.add(mid)
        by_media_id[mid] = item
        same_title.append(item)
        if source is not None:
            file = archived_file(source, storage)
            bind_local(item, {**source, 'local_path': str(file), 'relative_path': file.relative_to(storage).as_posix()})
            reused.append(reused_receipt(item))
        elif pair in batch_by_hash:
            deferred.append((item, batch_by_hash[pair], pair))
        else:
            primaries.append(item)
            if pair is not None:
                batch_by_hash[pair] = item

    ordered_retry = {
        pid: retry[pid]
        for pid in sorted(retry, key=lambda pid: (retry_priority.get(pid, 0), retry_order.get(pid, 0)))
    }
    prior_missing_ids = {pid for pid in ordered_retry if retry_priority.get(pid, 0) > 0}
    return new, primaries, ordered_retry, download_ids, deferred, reused, cooled_down, prior_missing_ids


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('catalog', type=Path)
    ap.add_argument('--sync-directory', type=Path, required=True)
    ap.add_argument('--root', type=Path, default=ROOT)
    ap.add_argument('--finalize', action='store_true')
    ap.add_argument('--include-cooled-down', action='store_true',
                    help='Include cooled-down MISSING_FILE_URL items in retry download jobs')
    ap.add_argument('--missing-file-url-threshold', type=int, default=None,
                    help='Distinct-job MISSING_FILE_URL failures before entering retry cooldown')
    ap.add_argument('--retry-cooldown-days', type=int, default=None,
                    help='Cooldown window in days for repeated MISSING_FILE_URL retries')
    ap.add_argument('--jobs-dir', type=Path, default=None,
                    help='Optional prior sync jobs directory to scan for MISSING_FILE_URL ledgers')
    ap.add_argument('--now', type=str, default=None,
                    help='Optional ISO-8601 UTC timestamp for deterministic cooldown evaluation')
    args = ap.parse_args()

    threshold = (
        args.missing_file_url_threshold
        if args.missing_file_url_threshold is not None
        else _env_positive_int('IMA_MISSING_FILE_URL_COOLDOWN_THRESHOLD', DEFAULT_MISSING_FILE_URL_THRESHOLD)
    )
    cooldown_days = (
        args.retry_cooldown_days
        if args.retry_cooldown_days is not None
        else _env_positive_int('IMA_MISSING_FILE_URL_COOLDOWN_DAYS', DEFAULT_RETRY_COOLDOWN_DAYS)
    )
    if threshold < 1:
        raise ValueError('--missing-file-url-threshold must be >= 1')
    if cooldown_days < 1:
        raise ValueError('--retry-cooldown-days must be >= 1')
    now = parse_iso_utc(args.now) if args.now is not None else datetime.now(timezone.utc)
    if now is None:
        raise ValueError('Invalid --now ISO-8601 timestamp')

    root = args.root.resolve()
    sync = args.sync_directory.resolve()
    if not sync.is_relative_to(root):
        raise ValueError('Sync data must remain in the project')
    sync.mkdir(parents=True, exist_ok=True)
    storage = (root / '商品期货研报').resolve()
    target = storage / 'manifest.json'
    baseline = sync / 'manifest.before.json'
    if not baseline.exists():
        write_bytes_atomic(baseline, target.read_bytes(), temp_dir=ROOT / 'tmp')
    document = json.loads(baseline.read_text())
    catalog = json.loads(args.catalog.read_text())
    if not catalog.get('complete'):
        raise ValueError('Cannot merge an incomplete catalog')
    records = document['reports']
    baseline_reports = len(records)
    known_titles = {re.sub(r'\s+', '', item['title']) for item in records}
    prior_source_ids = load_prior_source_ids(root, sync)

    jobs_dir = (args.jobs_dir or (root / 'data/ima_sync/jobs')).resolve()
    ledger_history = load_missing_file_url_history(jobs_dir, exclude_sync_dir=sync)

    selection_now = now
    jobs_file = sync / 'download_jobs.json'
    if args.finalize and jobs_file.is_file():
        try:
            saved_jobs = json.loads(jobs_file.read_text())
        except (OSError, ValueError):
            saved_jobs = None
        if isinstance(saved_jobs, dict):
            prepared_ts = parse_iso_utc(saved_jobs.get('prepared_at'))
            if prepared_ts is not None:
                selection_now = prepared_ts

    new, primaries, retry, download_ids, deferred, reused, cooled_down, prior_missing_ids = select_reports(
        catalog,
        records,
        prior_source_ids,
        storage,
        ledger_history=ledger_history,
        now=selection_now,
        threshold=threshold,
        cooldown_days=cooldown_days,
        include_cooled_down=args.include_cooled_down,
    )
    network_items = primaries + list(retry.values())
    selected_for_download = network_items + [item for item, _, _ in deferred]
    taken_targets = {Path(item['local_path']).resolve() for item in records if item.get('local_path')}
    jobs = []
    for item in network_items:
        primary_id = item['source_media_ids'][0]
        media_id = download_ids.get(primary_id, primary_id)
        directory = storage / item['exchange_folder']
        title_key = re.sub(r'\s+', '', item['title'])
        destination = directory / filename(item['title'], media_id, taken_targets, directory=directory,
                                           disambiguate=primary_id not in retry and title_key in known_titles)
        resolved = destination.resolve()
        if not resolved.is_relative_to(storage):
            raise ValueError('PDF destination leaves report storage')
        taken_targets.add(resolved)
        known_titles.add(title_key)
        job_entry = {'media_id': media_id, 'title': item['title'], 'target': str(destination)}
        if primary_id in prior_missing_ids:
            job_entry['prior_missing_file_url'] = True
        jobs.append(job_entry)
    write_json(jobs_file, {'prepared_at': selection_now.isoformat(), 'jobs': jobs})
    ledger = sync / 'download_ledger.jsonl'
    newly_cooled_down = []
    if args.finalize:
        lines = ledger.read_text().splitlines() if ledger.exists() else []
        downloads = {}
        reused_ids = set()
        for line in lines:
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get('reused_local_md5') and row.get('success'):
                reused_ids.add(row['media_id'])
            else:
                downloads[row['media_id']] = row
        for item, job in zip(network_items, jobs):
            row = downloads.get(job['media_id'])
            if row and row.get('success'):
                file = Path(row['path']).resolve()
                if not file.is_relative_to(storage) or file != Path(job['target']).resolve():
                    raise ValueError('Downloaded PDF path does not match its job')
                digest, md5, size = file_fingerprints(file)
                if not digest or digest != row['sha256'] or size != row['bytes']:
                    raise ValueError('Downloaded file hash, PDF signature or length mismatch')
                item.update(download_status='已下载', local_path=str(file), relative_path=file.relative_to(storage).as_posix(),
                            bytes=size, sha256=digest, md5_sum=md5, local_sha256_verified=True, source_deleted=False, error=None)
                clear_cooldown_state(item)
            elif row:
                item['error'] = row.get('message', 'Download failed')
                if row.get('error_kind') == MISSING_FILE_URL_KIND:
                    failure_now = parse_iso_utc(row.get('failed_at')) or now
                    entered = record_missing_file_url_failure(
                        item,
                        sync.name,
                        now=failure_now,
                        threshold=threshold,
                        cooldown_days=cooldown_days,
                    )
                    if entered:
                        newly_cooled_down.append(item)
        for item, primary, expected_pair in deferred:
            if primary['download_status'] == '已下载' and (primary['md5_sum'], primary['bytes']) == expected_pair:
                bind_local(item, primary)
                reused.append(reused_receipt(item))
            else:
                item['error'] = 'Shared download is unavailable or does not match the catalog'
        missing_receipts = [row for row in reused if row['media_id'] not in reused_ids]
        if missing_receipts:
            with ledger.open('a') as stream:
                for row in missing_receipts:
                    stream.write(json.dumps(row, ensure_ascii=False) + '\n')
    write_json(sync / 'reused_downloads.json', reused)
    pending = [x for x in new if x.get('download_status') != '已下载']
    pending_selected = [x for x in selected_for_download if x.get('download_status') != '已下载']
    cooled_down_items = list(cooled_down.values())
    total_active_cooled_down = (
        sum(is_active_cooldown(x, now=now) for x in records)
        if args.finalize
        else len(cooled_down_items)
    )
    cooled_down_summary = {
        'count': len(cooled_down_items),
        'reason_counts': dict(Counter(x.get('retry_cooldown_reason') or MISSING_FILE_URL_KIND for x in cooled_down_items)),
        'include_cooled_down_override': bool(args.include_cooled_down),
        'threshold': threshold,
        'cooldown_days': cooldown_days,
        'earliest_retry_at': min((x['retry_cooldown_until'] for x in cooled_down_items if x.get('retry_cooldown_until')), default=None),
        'latest_retry_at': max((x['retry_cooldown_until'] for x in cooled_down_items if x.get('retry_cooldown_until')), default=None),
        'newly_cooled_down_this_run': len(newly_cooled_down) if args.finalize else 0,
        'total_active_cooled_down': total_active_cooled_down,
    }
    write_json(sync / 'new_reports.json', new)
    visible_scope = ('Live directory pages merged with prior visible records in skipped directory tails'
                     if catalog.get('collection_mode') == 'incremental_merged' else
                     'Complete recursive snapshot of currently visible subscription entries')
    report = {'checked_at': now.isoformat(), 'status': ('complete' if not pending_selected else 'partial_download') if args.finalize else 'catalog_checked',
              'remote_update_status': 'updated' if new else 'no_new_selected_reports',
              'remote_visible_scope': visible_scope + '; historical PDFs retained',
              'remote_catalog_collected_at': catalog.get('collected_at'), 'remote_catalog_entries': len(catalog['knowledge_list']),
              'baseline_reports': baseline_reports,
              'new_catalog_media_ids': sum(x['media_id'] not in prior_source_ids for x in catalog['knowledge_list'] if x.get('media_type') == 1),
              'new_reports': len(new), 'new_reports_by_product': dict(Counter(p for x in new for p in x['products'])),
              'new_downloaded_report_references': sum(x.get('download_status') == '已下载' for x in new),
              'new_unique_content_sha256': len({x['sha256'] for x in new if x.get('sha256')}),
              'new_physical_pdf_paths': len({x['local_path'] for x in new if x.get('local_path')}),
              'pending_new_reports': len(pending),
              'retry_existing_reports': len(retry),
              'cooled_down_retry_reports': len(cooled_down_items),
              'cooled_down_retry_summary': cooled_down_summary,
              'pending_selected_reports': len(pending_selected),
              'failures': [{'title': x['title'], 'message': x.get('error', 'Not downloaded')} for x in pending_selected] if args.finalize else [],
              'classification_basis': 'report titles and product keywords; not full-text review',
              'new_report_list': str(sync / 'new_reports.json'), 'database_import_performed': False}
    if args.finalize:
        summary = document['summary']
        summary.update(generated_at=now.isoformat(), selected_unique_reports=len(records),
                       by_folder=dict(Counter(x['exchange_folder'] for x in records)),
                       downloaded=sum(x.get('download_status') == '已下载' for x in records),
                       downloaded_bytes=sum(x.get('bytes', 0) for x in records if x.get('download_status') == '已下载'),
                       cooled_down_retry_reports=total_active_cooled_down,
                       source_catalog_visible_entries=len(catalog['knowledge_list']),
                       source_catalog_checked_at=catalog.get('collected_at'),
                       incremental_refresh=True)
        write_json(target, document, mode=stat.S_IMODE(target.stat().st_mode))
        if (root / 'agent/ima_catalog_index.py').is_file() and catalog.get('complete') is True:
            try:
                index = build_index(catalog, root=root, source_path=str(args.catalog.resolve().relative_to(root)))
                report['catalog_index_refresh'] = {'state': 'succeeded', 'snapshot_sha256': index['snapshot_sha256'],
                                                   'events': index['events']}
            except Exception:
                report['catalog_index_refresh'] = {'state': 'failed'}
    write_json(sync / 'receipt.json', report)
    print(json.dumps(report, ensure_ascii=False))


if __name__ == '__main__':
    main()
