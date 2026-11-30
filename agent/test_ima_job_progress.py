import json,tempfile,unittest
from pathlib import Path
from agent import ima_job_progress as progress

JOB='2026-11-12T06-05-29-649Z_46039b8f'
class JobProgressTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory(dir=progress.ROOT/'tmp');self.root=Path(self.tmp.name);self.directory=self.root/'data/ima_sync/jobs'/JOB;self.directory.mkdir(parents=True)
  (self.root/'商品期货研报').mkdir();(self.root/'商品期货研报/manifest.json').write_text(json.dumps({'reports':[{'title':'20261111_测试期货_工业硅日报.pdf'}]}));progress._CACHE.clear();self.job={'id':JOB,'state':'running','stage':'catalog','started_at':'2026-11-12T06:05:29+00:00','updated_at':'2026-11-12T06:05:30+00:00','counts':{}}
 def tearDown(self):self.tmp.cleanup()
 def write(self,name,value):
  (self.directory/name).write_text(json.dumps(value,ensure_ascii=False))
 def append(self,name,rows):
  with (self.directory/name).open('a') as stream:
   for row in rows:stream.write(json.dumps(row,ensure_ascii=False)+'\n')
 def project(self,now=1794465000):return progress.enrich_job(self.job,_root=self.root,_now=now)['progress']
 def test_multifolder_pagination_and_unknown_total(self):
  self.append('catalog.json.pages.jsonl',[{'folder':'ROOT_PRIVATE','items':[{'media_id':'FOLDER_PRIVATE','title':'业务资料','media_type':99},{'media_id':'one','title':'20261111_测试期货_工业硅日报.pdf','media_type':1}]}]);self.write('catalog.json.state.json',{'pages':1,'entries':2,'queue':[{'id':'ROOT_PRIVATE'},{'id':'FOLDER_PRIVATE'}],'visited':[],'complete':False});p=self.project();self.assertEqual(p['catalog']['pages'],1);self.assertIsNone(p['catalog']['total_pages']);self.assertIsNone(p['download']['total']);self.assertEqual(p['catalog']['new_unique_reports_seen'],0)
  self.append('catalog.json.pages.jsonl',[{'folder':'FOLDER_PRIVATE','items':[{'media_id':'two','title':'20261112_测试期货_铝库存日报.pdf','media_type':1}]}]);self.write('catalog.json.state.json',{'pages':2,'entries':3,'queue':[{'id':'FOLDER_PRIVATE'}],'visited':['ROOT_PRIVATE'],'complete':False});p=self.project(1794465002);self.assertEqual(p['catalog']['current_folder'],'业务资料');self.assertEqual(p['catalog']['folders_completed'],1);self.assertEqual(p['catalog']['commodity_unique_reports_seen'],2);self.assertEqual(p['catalog']['new_unique_reports_seen'],1);self.assertNotIn('PRIVATE',json.dumps(p))
 def test_download_success_failure_bytes_and_safe_titles(self):
  self.job['stage']='download';self.write('download_jobs.json',{'jobs':[{},{}]});self.write('receipt.json',{'new_reports':2,'baseline_reports':3,'pending_selected_reports':2});self.append('download_ledger.jsonl',[{'media_id':'a','title':'报告.pdf','success':True,'bytes':123},{'media_id':'b','title':'失败 https://secret.example/?signed=hidden','success':False}]);p=self.project();self.assertEqual(p['download']['completed'],2);self.assertEqual(p['download']['total'],2);self.assertEqual(p['download']['succeeded'],1);self.assertEqual(p['download']['failed'],1);self.assertEqual(p['download']['bytes'],123);self.assertIsNone(p['download']['current_title']);self.assertNotIn('secret.example',json.dumps(p));self.assertIsNone(p['error'])
 def test_partial_is_never_success(self):
  self.job.update(state='partial',stage='pg_apply',error_code='FAILED',message='PDF已保留');p=self.project();self.assertEqual(p['error']['code'],'FAILED');self.assertTrue(p['error']['recoverable']);self.assertEqual(p['phase'],'pg_apply')
 def test_fixed_job_path_and_symlink_guards(self):
  for value in ['../escape','/etc/passwd','2026-11-12T06-05-29-649Z_46039b8f/../../x','wrong']:
   job={**self.job,'id':value};self.assertNotIn('progress',progress.enrich_job(job,_root=self.root))
  outside=self.root/'outside';outside.mkdir();(self.directory/'catalog.json.state.json').symlink_to(outside/'state.json');(outside/'state.json').write_text('{"pages":999}');self.assertEqual(self.project()['catalog']['pages'],0)
 def test_incomplete_journal_append_is_not_lost(self):
  p=self.directory/'catalog.json.pages.jsonl';row=json.dumps({'folder':'root','items':[{'media_id':'a','title':'20261112_测试期货_碳酸锂日报.pdf','media_type':1}]});p.write_text(row[:15]);self.assertEqual(self.project()['catalog']['commodity_reports_seen'],0)
  with p.open('a') as stream:stream.write(row[15:]+'\n')
  self.assertEqual(self.project(1794465002)['catalog']['commodity_reports_seen'],1)
 def test_native_current_title_and_phase_time(self):
  self.job['stage']='download';self.write('progress.json',{'phase':'download','phase_started_at':'2026-11-12T06:10:00+00:00','current_title':'当前报告.pdf'});p=self.project();self.assertEqual(p['download']['current_title'],'当前报告.pdf');self.assertEqual(p['phase_started_at'],'2026-11-12T06:10:00+00:00')
 def test_local_reuse_does_not_count_as_network_download(self):
  self.job['stage']='download';self.write('download_jobs.json',{'jobs':[{}]})
  self.append('download_ledger.jsonl',[{'media_id':'local','title':'复用.pdf','success':True,'bytes':300,'reused_local_md5':True},
                                     {'media_id':'remote','title':'下载.pdf','success':True,'bytes':100}])
  index=self.root/'data/ima_catalog_index';index.mkdir()
  (index/'latest.json').write_text(json.dumps({'summary':{'source_requests_saved':12}}))
  p=self.project()
  self.assertEqual((p['download']['total'],p['download']['completed'],p['download']['bytes']),(1,1,100))
  self.assertEqual(p['index']['source_requests_saved'],12)
