"""Real read-only HTTP/PG boundary checks, no imports or mutations."""
import hashlib
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request,urlopen
from http.server import ThreadingHTTPServer
from agent.silicon_web import Handler,db

class SiliconHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);cls.server.daemon_threads=True
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.base='http://127.0.0.1:'+str(cls.server.server_address[1])
    @classmethod
    def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.thread.join()
    def get(self,path,headers=None):return urlopen(Request(self.base+path,headers=headers or {}),timeout=10)
    def data(self,path):
        with self.get(path) as response:return json.load(response)
    def test_live_latest_counts_and_readonly_connection(self):
        with db() as c:
            self.assertEqual(c.execute('SHOW transaction_read_only').fetchone()['transaction_read_only'],'on')
            count=c.execute('SELECT count(*) AS n FROM (SELECT DISTINCT ON(source_sha256,external_id) id FROM ima_reports.analysis_silicon_archive ORDER BY source_sha256,external_id,version DESC) x').fetchone()['n']
        self.assertEqual(self.data('/api/bootstrap')['overview']['records'],count)
        self.assertEqual(self.data('/api/records?page_size=3')['total'],count)
    def test_filter_statistics_and_pagination_share_scope(self):
        for values in ({'scope':'viewpoints'},{'commodity':'polysilicon','category':'inventory'},{'date_from':'2026-11-04','date_to':'2026-11-06'},{'q':'库存','status':'needs_review'}):
            query=urlencode(values);page=self.data('/api/records?'+query+'&page_size=2')
            overview=self.data('/api/bootstrap?'+query)['overview'];coverage=self.data('/api/coverage?'+query);reports=self.data('/api/reports?'+query)
            self.assertEqual(page['total'],overview['records']);self.assertEqual(page['summary'],overview)
            self.assertEqual(coverage['summary']['records'],page['total']);self.assertEqual(reports['total'],overview['sources'])
            self.assertLessEqual(len(page['items']),2)
        self.assertEqual(sum(self.data('/api/records?scope=viewpoints&commodity='+code)['total'] for code in ('industrial_silicon','polysilicon')),165)
        pages=[p for code in ('industrial_silicon','polysilicon') for p in self.data('/api/coverage?commodity='+code)['items']]
        pages={p['source_sha256']:p for p in pages}.values();self.assertEqual(sum(len(p['unreviewed_or_incomplete_pages']) for p in pages),833)
    def test_signed_unknown_unit_bound_and_actual_subject_preserved(self):
        r=self.data('/api/records/e531b093-ac67-5421-9494-3a6aa2295f89')['record']
        self.assertEqual(r['value'],'-435');self.assertIsNone(r['unit']);self.assertIn('单位',r['missing_labels'])
        r=self.data('/api/records/eb79c09d-da1b-54ec-a6ab-3da6b9a69486')['record']
        self.assertIn('8.5',r['value_display']);self.assertIn('下方',r['value_display']);self.assertIsNone(r['statistical_period_end'])
        r=self.data('/api/records/5ea28b0a-786b-5fa9-8dd4-0057ab455767')['record']
        self.assertNotEqual(r['subject'],r['commodity']);self.assertIn('DMC',r['subject'])
    def test_no_paths_injection_mutations_or_unbounded_query(self):
        for path,code in [('/AGENTS.md',404),('/%2e%2e/AGENTS.md',404),('/api/records?sort=metric%3BDROP',400),('/api/records?page_size=10000',400),('/api/records?date_from=bad',400),('/api/records?scope=invalid',400),('/api/records/not-a-uuid',404)]:
            with self.subTest(path=path),self.assertRaises(HTTPError) as error:self.get(path)
            self.assertEqual(error.exception.code,code)
            message=error.exception.read().decode();self.assertNotIn('/mnt/',message);self.assertNotIn('psycopg',message)
        attack=urlencode({'publisher':"' OR 1=1 --"});self.assertEqual(self.data('/api/records?'+attack)['total'],0)
        with self.assertRaises(HTTPError) as error:urlopen(Request(self.base+'/api/records',data=b'{}',method='POST'))
        self.assertEqual(error.exception.code,405)
    def test_static_and_original_pdf_ranges(self):
        for path in ('/','/assets/app.js','/assets/styles.css'):
            with self.get(path) as response:self.assertEqual(response.status,200)
        sha='425198ce5253f227c48989cff5ed3ed7e373678b68af78a6b586f08aab9b182a';path='/api/reports/'+sha+'/pdf'
        with self.get(path,{'Range':'bytes=0-3'}) as response:
            self.assertEqual(response.status,206);self.assertEqual(response.read(),b'%PDF');self.assertIn('bytes 0-3/',response.headers['Content-Range'])
        with self.get(path) as response:self.assertEqual(hashlib.sha256(response.read()).hexdigest(),sha)
        with self.assertRaises(HTTPError) as error:self.get(path,{'Range':'bytes=999999999999-'})
        self.assertEqual(error.exception.code,416)
        with self.assertRaises(HTTPError) as error:self.get('/api/reports/'+'0'*64+'/pdf')
        self.assertEqual(error.exception.code,404)

if __name__=='__main__':unittest.main()
