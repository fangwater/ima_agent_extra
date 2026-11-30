import hashlib
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request,urlopen
from agent.silicon_web import Handler

class ReportCatalogHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);cls.server.daemon_threads=True;cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start();cls.base='http://127.0.0.1:'+str(cls.server.server_port)
    @classmethod
    def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.thread.join()
    def get(self,path,headers=None,method='GET'):
        try:r=urlopen(Request(self.base+path,headers=headers or {},method=method),timeout=20)
        except HTTPError as error:r=error
        with r:return r.status,dict(r.headers),r.read()
    def data(self,path):
        status,_,body=self.get(path);self.assertEqual(status,200);return json.loads(body)
    def test_counts_and_primary_vs_tags(self):
        b=self.data('/api/catalog/bootstrap');self.assertEqual(sum(b['summary']['by_category'].values()),b['summary']['records']);self.assertGreater(b['summary']['records'],19000)
        for category,count in b['summary']['by_category'].items():
            result=self.data('/api/catalog/reports?category='+category+'&page_size=2');self.assertEqual(result['total'],count);self.assertLessEqual(len(result['items']),2);self.assertTrue(all(r['main_category']==category for r in result['items']))
        self.assertTrue(all('media_id' not in r and 'file_path' not in r and '_search' not in r for r in self.data('/api/catalog/reports?page_size=2')['items']))
    def test_shared_taxonomy_and_independent_review_filter_contract(self):
        b=self.data('/api/catalog/bootstrap');taxonomy=b['taxonomy'];self.assertEqual(len(taxonomy['main_categories']),8);self.assertNotIn('unclassified',[v['id'] for v in taxonomy['main_categories']]);self.assertEqual(taxonomy['unclassified_state']['id'],'unclassified')
        reviewed=self.data('/api/catalog/reports?review_status=needs_review&page_size=2');self.assertEqual(reviewed['total'],b['summary']['needs_review']);self.assertTrue(all(r['needs_review'] for r in reviewed['items']))
        user=self.data('/api/catalog/reports?review_status=user_classified&page_size=2');self.assertEqual(user['total'],12);self.assertTrue(all(r['classification_status']=='user_classified' and r['main_category']=='macro_research' for r in user['items']))
        provisional=self.data('/api/catalog/reports?review_status=provisional&page_size=2');self.assertEqual(provisional['total'],16);self.assertTrue(all(r['needs_review'] for r in provisional['items']))
        for key in ('research_theme','report_form','frequency','review_status'):
            self.assertEqual(self.get('/api/catalog/reports?'+key+'=unknown-value')[0],400)

    def test_only_verified_local_pdf_sha_has_controlled_download(self):
        item=self.data('/api/catalog/reports?download_status=downloaded&page_size=1')['items'][0];url=item['pdf_url'];self.assertTrue(item['downloaded']);status,headers,body=self.get(url);self.assertEqual(status,200);self.assertEqual(hashlib.sha256(body).hexdigest(),item['sha256']);self.assertTrue(body.startswith(b'%PDF-'))
        status,ranges,prefix=self.get(url,{'Range':'bytes=0-4'});self.assertEqual(status,206);self.assertEqual(prefix,b'%PDF-');self.assertIn('Content-Range',ranges)
        self.assertEqual(self.get(url,{'If-None-Match':headers['ETag']})[0],304);self.assertEqual(self.get('/api/catalog/reports/'+'f'*64+'/pdf')[0],404);self.assertEqual(self.get(url+'?path=/etc/passwd')[0],400)
        missing=self.data('/api/catalog/reports?download_status=not_downloaded&page_size=2')['items'];self.assertTrue(all(r['pdf_url'] is None and not r['downloaded'] for r in missing))
    def test_readonly_and_parameter_boundaries(self):
        for path in ('/api/catalog/reports?path=/etc/passwd','/api/catalog/reports?page_size=101','/api/catalog/reports?page=1&page=2','/api/catalog/bootstrap?q=x'):
            self.assertEqual(self.get(path)[0],400)
        self.assertEqual(self.get('/api/catalog/reports',method='POST')[0],405);self.assertEqual(self.get('/api/catalog/reports/%2e%2e/pdf')[0],404);self.assertEqual(self.get('/api/catalog/internal-index')[0],404)
