import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

from import_manifest import REPORT_FIELDS, apply_plan, build_plan


class ImportPlanTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.pdf = self.root / 'report.pdf'
        self.pdf.write_bytes(b'%PDF-source-document')
        self.digest = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.item = {'title': '20261101-研究所-黄金周报.pdf', 'source_media_ids': ['source-a'],
                     'exchange_folder': '01_上期所', 'download_status': '已下载',
                     'relative_path': 'report.pdf', 'sha256': self.digest, 'bytes': self.pdf.stat().st_size,
                     'cloud_verified': True, 'personal_library_media_id': 'cloud-a'}

    def plan(self, items, **options):
        path = self.root / 'manifest.json'
        path.write_text(json.dumps({'summary': {'generated_at': '2026-11-10T10:00:00+00:00'}, 'reports': items}))
        return build_plan(path, **options)

    def test_content_duplicates_keep_both_reports_and_one_file(self):
        other = {**self.item, 'title': '20261102_研究所_黄金日报.pdf', 'source_media_ids': ['source-b'],
                 'personal_library_media_id': 'cloud-b'}
        plan = self.plan([self.item, other])
        self.assertEqual(plan['statistics']['reports'], 2)
        self.assertEqual(plan['statistics']['unique_file_hashes'], 1)
        self.assertEqual(str(plan['reports'][0]['report_date']), '2026-11-01')
        self.assertIsNone(plan['reports'][0]['publisher'])

    def test_deleted_source_retained_without_file(self):
        plan = self.plan([{'title': '未标日期.pdf', 'source_media_ids': ['missing'],
                           'exchange_folder': '07_跨交易所及综合', 'source_deleted': True,
                           'download_status': '源文件已删除'}])
        self.assertEqual(plan['statistics']['source_deleted'], 1)
        self.assertEqual(plan['statistics']['downloaded_reports'], 0)
        self.assertIsNone(plan['reports'][0]['sha256'])

    def test_unsafe_path_and_changed_file_rejected(self):
        with self.assertRaisesRegex(ValueError, 'leaves the storage root'):
            self.plan([{**self.item, 'relative_path': '../outside.pdf'}])
        self.pdf.write_bytes(b'%PDF-short')
        with self.assertRaisesRegex(ValueError, 'size mismatch'):
            self.plan([self.item])

    def test_duplicate_source_or_cloud_id_rejected(self):
        with self.assertRaisesRegex(ValueError, 'Duplicate source'):
            self.plan([self.item, self.item])
        with self.assertRaisesRegex(ValueError, 'Duplicate personal-library'):
            self.plan([self.item, {**self.item, 'source_media_ids': ['source-b']}])

    def test_explicit_stat_cache_hits_and_full_verify_bypasses_it(self):
        cache = self.root / 'verified.json'
        actual = hashlib.file_digest
        with patch('hashlib.file_digest', wraps=actual) as hash_pdf:
            self.plan([self.item], stat_cache=cache)
            self.plan([self.item], stat_cache=cache)
            self.assertEqual(hash_pdf.call_count, 1)
            self.plan([self.item], stat_cache=cache, full_verify=True)
            self.assertEqual(hash_pdf.call_count, 2)
        entry = json.loads(cache.read_text())['report.pdf']
        info = self.pdf.stat()
        self.assertEqual(entry, {'size': info.st_size, 'mtime_ns': info.st_mtime_ns,
                                 'ino': info.st_ino, 'sha256': self.digest})

    def test_cache_reopens_when_mtime_inode_or_expected_hash_changes(self):
        cache = self.root / 'verified.json'
        self.plan([self.item], stat_cache=cache)
        original = self.pdf.read_bytes()
        info = self.pdf.stat()
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            self.plan([{**self.item, 'sha256': 'a' * 64}], stat_cache=cache)
        self.pdf.write_bytes(original[:-1] + b'x')
        os.utime(self.pdf, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000))
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            self.plan([self.item], stat_cache=cache)
        replacement = self.root / 'replacement.pdf'
        replacement.write_bytes(original[:-1] + b'y')
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        replacement.replace(self.pdf)
        with self.assertRaisesRegex(ValueError, 'SHA-256 mismatch'):
            self.plan([self.item], stat_cache=cache)

    def test_cache_does_not_bypass_signature_size_or_path_boundary_checks(self):
        cache = self.root / 'verified.json'
        cache.write_text('invalid JSON')
        self.plan([self.item], stat_cache=cache)
        with self.assertRaisesRegex(ValueError, 'size mismatch'):
            self.plan([{**self.item, 'bytes': 1}], stat_cache=cache)
        with self.assertRaisesRegex(ValueError, 'leaves the storage root'):
            self.plan([{**self.item, 'relative_path': '../report.pdf'}], stat_cache=cache)
        data = b'XPDF-' + self.pdf.read_bytes()[5:]
        self.pdf.write_bytes(data)
        with self.assertRaisesRegex(ValueError, 'no PDF signature'):
            self.plan([{**self.item, 'sha256': hashlib.sha256(data).hexdigest()}], stat_cache=cache)

    def test_no_persistent_cache_for_arbitrary_storage_root(self):
        with patch('hashlib.file_digest', wraps=hashlib.file_digest) as hash_pdf:
            self.plan([self.item])
            self.plan([self.item])
        self.assertEqual(hash_pdf.call_count, 2)
        self.assertEqual({path.name for path in self.root.iterdir()}, {'manifest.json', 'report.pdf'})

    def test_apply_upserts_only_changed_or_new_reports_and_keeps_readback(self):
        def without_file(mid, **overrides):
            return {**self.item, 'source_media_ids': [mid], 'personal_library_media_id': None,
                    'download_status': '源文件已删除', 'source_deleted': True, **overrides}

        changed = without_file('changed')
        new = without_file('new')
        archived = without_file('archived', cloud_verified=None)
        plan = self.plan([self.item, changed, new, archived])
        same_row, changed_row, _, archived_row = plan['reports']
        prior_version = [same_row, {**changed_row, 'confidence': 'previous'},
                         {**archived_row, 'cloud_media_id': 'retained', 'sha256': self.digest,
                          'relative_path': 'archived.pdf', 'storage_root_name': 'commodity_reports'}]
        stored = [tuple(row[field] for field in REPORT_FIELDS) for row in prior_version]
        references = [
            ('source-a', self.digest, 'report.pdf', 'commodity_reports', 'cloud-a'),
            ('changed', None, None, None, None), ('new', None, None, None, None),
            ('archived', self.digest, 'archived.pdf', 'commodity_reports', 'retained')
        ]
        cursor = MagicMock()
        cursor.fetchone.side_effect = [(None,), (4, 2, 3, 3)]
        cursor.fetchall.side_effect = [list(plan['files'].items()), stored, references]
        connect = MagicMock()
        connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value = cursor
        fake_modules = {'psycopg': SimpleNamespace(connect=connect),
                        'psycopg.types.json': SimpleNamespace(Jsonb=lambda value: value)}
        with patch.dict(sys.modules, fake_modules), patch.dict(os.environ, {'PGSERVICE': 'fixture'}):
            result = apply_plan(plan)
        cursor.executemany.assert_called_once()
        query, upserts = cursor.executemany.call_args.args
        self.assertIn('ON CONFLICT(source_media_id) DO UPDATE', query)
        self.assertNotIn('user_tags', query)
        self.assertNotIn('user_notes', query)
        self.assertEqual([row['source_media_id'] for row in upserts], ['changed', 'new'])
        queries = [call.args[0] for call in cursor.execute.call_args_list]
        self.assertTrue(any('INSERT INTO ima_reports.ingestion_runs' in query for query in queries))
        self.assertTrue(any('SELECT count(*),count(sha256)' in query for query in queries))
        self.assertEqual(result['database_readback']['reports'], 4)


if __name__ == '__main__':
    unittest.main()
