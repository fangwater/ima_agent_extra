import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from agent.ima_catalog_index import ROOT, build_index, load_latest
from classify_reports import classify


TITLE = '样本期货_黄金库存日报.pdf'
OTHER = '样本期货_铜库存日报.pdf'
PDF = b'%PDF-1.4 synthetic report A'
DIFFERENT = b'%PDF-1.4 synthetic report B'


def md5(data):
    return hashlib.md5(data, usedforsecurity=False).hexdigest()


class DailyManifestM1Test(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tmp')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.storage = self.root / '商品期货研报'
        self.storage.mkdir()
        self.sync = self.root / 'sync'
        self.manifest = self.storage / 'manifest.json'
        self.catalog_path = self.root / 'catalog.json'

    def record(self, mid, title=TITLE, data=PDF, *, with_md5=False, missing=False):
        record = {'title': title, 'source_media_ids': [mid], **classify(title),
                  'download_status': '待下载', 'source_deleted': missing}
        if data is not None:
            file = self.storage / record['exchange_folder'] / title
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(data)
            record.update(local_path=str(file), relative_path=file.relative_to(self.storage).as_posix(),
                          bytes=len(data), sha256=hashlib.sha256(data).hexdigest(), download_status='已下载')
            if with_md5:
                record['md5_sum'] = md5(data).upper()
        return record

    def manifest_with(self, *records):
        self.manifest.write_text(json.dumps({'summary': {}, 'reports': records}))

    def catalog(self, *rows):
        value = {'complete': True, 'recursive': True, 'knowledge_base_id': 'root',
                 'collected_at': '2026-11-24T10:00:00Z', 'knowledge_list': list(rows)}
        self.catalog_path.write_text(json.dumps(value))
        return value

    def item(self, mid, title=TITLE, data=PDF, **fields):
        return {'media_type': 1, 'media_id': mid, 'title': title,
                'file_size': len(data), 'md5_sum': md5(data), 'update_time': 1795514400, **fields}

    def run_manifest(self, finalize=False):
        command = [sys.executable, str(ROOT / 'scripts/ima_daily_manifest.py'), str(self.catalog_path),
                   '--root', str(self.root), '--sync-directory', str(self.sync)]
        if finalize:
            command.append('--finalize')
        result = subprocess.run(command, cwd=ROOT, capture_output=True, check=True, text=True)
        return json.loads(result.stdout)

    def jobs(self):
        return json.loads((self.sync / 'download_jobs.json').read_text())['jobs']

    def reused(self):
        return json.loads((self.sync / 'reused_downloads.json').read_text())

    def ledger(self):
        return [json.loads(line) for line in (self.sync / 'download_ledger.jsonl').read_text().splitlines()]

    def reports(self):
        return json.loads(self.manifest.read_text())['reports']

    def download(self, job, data=PDF):
        file = Path(job['target'])
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(data)
        (self.sync / 'download_ledger.jsonl').write_text(json.dumps({
            'media_id': job['media_id'], 'success': True, 'path': str(file),
            'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest(),
        }) + '\n')

    def test_tier_one_skip_retry_and_prefer_latest_including_not_visible(self):
        self.manifest_with(self.record('downloaded'), self.record('retry', OTHER, None),
                           self.record('deleted-known', '样本期货_钢材周报.pdf', None, missing=True))
        deleted = self.item('deleted-known', '样本期货_钢材周报.pdf')
        build_index(self.catalog(deleted), root=self.root)
        build_index(self.catalog(), root=self.root)
        fallback = self.root / 'data/subscription_web_catalog.json'
        fallback.write_text(json.dumps({'knowledge_list': []}))
        self.catalog(self.item('downloaded', '样本期货_铜日报.pdf', DIFFERENT),
                     self.item('retry', OTHER), deleted)
        receipt = self.run_manifest()
        self.assertEqual(receipt['new_catalog_media_ids'], 2)
        self.assertEqual(receipt['retry_existing_reports'], 1)
        self.assertEqual([job['media_id'] for job in self.jobs()], ['retry'])

    def test_deleted_report_can_retry_with_new_source_using_legacy_fallback(self):
        self.manifest_with(self.record('deleted', TITLE, None, missing=True))
        fallback = self.root / 'data/subscription_web_catalog.json'
        fallback.parent.mkdir()
        fallback.write_text(json.dumps({'knowledge_list': [self.item('deleted')]}))
        self.catalog(self.item('deleted'), self.item('replacement'))
        self.run_manifest()
        self.assertEqual([job['media_id'] for job in self.jobs()], ['replacement'])

    def test_tier_two_backfills_and_reuses_with_idempotent_safe_ledger_receipt(self):
        old = self.record('local')
        old['md5_sum'] = 'invalid checksum'
        self.manifest_with(old)
        self.catalog(self.item('local'), self.item('same-title', '样本期货_ 黄金库存日报.pdf'),
                     self.item('other-title', OTHER))
        self.run_manifest()
        self.assertEqual(self.jobs(), [])
        [receipt] = self.reused()
        self.assertEqual(set(receipt), {'media_id', 'title', 'success', 'path', 'bytes', 'sha256',
                                        'downloaded_at', 'reused_local_md5'})
        self.assertEqual((receipt['media_id'], receipt['path']), ('other-title', old['local_path']))
        self.run_manifest(finalize=True)
        self.run_manifest(finalize=True)
        original, reused = self.reports()
        self.assertEqual(original['source_media_ids'], ['local', 'same-title'])
        self.assertEqual(original['md5_sum'], md5(PDF))
        self.assertTrue(reused['local_sha256_verified'])
        self.assertTrue(reused['reused_local_md5'])
        self.assertEqual(reused['relative_path'], old['relative_path'])
        self.assertEqual([entry['media_id'] for entry in self.ledger()], ['other-title'])

    def test_tier_three_hashes_legacy_title_and_keeps_distinct_content(self):
        original = self.record('legacy')
        self.manifest_with(original)
        same = self.item('same', '样本期货_ 黄金库存日报.pdf')
        different = self.item('different', TITLE, DIFFERENT)
        self.catalog(same, different)
        self.run_manifest()
        [job] = self.jobs()
        self.assertEqual(job['media_id'], 'different')
        suffix = hashlib.sha256(b'different').hexdigest()[:12]
        self.assertTrue(job['target'].endswith(f'__{suffix}.pdf'))
        self.download(job, DIFFERENT)
        self.run_manifest(finalize=True)
        self.assertEqual([row['source_media_ids'] for row in self.reports()], [['legacy', 'same'], ['different']])
        self.assertEqual(Path(original['local_path']).read_bytes(), PDF)
        self.assertEqual(len({row['sha256'] for row in self.reports()}), 2)

    def test_title_match_without_valid_md5_preserves_legacy_behavior(self):
        self.manifest_with(self.record('old', with_md5=True))
        row = self.item('unknown')
        row['md5_sum'] = 'g' * 32
        self.catalog(row)
        self.assertEqual(self.run_manifest(finalize=True)['status'], 'complete')
        self.assertEqual(self.jobs(), [])
        self.assertEqual(self.reports()[0]['source_media_ids'], ['old', 'unknown'])

    def test_catalog_backfill_does_not_override_conflicting_local_content(self):
        self.manifest_with(self.record('old'))
        self.catalog(self.item('old', TITLE, DIFFERENT), self.item('new', TITLE, DIFFERENT))
        self.run_manifest()
        [job] = self.jobs()
        self.assertEqual(job['media_id'], 'new')
        self.download(job, DIFFERENT)
        self.run_manifest(finalize=True)
        self.assertEqual([row['md5_sum'] for row in self.reports()], [md5(PDF), md5(DIFFERENT)])

    def test_same_batch_content_downloads_once_per_pair_and_targets_are_distinct(self):
        self.manifest_with()
        self.catalog(self.item('primary'), self.item('alias'), self.item('reused', OTHER),
                     self.item('distinct', TITLE, DIFFERENT))
        self.run_manifest()
        first, second = self.jobs()
        self.assertEqual((first['media_id'], second['media_id']), ('primary', 'distinct'))
        self.assertEqual(Path(first['target']).name, TITLE)
        self.assertTrue(second['target'].endswith('__' + hashlib.sha256(b'distinct').hexdigest()[:12] + '.pdf'))
        self.assertEqual(self.reused(), [])
        self.download(first)
        result = self.run_manifest(finalize=True)
        self.assertEqual(result['pending_new_reports'], 1)
        primary, reused, distinct = self.reports()
        self.assertEqual(primary['source_media_ids'], ['primary', 'alias'])
        self.assertEqual(reused['local_path'], primary['local_path'])
        self.assertFalse(distinct.get('local_path'))
        self.assertTrue(self.ledger()[1]['reused_local_md5'])

    def test_mismatched_batch_bytes_are_never_bound_to_a_deferred_title(self):
        self.manifest_with()
        self.catalog(self.item('primary'), self.item('second', OTHER))
        self.run_manifest()
        self.download(self.jobs()[0], DIFFERENT)
        receipt = self.run_manifest(finalize=True)
        self.assertEqual(receipt['pending_new_reports'], 1)
        self.assertEqual(self.reports()[1]['download_status'], '待下载')
        self.assertEqual(self.reused(), [])
        self.assertEqual(len(self.ledger()), 1)

    def test_wrong_size_missing_and_external_files_do_not_supply_tier_two(self):
        old = self.record('old', with_md5=True)
        outside = self.root / 'outside.pdf'
        outside.write_bytes(PDF)
        Path(old['local_path']).unlink()
        Path(old['local_path']).symlink_to(outside)
        second = self.record('other', OTHER, DIFFERENT, with_md5=True)
        self.manifest_with(old, second)
        wrong_size = self.item('wrong-size', '样本期货_黄金周报.pdf', DIFFERENT)
        wrong_size['file_size'] += 1
        self.catalog(self.item('external', '样本期货_铜周报.pdf'), wrong_size)
        self.run_manifest()
        self.assertEqual([job['media_id'] for job in self.jobs()], ['external', 'wrong-size'])
        self.assertEqual(self.reused(), [])

    def test_finalize_refreshes_versioned_index_and_remains_idempotent(self):
        self.manifest_with()
        (self.root / 'agent').mkdir()
        (self.root / 'agent/ima_catalog_index.py').touch()
        self.catalog(self.item('new'))
        self.assertNotIn('catalog_index_refresh', self.run_manifest())
        receipt = self.run_manifest(finalize=True)
        self.assertEqual(receipt['catalog_index_refresh']['events']['added'], 1)
        self.assertEqual(receipt['catalog_index_refresh']['state'], 'succeeded')
        self.assertIn('new', load_latest(self.root)['records'])
        self.assertEqual(receipt['catalog_index_refresh'], self.run_manifest(finalize=True)['catalog_index_refresh'])

    def test_bad_index_refresh_leaves_manifest_receipt_successful(self):
        self.manifest_with()
        (self.root / 'agent').mkdir()
        (self.root / 'agent/ima_catalog_index.py').touch()
        source = self.catalog()
        source['recursive'] = False
        self.catalog_path.write_text(json.dumps(source))
        receipt = self.run_manifest(finalize=True)
        self.assertEqual(receipt['catalog_index_refresh'], {'state': 'failed'})
        self.assertEqual(receipt['status'], 'complete')


if __name__ == '__main__':
    unittest.main()
