import csv
import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request,urlopen
from PIL import Image
from agent.silicon_web import Handler
from scripts.report_digest_readback import all_claims

class DigestHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler);cls.server.daemon_threads=True;cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start();cls.base='http://127.0.0.1:'+str(cls.server.server_port)
    @classmethod
    def tearDownClass(cls):cls.server.shutdown();cls.server.server_close();cls.thread.join()
    def get(self,path,headers=None,method='GET'):
        try:r=urlopen(Request(self.base+path,headers=headers or {},method=method),timeout=20)
        except HTTPError as e:r=e
        with r:return r.status,dict(r.headers),r.read()
    def data(self,path):
        status,_,body=self.get(path);self.assertEqual(status,200);return json.loads(body)
    def all_claims(self,query=''):
        return all_claims(self.data,query)
    def test_layers_count_scope_and_all_research_inputs(self):
        b=self.data('/api/digests/bootstrap');self.assertGreaterEqual(b['summary']['reports'],3);self.assertGreaterEqual(b['summary']['claims'],27);self.assertTrue(b['counts_complete']);self.assertEqual(b['current_total'],b['summary']['reports']);self.assertIn('unprocessed',b['count_scope'])
        data=self.all_claims('panel=data');views=self.all_claims('panel=views');self.assertEqual(data['total'],b['summary']['data']);self.assertEqual(views['total'],b['summary']['views']);self.assertEqual(data['total']+views['total'],b['summary']['claims']);self.assertTrue(all(c['kind'] in {'observed','estimate'} for c in data['items']));self.assertTrue(all(c['kind'] in {'forecast','viewpoint','derived'} for c in views['items']))
        inputs=self.data('/api/digests/inputs');self.assertEqual(len(inputs['claims']),b['summary']['claims']);self.assertTrue(all(not c['backtest_ready'] and c['comparison_eligibility']['eligible'] is False for c in inputs['claims']));self.assertTrue(all(c['kind']=='forecast' and c['metric_category']=='price' and c['price_direction'] in {'up','down','flat'} and not c['backtest_ready'] for c in self.data('/api/digests/factors')['claims']))
        status,headers,body=self.get('/api/digests/inputs?format=csv');self.assertEqual(status,200);self.assertIn('attachment',headers['Content-Disposition']);self.assertEqual(len(list(csv.DictReader(io.StringIO(body.decode('utf-8-sig'))))),b['summary']['claims'])
    def test_source_roles_counts_and_non_numeric_chart_drilldown(self):
        sources=self.data('/api/digests/sources')['items'];smm=next(s for s in sources if s['canonical_name']=='上海有色网');self.assertGreaterEqual(smm['ref_count'],3);self.assertGreaterEqual(smm['mention_count'],3);self.assertGreaterEqual(smm['claim_ref_count'],4);self.assertEqual(smm['source_citation_count'],smm['role_counts']['cited_source']['source_citation_count']);self.assertIsNone(smm['independent_source_count']);self.assertEqual(set(smm['role_counts']),{'cited_source'})
        baichuan=next(s for s in sources if s['canonical_name']=='百川盈孚');self.assertEqual((baichuan['ref_count'],baichuan['mention_count'],baichuan['source_citation_count'],baichuan['claim_ref_count']),(2,2,8,0));refs=self.data('/api/digests/source-refs?source='+baichuan['id']);self.assertEqual(refs['total'],8);self.assertTrue(all(v['dataset_label'] and v['evidence'] for v in refs['items']))
        department=next(s for s in sources if s['canonical_name']=='建信期货')
        self.assertEqual(set(department['roles']),{'report_publisher','cited_source'})
        self.assertEqual((department['ref_count'],department['source_citation_count']),(2,8))
        self.assertEqual(department['role_counts']['report_publisher']['source_citation_count'],0)
        credits=self.data('/api/digests/source-refs?source='+department['id'])
        self.assertEqual(credits['total'],8)
        self.assertTrue(all(not s['data_producers'] and not s['intermediaries'] and {m['canonical_name'] for m in s['cited_sources']}=={'百川盈孚','建信期货'} for s in credits['items']))
        result=self.data('/api/digests/claims?'+urlencode({'panel':'views','source':smm['id'],'metric_category':'production','period':'11月'}))
        self.assertEqual(result['total'],3)
        levels=[c for c in result['items'] if c['value']=='8.5' and c['unit']=='万吨']
        changes=[c for c in result['items'] if c['value']=='-11.25' and c['unit']=='%']
        self.assertEqual(len(levels),2);self.assertEqual(len(changes),1)
        self.assertEqual(len({c['report']['id'] for c in levels}),2)
        self.assertEqual({c['report']['title'] for c in levels},{'20261104_建信期货_多晶硅日报.pdf','20261104_建信期货_工业硅日报.pdf'})
        change=changes[0];self.assertEqual(change['measure_type'],'relative_change');self.assertEqual(change['direction'],'down');self.assertEqual(change['comparison_kind'],'unknown');self.assertEqual(change['comparison_basis_text'],'环比')
        self.assertEqual(change['report']['title'],'20261104_建信期货_多晶硅日报.pdf')
        for claim in levels+changes:
            self.assertEqual(claim['kind'],'forecast');self.assertEqual(claim['reference_group']['identified_cited_source_count'],1)
            self.assertIsNone(claim['reference_group']['independent_source_count']);self.assertFalse(claim['reference_group']['comparable'])
        self.assertNotIn(change['reference_group']['id'],{c['reference_group']['id'] for c in levels})
        # Partial measure migration does not authorize merging the two level records.
        self.assertEqual(sum(c.get('measure_type')=='level' for c in levels),1)
        self.assertEqual(sum('measure_type' not in c for c in levels),1)
    def test_semantic_review_projection_does_not_grant_truth_or_comparability(self):
        result=self.all_claims();checked=[c for c in result['items'] if c['semantic_review']['status']=='passed'];pending=[c for c in result['items'] if c['semantic_review']['status']!='passed']
        self.assertEqual(len(checked)+len(pending),result['total'])
        self.assertTrue(all(c['semantic_review']['label'] in {'原文提取已核对','原核对记录保留'} and not c['semantic_review_required'] for c in checked));self.assertTrue(all(c['semantic_review_required'] for c in pending));self.assertTrue(all(c['needs_review'] and c['comparability_status']=='not_promoted' for c in result['items']))
        self.assertTrue(all('identity' not in c['semantic_review'] and 'candidate_content_sha256' not in c['semantic_review'] for c in result['items']))
        for c in result['items']:
            if c['kind'] in {'observed','estimate'}:self.assertNotIn(c['price_direction_label'],{'看涨','看跌'})

    def test_followup_findings_lower_readiness_without_changing_published_facts(self):
        b=self.data('/api/digests/bootstrap');self.assertGreaterEqual(b['summary']['followup_changes_required'],0)
        records=self.all_claims()['items'];flagged=[r for r in records if r.get('followup_review')];self.assertEqual(len(flagged),b['summary']['followup_changes_required'])
        for r in flagged:
            self.assertEqual(r['semantic_review']['status'],'changes_required');self.assertEqual(r['initial_semantic_review']['status'],'passed');self.assertTrue(r['semantic_review_required']);self.assertEqual(r['report']['review_state']['status'],'changes_required');self.assertTrue(r['followup_review']['issues']);self.assertTrue(r['followup_review']['context_quotes'])
        exported=self.data('/api/digests/inputs')['claims'];self.assertEqual(sum(bool(r.get('followup_review')) for r in exported),len(flagged));self.assertEqual(len(exported),b['summary']['claims'])

    def test_actual_http_second_page_covers_184_records_without_duplicates_or_lost_followup(self):
        from copy import deepcopy
        from unittest.mock import patch
        from agent import report_digest_api as api
        from tests.test_report_digest_api import sample,Counts
        row=sample(1);template=row['payload']['claims'][0]
        row['payload']['claims']=[{**deepcopy(template),'id':f'c{i}'} for i in range(184)]
        with patch('agent.report_digest.DigestStore.list_digests',return_value=[row]):data=api.dataset(Counts(1))
        for claim in data['claims'][-6:]:claim['followup_review']={'status':'changes_required'}
        with patch.object(api,'dataset',return_value=data):
            first=self.data('/api/digests/claims?page_size=100&page=1')
            second=self.data('/api/digests/claims?page_size=100&page=2')
            complete=self.all_claims()
            exported=self.data('/api/digests/inputs')['claims']
        self.assertEqual([len(first['items']),len(second['items'])],[100,84])
        self.assertEqual(complete['total'],184);self.assertEqual(len(complete['items']),184)
        self.assertEqual(len({c['id'] for c in complete['items']}),184)
        self.assertEqual({c['id'] for c in complete['items']},{c['id'] for c in exported})
        self.assertEqual(sum(bool(c.get('followup_review')) for c in first['items']),0)
        self.assertEqual(sum(bool(c.get('followup_review')) for c in complete['items']),6)
        self.assertEqual(complete['readback_pages'],[{'page':1,'count':100},{'page':2,'count':84}])

    def test_full_page_and_controlled_pdf_remain_available(self):
        claim=self.data('/api/digests/claims?panel=views&page_size=1')['items'][0];e=claim['evidence'][0];status,headers,body=self.get(e['page_image_url']);self.assertEqual(status,200);image=Image.open(io.BytesIO(body));self.assertGreater(min(image.size),1000)
        status,headers,body=self.get(e['pdf_url'].split('#')[0],{'Range':'bytes=0-4'});self.assertEqual(status,206);self.assertEqual(body,b'%PDF-');self.assertIn('Content-Range',headers)
        self.assertEqual(self.get('/api/reports/'+'f'*64+'/pages/1/image')[0],404)
    def test_readonly_whitelist_and_no_private_storage_fields(self):
        for path in ('/api/digests/claims?path=/etc/passwd','/api/digests/bootstrap?q=x','/api/digests/claims?source=private','/api/digests/claims?page_size=101'):
            self.assertEqual(self.get(path)[0],400)
        self.assertEqual(self.get('/api/digests/claims',method='POST')[0],405);self.assertEqual(self.get('/api/digests/arbitrary')[0],404)
        body=json.dumps(self.data('/api/digests/inputs'),ensure_ascii=False)
        for token in ('pdf_path','media_id','/mnt/','signed_url','source_catalog_sha256','"run_id"','"digest_id"'):self.assertNotIn(token,body)

if __name__=='__main__':unittest.main()
