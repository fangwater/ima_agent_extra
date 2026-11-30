import copy,json,tempfile,unittest
from pathlib import Path
from agent.ima_catalog_index import ROOT,build_index,load_latest,index_job
class CatalogIndexTests(unittest.TestCase):
 def setUp(self):self.tmp=tempfile.TemporaryDirectory(dir=ROOT/'tmp');self.root=Path(self.tmp.name);self.catalog={'complete':True,'recursive':True,'collected_at':'2026-11-10T00:00:00Z','knowledge_base_id':'root','knowledge_list':[{'media_id':'a','title':'报告.pdf','media_type':1,'parent_folder_id':'root','file_size':20,'md5_sum':'a'}]}
 def tearDown(self):self.tmp.cleanup()
 def test_version_repeat_and_retained_missing_records(self):
  first=build_index(self.catalog,root=self.root);self.assertTrue(first['created']);self.assertFalse(build_index(self.catalog,root=self.root)['created']);new=copy.deepcopy(self.catalog);new['collected_at']='2026-11-12T00:00:00Z';new['knowledge_list']=[];second=build_index(new,root=self.root);self.assertNotEqual(first['snapshot_sha256'],second['snapshot_sha256']);latest=load_latest(self.root);self.assertEqual(latest['records']['a']['visibility'],'not_visible');self.assertEqual(latest['records']['a']['last_seen_at'],'2026-11-10T00:00:00Z');self.assertEqual(second['events']['not_visible'],1);self.assertEqual(len(list((self.root/'data/ima_catalog_index/versions').glob('*.json'))),2)
 def test_metadata_change_and_move_separate_from_new(self):
  build_index(self.catalog,root=self.root);new=copy.deepcopy(self.catalog);new['collected_at']='2026-11-12T00:00:00Z';new['knowledge_list'][0].update(parent_folder_id='folder',md5_sum='b',file_size=30);r=build_index(new,root=self.root);self.assertEqual(r['events']['changed'],1);self.assertEqual(r['events']['moved'],1);self.assertEqual(r['events']['added'],0)
 def test_safe_metadata_whitelist_and_no_timestamp_invention(self):
  self.catalog['knowledge_list'][0].update(cookie='never-index-this',url='https://signed.example/?secret=key');build_index(self.catalog,root=self.root);latest=load_latest(self.root);self.assertEqual(latest['summary']['metadata_time_fields_observed'],[]);self.assertNotIn('never-index',json.dumps(latest));self.assertNotIn('signed.example',json.dumps(latest));self.assertEqual(latest['summary']['source_requests_saved'],0)
 def test_incomplete_source_and_job_paths_rejected(self):
  self.catalog['complete']=False
  with self.assertRaises(ValueError):build_index(self.catalog,root=self.root)
  for job in ['../x','/tmp/x','invalid']:
   with self.assertRaises(ValueError):index_job(job,root=self.root)

 def test_watermark_requires_ninety_nine_percent_and_ignores_inactive_pinned_and_folders(self):
  stamp=1795500000000
  old=copy.deepcopy(self.catalog)
  old['knowledge_list'][0]['update_time']=stamp+1000
  build_index(old,root=self.root)
  self.catalog['knowledge_list']=[
   {'media_id':f'pdf-{i}','media_type':1,'updateTime':str(stamp//1000)}
   for i in range(99)
  ]+[
   {'media_id':'untimed','media_type':1,'update_time':True},
   {'media_id':'pin','media_type':3,'update_time':stamp+500,'is_top':True},
   {'media_id':'camel-pin','media_type':3,'updateTime':stamp+600,'isTop':True},
   {'media_id':'folder','media_type':99,'update_time':stamp+700},
   {'media_id':'other','media_type':3,'update_time':stamp+100}
  ]
  result=build_index(self.catalog,root=self.root)
  self.assertTrue(result['early_stop_ready'])
  self.assertEqual(result['watermark_max_update_time_ms'],stamp+100)
  self.catalog['knowledge_list'][0].update(updateTime='1795500000.5')
  result=build_index(self.catalog,root=self.root)
  self.assertFalse(result['early_stop_ready'])
  self.assertNotIn('watermark_max_update_time_ms',result)

 def test_folder_metadata_is_scalar_whitelisted_and_empty_child_retained(self):
  self.catalog['knowledge_list'].append({'media_id':'child','title':'child','media_type':99})
  self.catalog['folder_metadata']={
   'root':{'version':'v'*256,'is_update':False,'total_size':10,'unknown':'not saved'},
   'child':{'version':'hTtPs://example.invalid','is_update':1.5,'total_size':'x'*257},
  }
  build_index(self.catalog,root=self.root)
  folders=load_latest(self.root)['folders']
  self.assertEqual(folders['root']['folder_metadata'],{'version':'v'*256,'is_update':False,'total_size':10})
  self.assertEqual(folders['child']['folder_metadata'],{})
  self.assertEqual(folders['child']['member_count'],0)

 def test_incremental_snapshot_retains_full_reconciliation_date(self):
  full=build_index(self.catalog,root=self.root)
  self.catalog.update(collection_mode='incremental_merged',pages_saved_estimate='9',collected_at='2026-11-16T00:00:00Z')
  merged=build_index(self.catalog,root=self.root)
  self.assertEqual(merged['source_requests_saved'],9)
  self.assertEqual(merged['baseline_at'],full['baseline_at'])
  self.assertEqual(load_latest(self.root)['source_collected_at'],'2026-11-16T00:00:00Z')
  self.catalog.update(collection_mode='full_scan',collected_at='2026-11-17T00:00:00Z')
  full2=build_index(self.catalog,root=self.root)
  self.assertEqual(full2['baseline_at'],'2026-11-17T00:00:00Z')
  self.assertEqual(full2['source_requests_saved'],0)
