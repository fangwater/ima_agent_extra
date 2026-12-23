import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import import_hibor as hib
import import_manifest

ROOT = Path(__file__).resolve().parents[1]
PG_BIN = Path('/mnt/nvme-raid0-28t/apps/pgsql16/bin')
try:
    import psycopg  # noqa: F401
    HAVE_PSYCOPG = True
except ImportError:
    HAVE_PSYCOPG = False


def write_index(directory, rows):
    path = directory / 'index.db'
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as con:
        con.execute('CREATE TABLE report(Id varchar PRIMARY KEY, Title, Size, Page, Author, Publish, DocTime, '
                    'UploadTime, Comment, CommentChange, Type1, Type2, Type3, DocAbstract, FileUrl, FileType, LocalPath)')
        for row in rows:
            con.execute('INSERT INTO report VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)', (
                row['Id'], row['Title'], 10, 2, '作者', row['Publish'], row['DocTime'], row['UploadTime'], '', '',
                '期货研究', row.get('Type2', '期货日报'), row.get('Type3', ''), '摘要',
                'https://signed.example/secret-token?sig=SECRET', row['FileType'], row['LocalPath']))
    return path


class HiborFixture(unittest.TestCase):
    def setUp(self):
        (ROOT / 'tmp').mkdir(exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=ROOT / 'tmp', prefix='hibor-test-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / 'files/2026-11').mkdir(parents=True)
        self.rows = []
        self.add('a1', '光大期货-铜日报：沪铜震荡-261127', '光大期货', b'%PDF-copper-a')
        self.add('a2', '光大期货-铜日报：沪铜震荡-261127', '光大期货', b'%PDF-copper-a', local='files/2026-11/dup.pdf')
        self.add('a3', '格林大华期货-早盘提示：钢材-261127', '格林大华期货', b'%PDF-steel', type3='螺纹钢，热轧卷板，铁矿石')
        self.add('a4', '某期货-宏观周报-261127', '某期货', b'%PDF-macro', type3='宏观经济')
        self.add('a5', '某期货-会议纪要-261127', '某期货', b'docx-bytes', file_type='docx', ext='docx')

    def add(self, ident, title, publisher, data, *, type3='', file_type='pdf', ext='pdf', local=None,
            upload='2026-11-27 10:00:00'):
        local = local or f'files/2026-11/{ident}.{ext}'
        (self.root / local).write_bytes(data)
        self.rows.append({'Id': ident, 'Title': title, 'Publish': publisher, 'DocTime': '2026-11-27',
                          'UploadTime': upload, 'Type3': type3, 'FileType': file_type, 'LocalPath': local})

    def plan(self, **options):
        write_index(self.root, self.rows)
        return hib.build_plan(self.root, stat_cache=self.root / 'cache.json', workers=2, **options)


class ImportHiborPlanTest(HiborFixture):
    def test_plan_rows_namespaced_and_never_contain_signed_urls(self):
        plan = self.plan()
        dumped = json.dumps(plan['reports'], ensure_ascii=False, default=str)
        self.assertNotIn('signed.example', dumped)
        self.assertNotIn('SECRET', dumped)
        self.assertTrue(all(r['source_media_id'].startswith('hibor:') for r in plan['reports']))
        stats = plan['statistics']
        self.assertEqual(stats['reports'], 5)
        self.assertEqual(stats['pdf_registered_reports'], 4)
        self.assertEqual(stats['unique_pdf_sha256'], 3)
        self.assertEqual(stats['hibor_internal_duplicate_pdf_rows'], 1)
        self.assertEqual(stats['non_pdf_recorded_not_digested'], 1)
        self.assertEqual(stats['non_nvme_paths'], 0)
        docx = next(r for r in plan['reports'] if r['source_media_id'] == 'hibor:a5')
        self.assertIsNone(docx['sha256'])
        self.assertEqual(docx['metadata']['download_status'], '非PDF格式，暂不纳入消化')

    def test_title_date_publisher_and_availability(self):
        row = next(r for r in self.plan()['reports'] if r['source_media_id'] == 'hibor:a1')
        self.assertEqual(row['title'], '20261127_光大期货_铜日报：沪铜震荡.pdf')
        self.assertEqual(str(row['report_date']), '2026-11-27')
        self.assertEqual(row['publisher'], '光大期货')
        self.assertEqual(row['source_available_at'].isoformat(), '2026-11-27T10:00:00+08:00')
        self.assertEqual(row['products'], ['铜'])

    def test_type3_is_a_recorded_hint_and_unrecognized_titles_are_out_of_scope(self):
        rows = {r['source_media_id']: r for r in self.plan()['reports']}
        steel = rows['hibor:a3']
        self.assertIn('螺纹钢', steel['products'])
        self.assertEqual(sorted(steel['metadata']['products_from_type3']), ['热轧卷板', '螺纹钢', '铁矿石'])
        self.assertIn('Type3', steel['classification_basis'])
        macro = rows['hibor:a4']
        self.assertFalse(macro['metadata']['in_futures_scope'])
        self.assertEqual(macro['exchange_folder'], hib.UNCLASSIFIED_FOLDER)

    def test_financial_futures_and_commodity_aliases_are_in_scope(self):
        self.add('f1', '宝城期货-国债期货早报-261127', '宝城期货', b'%PDF-t-bond')
        self.add('f2', '招商期货-金融期货早班车-261127', '招商期货', b'%PDF-fin-fut')
        self.add('f3', '华泰期货-聚烯烃日报：PE再度去库-261127', '华泰期货', b'%PDF-poly')
        self.add('f4', '永安期货-铁合金早报-261127', '永安期货', b'%PDF-alloy')
        self.add('f5', '西南期货-氢氧化锂专题-261126', '西南期货', b'%PDF-lioh')
        self.add('f6', '五矿期货-专题报告：MEG偏紧格局-261127', '五矿期货', b'%PDF-meg')
        self.add('f7', '某券商-信用债跟踪周报-261127', '某券商', b'%PDF-credit')
        rows = {r['source_media_id']: r for r in self.plan()['reports']}
        for mid, expected_prod in (
            ('hibor:f1', '国债期货'),
            ('hibor:f2', '金融期货'),
            ('hibor:f3', '聚烯烃'),
            ('hibor:f4', '铁合金'),
            ('hibor:f5', '氢氧化锂'),
            ('hibor:f6', '乙二醇'),
        ):
            self.assertTrue(rows[mid]['metadata']['in_futures_scope'], mid)
            self.assertIn(expected_prod, rows[mid]['products'], mid)
        self.assertFalse(rows['hibor:f7']['metadata']['in_futures_scope'])

    def test_exact_overlap_and_title_only_near_duplicate_flags(self):
        copper = hashlib.sha256(b'%PDF-copper-a').hexdigest()
        ima = [
            {'source_media_id': 'ima-1', 'title': '20261127_光大期货_铜日报：沪铜震荡.pdf', 'publisher': '光大期货',
             'report_date': '2026-11-27', 'sha256': copper},
            {'source_media_id': 'ima-2', 'title': '20261127_格林大华期货_【早盘提示】钢材.pdf',
             'publisher': '格林大华期货', 'report_date': '2026-11-27', 'sha256': 'f' * 64},
        ]
        plan = self.plan(ima_rows=ima, done_shas={copper})
        rows = {r['source_media_id']: r for r in plan['reports']}
        self.assertTrue(rows['hibor:a1']['metadata']['exact_sha_overlap_ima'])
        self.assertIsNone(rows['hibor:a1']['metadata']['near_duplicate'])
        near = rows['hibor:a3']['metadata']['near_duplicate']
        self.assertEqual(near['source_media_ids'], ['ima-2'])
        self.assertIsNotNone(rows['hibor:a3']['sha256'])  # flagged, never skipped
        self.assertEqual(plan['statistics']['exact_sha_overlap_with_ima_unique_pdfs'], 1)
        self.assertEqual(plan['statistics']['exact_sha_overlap_already_digested'], 1)

    def test_stat_cache_avoids_rehash_until_file_changes(self):
        self.plan()
        with patch.object(hib, '_hash_one', side_effect=AssertionError('rehashed')):
            self.assertEqual(self.plan()['statistics']['hash']['cache_hits'], 4)
        (self.root / 'files/2026-11/a3.pdf').write_bytes(b'%PDF-steel-changed')
        self.assertEqual(self.plan()['statistics']['hash']['hashed'], 1)

    def test_unsafe_paths_rejected(self):
        for bad in ('../x.pdf', '/abs/x.pdf', 'other/x.pdf', 'files/../../x.pdf', '/report-data/../escape.pdf'):
            with self.assertRaises(ValueError):
                hib.safe_relative(bad)
        self.assertEqual(
            hib.safe_relative('/report-data/2017-01/2017-01-02/abc.pdf'),
            'files/2017-01/2017-01-02/abc.pdf',
        )

    def test_history_filepath_index_schema_is_supported(self):
        hist_dir = self.root / 'hist'
        (hist_dir / 'files/2017-01/2017-01-02').mkdir(parents=True)
        (hist_dir / 'files/2017-01/2017-01-02/h1.pdf').write_bytes(b'%PDF-hist-1')
        idx = hist_dir / 'index.db'
        with sqlite3.connect(idx) as con:
            con.execute(
                'CREATE TABLE report(Id varchar PRIMARY KEY, Title, Size, Page, Author, Publish, DocTime, '
                'UploadTime, Comment, CommentChange, Type1, Type2, Type3, DocAbstract, FilePath, FileType)'
            )
            con.execute(
                'INSERT INTO report VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ('h1', '中信期货-螺纹钢日报-170102', 120, 4, '张三', '中信期货', '2017-01-02',
                 '2017-01-02 18:00:00', '', '', '期货研究', '期货日报', '螺纹钢', '',
                 '/report-data/2017-01/2017-01-02/h1.pdf', 'pdf'),
            )
        plan = hib.build_plan(
            hist_dir,
            stat_cache=hist_dir / 'cache.json',
            workers=1,
            storage_root_name='hibor_futures_reports_history_2017_2024',
        )
        self.assertEqual(plan['storage_root_name'], 'hibor_futures_reports_history_2017_2024')
        self.assertEqual(len(plan['reports']), 1)
        r = plan['reports'][0]
        self.assertEqual(r['source_media_id'], 'hibor:h1')
        self.assertEqual(r['storage_root_name'], 'hibor_futures_reports_history_2017_2024')
        self.assertEqual(r['relative_path'], 'files/2017-01/2017-01-02/h1.pdf')
        self.assertIsNotNone(r['sha256'])

    def test_normalization(self):
        self.assertEqual(hib.normalize_publisher('光大期货有限公司'), '光大')
        self.assertEqual(hib.normalize_title_body('【华宝晨讯】碳酸锂 弱势-20261127.pdf', '华宝期货'),
                         hib.normalize_title_body('华宝晨讯：碳酸锂弱势', '华宝期货'))


