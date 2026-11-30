#!/usr/bin/env python3
"""Unit tests for deterministic MISSING_FILE_URL retry cooldown/backoff."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'scripts/ima_daily_manifest.py'
sys.path.insert(0, str(ROOT / 'scripts'))
import ima_daily_manifest as dm


def make_pdf(path: Path, body: bytes = b'%PDF-1.4\nsynthetic test pdf\n'):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(body)
    sha256 = hashlib.sha256(body).hexdigest()
    md5 = hashlib.md5(body, usedforsecurity=False).hexdigest()
    return sha256, md5, len(body)


def make_catalog(rows, collected_at='2026-11-27T04:00:00Z'):
    return {
        'complete': True,
        'collected_at': collected_at,
        'knowledge_list': rows,
    }


def cat_row(mid, title, *, md5_sum=None, file_size=None):
    row = {'media_id': mid, 'media_type': 1, 'title': title}
    if md5_sum is not None:
        row['md5_sum'] = md5_sum
    if file_size is not None:
        row['file_size'] = str(file_size)
    return row


def manifest_record(mid, title, **extra):
    base = {
        'title': title,
        'source_media_ids': [mid],
        'exchange_folder': '07_跨交易所及综合',
        'exchanges': ['中金所'],
        'products': ['股指期货'],
        'confidence': 'high',
        'classification_basis': 'report titles and product keywords; not full-text review',
        'download_status': '待下载',
        'source_deleted': False,
    }
    base.update(extra)
    return base


class TestImaDailyManifestCooldown(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='manifest-cooldown-test-')
        self.root = Path(self._tmp.name)
        self.storage = self.root / '商品期货研报'
        self.storage.mkdir(parents=True, exist_ok=True)
        self.jobs_dir = self.root / 'data/ima_sync/jobs'
        self.jobs_dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp.cleanup()

    def write_manifest(self, reports):
        doc = {
            'summary': {
                'generated_at': '2026-11-26T00:00:00+00:00',
                'selected_unique_reports': len(reports),
                'downloaded': sum(r.get('download_status') == '已下载' for r in reports),
                'downloaded_bytes': sum(r.get('bytes', 0) for r in reports if r.get('download_status') == '已下载'),
            },
            'reports': reports,
        }
        path = self.storage / 'manifest.json'
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2))
        return path

    def write_prior_job(self, job_id, ledger_rows, *, checked_at=None):
        jdir = self.jobs_dir / job_id
        jdir.mkdir(parents=True, exist_ok=True)
        (jdir / 'download_ledger.jsonl').write_text(
            ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in ledger_rows)
        )
        if checked_at:
            (jdir / 'receipt.json').write_text(json.dumps({'checked_at': checked_at}))
        return jdir

    def run_cli(self, catalog_rows, sync_name, *, finalize=False, extra_args=(), now='2026-11-27T10:00:00Z', env_extra=None):
        sync_dir = self.jobs_dir / sync_name
        sync_dir.mkdir(parents=True, exist_ok=True)
        cat_path = sync_dir / 'catalog.json'
        cat_path.write_text(json.dumps(make_catalog(catalog_rows), ensure_ascii=False))
        cmd = [
            sys.executable,
            str(SCRIPT),
            str(cat_path),
            '--sync-directory',
            str(sync_dir),
            '--root',
            str(self.root),
            '--now',
            now,
            *extra_args,
        ]
        if finalize:
            cmd.append('--finalize')
        env = {**os.environ, 'TMPDIR': str(ROOT / 'tmp')}
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(cmd, capture_output=True, text=True, check=True, env=env)
        return json.loads(proc.stdout), sync_dir

    def test_single_missing_file_url_counterexample_not_suppressed(self):
        """Counterexample: 1 single MISSING_FILE_URL failure (even repeated in same job) must NOT suppress at threshold=2."""
        mid = 'mid_single_fail'
        title = '20261110_银河期货_股指期货日报.pdf'
        self.write_manifest([manifest_record(mid, title)])
        # Same job attempted twice via resume -> still 1 distinct job!
        self.write_prior_job(
            '2026-11-26T04-06-37-070Z_job11111',
            [
                {'media_id': mid, 'title': title, 'success': False, 'error_kind': 'MISSING_FILE_URL', 'code': 0, 'http_status': 200},
                {'media_id': mid, 'title': title, 'success': False, 'error_kind': 'MISSING_FILE_URL', 'code': 0, 'http_status': 200},
            ],
            checked_at='2026-11-26T05:24:46Z',
        )

        prepared, sync_dir = self.run_cli([cat_row(mid, title)], '2026-11-27T04-00-00-000Z_run00001')
        jobs = json.loads((sync_dir / 'download_jobs.json').read_text())['jobs']

        self.assertEqual(prepared['retry_existing_reports'], 1)
        self.assertEqual(prepared['cooled_down_retry_reports'], 0)
        self.assertEqual([j['media_id'] for j in jobs], [mid])

    def test_repeated_missing_file_url_enters_cooldown_and_sync_completes_when_new_succeed(self):
        """2 distinct-job MISSING_FILE_URL failures cool down the dead link, preserve record, and let 100%-new sync complete."""
        dead_mid = 'mid_dead_2x'
        dead_title = '20261110_银河期货_股指期货日报.pdf'
        new_mid = 'mid_brand_new'
        new_title = '20261127_中信期货_股指期货日报.pdf'
        self.write_manifest([manifest_record(dead_mid, dead_title)])
        self.write_prior_job(
            '2026-11-26T04-06-37-070Z_job11111',
            [{'media_id': dead_mid, 'title': dead_title, 'success': False, 'error_kind': 'MISSING_FILE_URL', 'code': 0, 'http_status': 200}],
            checked_at='2026-11-26T05:24:46Z',
        )
        self.write_prior_job(
            '2026-11-27T03-44-24-446Z_job22222',
            [{'media_id': dead_mid, 'title': dead_title, 'success': False, 'error_kind': 'MISSING_FILE_URL', 'code': 0, 'http_status': 200}],
            checked_at='2026-11-27T03:47:28Z',
        )

        rows = [cat_row(dead_mid, dead_title), cat_row(new_mid, new_title)]
        prepared, sync_dir = self.run_cli(rows, '2026-11-27T10-00-00-000Z_run00002', now='2026-11-27T10:00:00Z')
        jobs = json.loads((sync_dir / 'download_jobs.json').read_text())['jobs']

        self.assertEqual(prepared['new_reports'], 1)
        self.assertEqual(prepared['retry_existing_reports'], 0)
        self.assertEqual(prepared['cooled_down_retry_reports'], 1)
        self.assertEqual(prepared['cooled_down_retry_summary']['count'], 1)
        self.assertEqual(prepared['cooled_down_retry_summary']['reason_counts'], {'MISSING_FILE_URL': 1})
        self.assertEqual([j['media_id'] for j in jobs], [new_mid])

        # Simulate successful download of the new report and finalize
        sha, _, size = make_pdf(Path(jobs[0]['target']))
        (sync_dir / 'download_ledger.jsonl').write_text(json.dumps({
            'media_id': new_mid,
            'title': new_title,
            'success': True,
            'path': jobs[0]['target'],
            'bytes': size,
            'sha256': sha,
            'downloaded_at': '2026-11-27T10:00:30Z',
        }) + '\n')

        finalized, _ = self.run_cli(rows, '2026-11-27T10-00-00-000Z_run00002', finalize=True, now='2026-11-27T10:01:00Z')
        self.assertEqual(finalized['status'], 'complete')
        self.assertEqual(finalized['pending_new_reports'], 0)
        self.assertEqual(finalized['pending_selected_reports'], 0)
        self.assertEqual(finalized['cooled_down_retry_reports'], 1)
        self.assertEqual(finalized['failures'], [])

        # Manifest MUST preserve the dead-link record intact with honest cooldown metadata
        manifest = json.loads((self.storage / 'manifest.json').read_text())
        self.assertEqual(len(manifest['reports']), 2)
        self.assertEqual(manifest['summary']['cooled_down_retry_reports'], 1)
        dead_rec = next(r for r in manifest['reports'] if r['source_media_ids'][0] == dead_mid)
        self.assertEqual(dead_rec['download_status'], '待下载')
        self.assertIs(dead_rec['source_deleted'], False)
        self.assertEqual(dead_rec['missing_file_url_failures'], 2)
        self.assertEqual(dead_rec['retry_cooldown_reason'], 'MISSING_FILE_URL')
        self.assertEqual(dead_rec['source_status'], 'missing_file_url_cooldown')
        self.assertEqual(dead_rec['retry_cooldown_until'], '2026-12-11T03:47:28+00:00')

    def test_transient_network_http_auth_errors_never_cooldown(self):
        """Transient errors (NETWORK_ERROR, 5xx FILE_HTTP_ERROR/MEDIA_HTTP_ERROR, auth/permission) must NEVER cool down."""
        mid = 'mid_transient'
        title = '20261110_国泰君安期货_股指期货日报.pdf'
        self.write_manifest([manifest_record(mid, title)])
        for idx, kind in enumerate(['NETWORK_ERROR', 'FILE_HTTP_ERROR', 'MEDIA_HTTP_ERROR', 'AUTH_REQUIRED', 'EXPIRED', 'PERMISSION_DENIED', 'SOURCE_BUSINESS_ERROR', 'MEDIA_DECODE_ERROR'], start=1):
            self.write_prior_job(
                f'2026-11-2{idx}T04-00-00-000Z_trans00{idx}',
                [{'media_id': mid, 'title': title, 'success': False, 'error_kind': kind, 'http_status': 503}],
                checked_at=f'2026-11-2{idx}T04:05:00Z',
            )

        prepared, sync_dir = self.run_cli([cat_row(mid, title)], '2026-11-29T04-00-00-000Z_runtrans', now='2026-11-29T04:00:00Z')
        jobs = json.loads((sync_dir / 'download_jobs.json').read_text())['jobs']
        self.assertEqual(prepared['retry_existing_reports'], 1)
        self.assertEqual(prepared['cooled_down_retry_reports'], 0)
        self.assertEqual([j['media_id'] for j in jobs], [mid])

        # Also fail with transient error during finalize -> still never cooled down
        (sync_dir / 'download_ledger.jsonl').write_text(json.dumps({
            'media_id': mid, 'title': title, 'success': False, 'error_kind': 'FILE_HTTP_ERROR', 'http_status': 503,
            'message': 'transient 503',
        }) + '\n')
        self.run_cli([cat_row(mid, title)], '2026-11-29T04-00-00-000Z_runtrans', finalize=True, now='2026-11-29T04:05:00Z')
        manifest = json.loads((self.storage / 'manifest.json').read_text())
        rec = manifest['reports'][0]
        self.assertNotIn('retry_cooldown_until', rec)
        self.assertNotIn('missing_file_url_failures', rec)

    def test_brand_new_report_never_suppressed_and_ordered_before_retries(self):
        """Brand-new reports are never suppressed (even if same id had stale history) and always precede retries."""
        new_mid = 'mid_new_first'
        new_title = '20261127_中信期货_铜日报.pdf'
        healthy_retry_mid = 'mid_retry_0fail'
        healthy_retry_title = '20261125_银河期货_铜日报.pdf'
        prior_1fail_mid = 'mid_retry_1fail'
        prior_1fail_title = '20261110_银河期货_股指期货日报.pdf'

        # Put prior_1fail BEFORE healthy_retry in catalog & manifest to verify priority reordering
        self.write_manifest([
            manifest_record(prior_1fail_mid, prior_1fail_title),
            manifest_record(healthy_retry_mid, healthy_retry_title),
        ])
        # Even if stale ledgers mentioned new_mid twice, brand-new report MUST NOT be suppressed
        self.write_prior_job(
            '2026-11-25T04-00-00-000Z_old11111',
            [
                {'media_id': new_mid, 'title': new_title, 'success': False, 'error_kind': 'MISSING_FILE_URL'},
            ],
            checked_at='2026-11-25T04:05:00Z',
        )
        self.write_prior_job(
            '2026-11-26T04-00-00-000Z_old22222',
            [
                {'media_id': new_mid, 'title': new_title, 'success': False, 'error_kind': 'MISSING_FILE_URL'},
                {'media_id': prior_1fail_mid, 'title': prior_1fail_title, 'success': False, 'error_kind': 'MISSING_FILE_URL'},
            ],
            checked_at='2026-11-26T04:05:00Z',
        )

        rows = [
            cat_row(prior_1fail_mid, prior_1fail_title),
            cat_row(healthy_retry_mid, healthy_retry_title),
            cat_row(new_mid, new_title),
        ]
        prepared, sync_dir = self.run_cli(rows, '2026-11-27T10-00-00-000Z_order001', now='2026-11-27T10:00:00Z')
        jobs = json.loads((sync_dir / 'download_jobs.json').read_text())['jobs']

        self.assertEqual(prepared['new_reports'], 1)
        self.assertEqual(prepared['retry_existing_reports'], 2)
        self.assertEqual(prepared['cooled_down_retry_reports'], 0)
        # Strict order: brand-new first -> 0-failure retry second -> 1-failure retry last
        self.assertEqual([j['media_id'] for j in jobs], [new_mid, healthy_retry_mid, prior_1fail_mid])
        self.assertNotIn('prior_missing_file_url', jobs[0])
        self.assertNotIn('prior_missing_file_url', jobs[1])
        self.assertIs(jobs[2].get('prior_missing_file_url'), True)

    def test_cooldown_expiry_reenables_retry_and_refreshes_or_clears_state(self):
        """After cooldown expiry, retry is re-enabled; another MISSING_FILE_URL re-cools down, while success clears metadata."""
        mid = 'mid_expiring'
        title = '20261110_宝城期货_股指期货早报.pdf'
        self.write_manifest([manifest_record(
            mid,
            title,
            missing_file_url_failures=2,
            missing_file_url_job_ids=['job1', 'job2'],
            last_missing_file_url_at='2026-11-27T03:47:28+00:00',
            retry_cooldown_until='2026-12-11T03:47:28+00:00',
            retry_cooldown_reason='MISSING_FILE_URL',
            source_status='missing_file_url_cooldown',
        )])

        # Before expiry -> suppressed
        before, _ = self.run_cli([cat_row(mid, title)], '2026-12-10T10-00-00-000Z_before01', now='2026-12-10T10:00:00Z')
        self.assertEqual(before['cooled_down_retry_reports'], 1)
        self.assertEqual(before['retry_existing_reports'], 0)

        # After expiry -> re-enabled
        after, sync_exp = self.run_cli([cat_row(mid, title)], '2026-12-12T10-00-00-000Z_after001', now='2026-12-12T10:00:00Z')
        self.assertEqual(after['cooled_down_retry_reports'], 0)
        self.assertEqual(after['retry_existing_reports'], 1)

        # Fail again with MISSING_FILE_URL -> increments to 3 and sets fresh 14-day cooldown
        (sync_exp / 'download_ledger.jsonl').write_text(json.dumps({
            'media_id': mid, 'title': title, 'success': False, 'error_kind': 'MISSING_FILE_URL', 'code': 0, 'http_status': 200,
        }) + '\n')
        fin_fail, _ = self.run_cli([cat_row(mid, title)], '2026-12-12T10-00-00-000Z_after001', finalize=True, now='2026-12-12T10:02:00Z')
        self.assertEqual(fin_fail['cooled_down_retry_summary']['newly_cooled_down_this_run'], 1)
        manifest = json.loads((self.storage / 'manifest.json').read_text())
        self.assertEqual(manifest['reports'][0]['missing_file_url_failures'], 3)
        self.assertEqual(manifest['reports'][0]['retry_cooldown_until'], '2026-12-26T10:02:00+00:00')

        # Now force-retry via --include-cooled-down and succeed -> clears all cooldown fields
        forced, sync_force = self.run_cli(
            [cat_row(mid, title)],
            '2026-12-13T10-00-00-000Z_force001',
            extra_args=('--include-cooled-down',),
            now='2026-12-13T10:00:00Z',
        )
        self.assertEqual(forced['cooled_down_retry_reports'], 0)
        self.assertEqual(forced['retry_existing_reports'], 1)
        self.assertIs(forced['cooled_down_retry_summary']['include_cooled_down_override'], True)
        jobs = json.loads((sync_force / 'download_jobs.json').read_text())['jobs']
        sha, _, size = make_pdf(Path(jobs[0]['target']))
        (sync_force / 'download_ledger.jsonl').write_text(json.dumps({
            'media_id': mid, 'title': title, 'success': True, 'path': jobs[0]['target'], 'bytes': size, 'sha256': sha,
            'downloaded_at': '2026-12-13T10:01:00Z',
        }) + '\n')
        fin_ok, _ = self.run_cli(
            [cat_row(mid, title)],
            '2026-12-13T10-00-00-000Z_force001',
            finalize=True,
            extra_args=('--include-cooled-down',),
            now='2026-12-13T10:01:30Z',
        )
        self.assertEqual(fin_ok['status'], 'complete')
        manifest_after = json.loads((self.storage / 'manifest.json').read_text())
        rec = manifest_after['reports'][0]
        self.assertEqual(rec['download_status'], '已下载')
        self.assertIsNone(rec['error'])
        for field in dm.COOLDOWN_FIELDS:
            self.assertNotIn(field, rec)

    def test_finalize_idempotent_and_prepared_at_cutoff_consistent(self):
        """Re-running --finalize does not double-count same job, and prepare/finalize stay aligned across expiry boundary."""
        mid = 'mid_boundary'
        title = '20261110_恒泰期货_股指期货日报.pdf'
        self.write_manifest([manifest_record(
            mid,
            title,
            missing_file_url_failures=2,
            missing_file_url_job_ids=['job1', 'job2'],
            last_missing_file_url_at='2026-11-13T10:00:30+00:00',
            retry_cooldown_until='2026-11-27T10:00:30+00:00',
            retry_cooldown_reason='MISSING_FILE_URL',
            source_status='missing_file_url_cooldown',
        )])
        # Prepare runs 30s BEFORE expiry -> cooled down
        prepared, _ = self.run_cli([cat_row(mid, title)], '2026-11-27T10-00-00-000Z_bound001', now='2026-11-27T10:00:00Z')
        self.assertEqual(prepared['cooled_down_retry_reports'], 1)
        # Finalize runs 60s AFTER expiry -> still aligned with prepare's selection cutoff
        finalized, _ = self.run_cli([cat_row(mid, title)], '2026-11-27T10-00-00-000Z_bound001', finalize=True, now='2026-11-27T10:01:30Z')
        self.assertEqual(finalized['status'], 'complete')
        self.assertEqual(finalized['cooled_down_retry_reports'], 1)
        self.assertEqual(finalized['pending_selected_reports'], 0)

        # Idempotent finalize on a 1st-failure item does not bump failures from 1 to 2
        # and preserves exact failed_at timestamp across repeated finalize invocations
        mid2 = 'mid_idemp'
        title2 = '20261110_信达期货_股指早报.pdf'
        self.write_manifest([manifest_record(mid2, title2)])
        _, sync_idemp = self.run_cli([cat_row(mid2, title2)], '2026-11-27T11-00-00-000Z_idemp001', now='2026-11-27T11:00:00Z')
        (sync_idemp / 'download_ledger.jsonl').write_text(json.dumps({
            'media_id': mid2, 'title': title2, 'success': False, 'error_kind': 'MISSING_FILE_URL',
            'code': 0, 'http_status': 200, 'failed_at': '2026-11-27T11:00:30Z',
        }) + '\n')
        self.run_cli([cat_row(mid2, title2)], '2026-11-27T11-00-00-000Z_idemp001', finalize=True, now='2026-11-27T11:01:00Z')
        first_rec = json.loads((self.storage / 'manifest.json').read_text())['reports'][0]
        self.run_cli([cat_row(mid2, title2)], '2026-11-27T11-00-00-000Z_idemp001', finalize=True, now='2026-11-27T11:09:00Z')
        second_rec = json.loads((self.storage / 'manifest.json').read_text())['reports'][0]
        self.assertEqual(second_rec['missing_file_url_failures'], 1)
        self.assertIsNone(second_rec['retry_cooldown_until'])
        self.assertEqual(first_rec['last_missing_file_url_at'], '2026-11-27T11:00:30+00:00')
        self.assertEqual(second_rec['last_missing_file_url_at'], '2026-11-27T11:00:30+00:00')
        # Verify ledger scanner also resolves the exact failed_at timestamp (not later receipt checked_at)
        scanned = dm.load_missing_file_url_history(self.jobs_dir)
        self.assertEqual(scanned[mid2]['last_at'].isoformat(), '2026-11-27T11:00:30+00:00')

        # Also verify threshold-reaching finalize preserves exact retry_cooldown_until from failed_at
        mid3 = 'mid_idemp_thresh'
        title3 = '20261110_信达期货_股指日报.pdf'
        self.write_manifest([manifest_record(mid3, title3, missing_file_url_failures=1, missing_file_url_job_ids=['prev_job'])])
        _, sync_idemp2 = self.run_cli([cat_row(mid3, title3)], '2026-11-27T12-00-00-000Z_idemp002', now='2026-11-27T12:00:00Z')
        (sync_idemp2 / 'download_ledger.jsonl').write_text(json.dumps({
            'media_id': mid3, 'title': title3, 'success': False, 'error_kind': 'MISSING_FILE_URL',
            'code': 0, 'http_status': 200, 'failed_at': '2026-11-27T12:00:45Z',
        }) + '\n')
        self.run_cli([cat_row(mid3, title3)], '2026-11-27T12-00-00-000Z_idemp002', finalize=True, now='2026-11-27T12:01:00Z')
        r1 = json.loads((self.storage / 'manifest.json').read_text())['reports'][0]
        self.run_cli([cat_row(mid3, title3)], '2026-11-27T12-00-00-000Z_idemp002', finalize=True, now='2026-11-27T12:15:00Z')
        r2 = json.loads((self.storage / 'manifest.json').read_text())['reports'][0]
        self.assertEqual(r1['retry_cooldown_until'], '2026-12-11T12:00:45+00:00')
        self.assertEqual(r2['retry_cooldown_until'], r1['retry_cooldown_until'])
        self.assertEqual(r2['last_missing_file_url_at'], r1['last_missing_file_url_at'])

    def test_fresh_alias_newest_first_ordering_in_cooled_down_and_1fail_states(self):
        """When catalog lists [mid_fresh, mid_old] (newest-first), mid_old must neither double-count cooled_down nor overwrite mid_fresh."""
        # Case A: Cooled-down record with [mid_fresh, mid_old]
        old_dead = 'mid_old_dead'
        fresh_reupload = 'mid_fresh_reupload'
        title_a = '20261110_光大期货_股指期货日度数据跟踪.pdf'
        self.write_manifest([manifest_record(
            old_dead,
            title_a,
            missing_file_url_failures=2,
            missing_file_url_job_ids=['job1', 'job2'],
            last_missing_file_url_at='2026-11-27T03:47:28+00:00',
            retry_cooldown_until='2026-12-11T03:47:28+00:00',
            retry_cooldown_reason='MISSING_FILE_URL',
            source_status='missing_file_url_cooldown',
        )])
        prepared_a, sync_a = self.run_cli(
            [cat_row(fresh_reupload, title_a), cat_row(old_dead, title_a)],
            '2026-11-28T04-00-00-000Z_alias_a',
            now='2026-11-28T04:00:00Z',
        )
        jobs_a = json.loads((sync_a / 'download_jobs.json').read_text())['jobs']
        self.assertEqual(prepared_a['retry_existing_reports'], 1)
        self.assertEqual(prepared_a['cooled_down_retry_reports'], 0)
        self.assertEqual([j['media_id'] for j in jobs_a], [fresh_reupload])
        self.assertNotIn('prior_missing_file_url', jobs_a[0])

        # Case B: 1-failure record (not cooled down) with [mid_fresh, mid_old] alongside another 1-failure item
        old_1fail = 'mid_old_1fail'
        fresh_1fail = 'mid_fresh_1fail'
        other_1fail = 'mid_other_1fail'
        title_b = '20261110_银河期货_股指期货日报.pdf'
        title_c = '20261110_恒泰期货_股指期货日报.pdf'
        self.write_manifest([
            manifest_record(other_1fail, title_c, missing_file_url_failures=1, missing_file_url_job_ids=['job1']),
            manifest_record(old_1fail, title_b, missing_file_url_failures=1, missing_file_url_job_ids=['job1']),
        ])
        prepared_b, sync_b = self.run_cli(
            [cat_row(other_1fail, title_c), cat_row(fresh_1fail, title_b), cat_row(old_1fail, title_b)],
            '2026-11-28T05-00-00-000Z_alias_b',
            now='2026-11-28T05:00:00Z',
        )
        jobs_b = json.loads((sync_b / 'download_jobs.json').read_text())['jobs']
        self.assertEqual(prepared_b['retry_existing_reports'], 2)
        self.assertEqual(prepared_b['cooled_down_retry_reports'], 0)
        # Fresh alias stays priority 0 (before other_1fail) and is NOT overwritten by old_1fail
        self.assertEqual([j['media_id'] for j in jobs_b], [fresh_1fail, other_1fail])
        self.assertNotIn('prior_missing_file_url', jobs_b[0])
        self.assertIs(jobs_b[1].get('prior_missing_file_url'), True)


if __name__ == '__main__':
    unittest.main()
