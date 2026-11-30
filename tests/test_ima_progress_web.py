"""Read-only progress projection boundaries; no real session actions or job writes."""
import unittest
from unittest.mock import patch
from agent.ima_web_bridge import progress_response,public_response

class ProgressProjectionTests(unittest.TestCase):
    def test_unknown_totals_stay_unknown_and_internal_fields_are_dropped(self):
        raw={'phase':'catalog','last_activity_at':'2026-11-12T06:10:00Z','elapsed_seconds':90,'inactivity_seconds':7,'catalog':{'pages':8,'entries':400,'total_pages':None,'total_entries':None,'folder_id':'hidden','current_folder':'商品期货研报','complete':False},'download':{'total':None,'completed':0,'bytes':0,'current_title':'https://private.invalid/signed','media_id':'hidden'},'receipt_path':'hidden'}
        value=progress_response(raw)
        self.assertNotIn('total_pages',value['catalog']);self.assertNotIn('total',value['download']);self.assertNotIn('folder_id',value['catalog']);self.assertNotIn('current_title',value['download']);self.assertEqual(value['download']['completed'],0);self.assertEqual(value['last_activity_at'],raw['last_activity_at'])
        self.assertNotIn('hidden',str(value))
    def test_bridge_enriches_only_controller_owned_job_and_whitelists_result(self):
        enriched={'id':'safe-job','progress':{'phase':'download','download':{'total':5,'completed':3,'succeeded':2,'failed':1,'bytes':4096,'current_title':'报告甲'},'error':{'code':'NETWORK_ERROR','message':'一份PDF暂未成功，原文件保留','recoverable':True},'headers':{'Authorization':'hidden'}}}
        with patch('agent.ima_job_progress.enrich_job',return_value=enriched) as project:
            result=public_response({'ok':True,'status':{'auth_state':'authenticated','job':{'id':'safe-job','stage':'download','state':'running','receipt_path':'hidden'}}})
        self.assertEqual(project.call_args.args[0]['id'],'safe-job');self.assertNotIn('receipt_path',project.call_args.args[0]);p=result['status']['job']['progress'];self.assertEqual(p['download']['succeeded'],2);self.assertEqual(p['download']['failed'],1);self.assertNotIn('headers',p);self.assertTrue(p['error']['recoverable'])
    def test_projection_failure_preserves_original_safe_status(self):
        with patch('agent.ima_job_progress.enrich_job',side_effect=OSError('private internal path')):
            value=public_response({'ok':True,'status':{'auth_state':'authenticated','job':{'id':'safe-job','stage':'catalog','state':'running'}}})
        self.assertEqual(value['status']['job']['state'],'running');self.assertNotIn('private',str(value));self.assertNotIn('progress',value['status']['job'])