def _free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@unittest.skipUnless((PG_BIN / 'initdb').exists() and HAVE_PSYCOPG, 'PostgreSQL 16 binaries or psycopg unavailable')
class HiborImaIsolationPgTest(HiborFixture):
    """Real throwaway PG cluster (unix socket only, under project tmp) for import interaction regressions."""

    @classmethod
    def setUpClass(cls):
        (ROOT / 'tmp').mkdir(exist_ok=True)
        cls.cluster = Path(tempfile.mkdtemp(dir=ROOT / 'tmp', prefix='pgt-'))
        cls.port = _free_port()
        env = {**os.environ, 'TZ': 'UTC'}
        subprocess.run([PG_BIN / 'initdb', '-D', cls.cluster / 'data', '-A', 'trust', '-U', 'tester', '--no-sync'],
                       check=True, capture_output=True, env=env)
        subprocess.run([PG_BIN / 'pg_ctl', '-D', cls.cluster / 'data', '-l', cls.cluster / 'log', '-w', '-o',
                        f"-k {cls.cluster} -c listen_addresses='' -p {cls.port} -c fsync=off", 'start'],
                       check=True, capture_output=True, env=env)
        subprocess.run([PG_BIN / 'createdb', '-h', cls.cluster, '-p', str(cls.port), '-U', 'tester', 'ima_reports'],
                       check=True, capture_output=True, env=env)
        cls.dsn = f'host={cls.cluster} port={cls.port} user=tester dbname=ima_reports'

    @classmethod
    def tearDownClass(cls):
        subprocess.run([PG_BIN / 'pg_ctl', '-D', cls.cluster / 'data', '-m', 'immediate', 'stop'], capture_output=True)
        shutil.rmtree(cls.cluster, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.env = patch.dict(os.environ, {'IMA_RESEARCH_DATABASE_URL': self.dsn})
        self.env.start()
        self.addCleanup(self.env.stop)
        import psycopg
        with psycopg.connect(self.dsn, autocommit=True) as con:
            con.execute('DROP SCHEMA IF EXISTS ima_reports CASCADE')
        self.ima_dir = self.root / 'ima'
        self.ima_dir.mkdir()
        (self.ima_dir / 'copper.pdf').write_bytes(b'%PDF-copper-a')
        self.copper = hashlib.sha256(b'%PDF-copper-a').hexdigest()

    def ima_import(self, *, generated='2026-11-28T10:00:00+00:00', deleted=False):
        item = {'title': '20261127_光大期货_铜日报：沪铜震荡.pdf', 'source_media_ids': ['ima-1'],
                'exchange_folder': '01_上期所', 'products': ['铜'], 'cloud_verified': True,
                'personal_library_media_id': 'cloud-1'}
        if deleted:
            item.update(source_deleted=True, download_status='源文件已删除')
        else:
            item.update(download_status='已下载', relative_path='copper.pdf', sha256=self.copper,
                        bytes=len(b'%PDF-copper-a'))
        manifest = self.ima_dir / 'manifest.json'
        manifest.write_text(json.dumps({'summary': {'generated_at': generated}, 'reports': [item]}))
        plan = import_manifest.build_plan(manifest, stat_cache=self.ima_dir / 'v.json')
        return import_manifest.apply_plan(plan)

    def hibor_import(self):
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(self.dsn, row_factory=dict_row) as con:
            con.read_only = True
            ima, done = hib.fetch_reference(con)
        plan = self.plan(ima_rows=ima, done_shas=done)
        with psycopg.connect(self.dsn, row_factory=dict_row) as con:
            return plan, hib.apply_plan(plan, con)

    def db_rows(self, pattern):
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(self.dsn, row_factory=dict_row) as con:
            return {r['source_media_id']: r for r in con.execute(
                'SELECT source_media_id, sha256, source_deleted, updated_at, user_tags, user_notes, metadata, '
                'storage_root_name FROM ima_reports.reports WHERE source_media_id LIKE %s', (pattern,))}

    def sql(self, query, params=()):
        import psycopg
        with psycopg.connect(self.dsn, autocommit=True) as con:
            cursor = con.execute(query, params)
            return cursor.fetchall() if cursor.description else []

    def test_ima_and_hibor_imports_never_mutate_each_other(self):
        self.ima_import()
        ima_before = self.db_rows('ima-%')
        plan, first = self.hibor_import()
        self.assertEqual(first['inserted_reports'], 5)
        self.assertEqual(first['new_files'], 2)  # copper PDF reuses the IMA files row
        self.assertEqual(self.db_rows('ima-%'), ima_before)
        hibor_before = self.db_rows('hibor:%')
        self.assertTrue(hibor_before['hibor:a1']['metadata']['exact_sha_overlap_ima'])
        # Repeated IMA syncs (apply + repeat apply), including the IMA row becoming source-deleted,
        # must leave every Hibor row untouched.
        self.ima_import(generated='2026-11-29T10:00:00+00:00')
        self.ima_import(generated='2026-11-29T10:00:00+00:00')
        self.ima_import(generated='2026-11-30T10:00:00+00:00', deleted=True)
        self.assertEqual(self.db_rows('hibor:%'), hibor_before)
        self.assertTrue(self.db_rows('ima-%')['ima-1']['source_deleted'])
        # Hibor never writes ingestion_runs, so the IMA "older manifest" guard is unaffected.
        self.assertEqual(self.sql("SELECT count(*) FROM ima_reports.ingestion_runs")[0][0], 3)
        self.assertEqual(self.sql("SELECT count(*) FROM ima_reports.source_ingestion_runs")[0][0], 1)

    def test_repeat_hibor_apply_is_a_noop_and_preserves_manual_fields(self):
        self.ima_import()
        self.hibor_import()
        self.sql("UPDATE ima_reports.reports SET user_tags='{keep}', user_notes='note', "
                 "metadata = metadata || '{\"manual\": 1}' WHERE source_media_id='hibor:a3'")
        before = self.db_rows('hibor:%')
        _, again = self.hibor_import()
        self.assertEqual((again['inserted_reports'], again['updated_reports'], again['new_files']), (0, 0, 0))
        self.assertEqual(self.db_rows('hibor:%'), before)
        self.assertEqual(before['hibor:a3']['user_tags'], ['keep'])
        self.assertEqual(before['hibor:a3']['metadata']['manual'], 1)
        dup = self.sql("SELECT count(*) FROM (SELECT source_media_id FROM ima_reports.reports GROUP BY 1 "
                       "HAVING count(*) > 1) q")[0][0]
        self.assertEqual(dup, 0)

    def test_missing_file_on_reimport_preserves_previous_reference(self):
        self.ima_import()
        self.hibor_import()
        (self.root / 'files/2026-11/a3.pdf').unlink()
        _, result = self.hibor_import()
        row = self.db_rows('hibor:a3')['hibor:a3']
        self.assertIsNotNone(row['sha256'])
        self.assertEqual(row['metadata']['download_status'], '本地文件缺失或不可读')
        self.assertEqual(result['database_readback']['reports'], 5)

    def test_hibor_refuses_foreign_ids(self):
        plan = self.plan()
        plan['reports'][0]['source_media_id'] = 'ima-1'
        with self.assertRaisesRegex(ValueError, 'non-Hibor'):
            hib.apply_plan(plan, connection=object())

    def test_multiple_hibor_storage_roots_coexist_without_overwriting(self):
        self.ima_import()
        self.hibor_import()
        rt_before = self.db_rows('hibor:%')
        hist_dir = self.root / 'hist2'
        (hist_dir / 'files/2017-01/2017-01-02').mkdir(parents=True)
        (hist_dir / 'files/2017-01/2017-01-02/h99.pdf').write_bytes(b'%PDF-hist-99')
        with sqlite3.connect(hist_dir / 'index.db') as con:
            con.execute(
                'CREATE TABLE report(Id varchar PRIMARY KEY, Title, Size, Page, Author, Publish, DocTime, '
                'UploadTime, Comment, CommentChange, Type1, Type2, Type3, DocAbstract, FilePath, FileType)'
            )
            con.execute(
                'INSERT INTO report VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                ('h99', '国泰君安期货-铜周报-170102', 200, 5, '李四', '国泰君安期货', '2017-01-02',
                 '2017-01-02 19:00:00', '', '', '期货研究', '期货周报', '铜', '',
                 '/report-data/2017-01/2017-01-02/h99.pdf', 'pdf'),
            )
        import psycopg
        from psycopg.rows import dict_row
        with psycopg.connect(self.dsn, row_factory=dict_row) as con:
            con.read_only = True
            ima, done = hib.fetch_reference(con)
        hplan = hib.build_plan(
            hist_dir,
            stat_cache=hist_dir / 'cache.json',
            workers=1,
            storage_root_name='hibor_futures_reports_history_2017_2024',
            ima_rows=ima,
            done_shas=done,
        )
        with psycopg.connect(self.dsn, row_factory=dict_row) as con:
            res = hib.apply_plan(hplan, con)
        self.assertEqual(res['inserted_reports'], 1)
        self.assertEqual(res['previously_imported_absent_from_index'], 5)
        roots = dict(self.sql('SELECT name, directory FROM ima_reports.storage_roots'))
        self.assertEqual(roots['hibor_futures_reports'], str(self.root.resolve()))
        self.assertEqual(roots['hibor_futures_reports_history_2017_2024'], str(hist_dir.resolve()))
        after = self.db_rows('hibor:%')
        for k, v in rt_before.items():
            self.assertEqual(after[k], v)
        self.assertEqual(after['hibor:h99']['storage_root_name'], 'hibor_futures_reports_history_2017_2024')


if __name__ == '__main__':
    unittest.main()
