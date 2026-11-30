import unittest
from agent.models import ModelOutputError, validate_analysis, responses_json

class ModelBoundaryTest(unittest.TestCase):
    def setUp(self):
        self.prepared = {'sha256':'abc', 'page_count':1,'pages':[{'page_number':1,'text':'原始证据'}]}
        self.analysis = {'schema_version':'1.0','sha256':'abc','provenance':{'mode':'agent_assisted','extractor_model':'terra','reviewer_model':'sol','prompt_version':'1','reviewer_record':{'status':'pending','reviewed_claim_ids':[]}},
            'status':'partial','page_coverage':[{'page_number':1,'status':'partial'}], 'evidence':[{'id':'e1','page_number':1,'bbox':[0,0,1,1],'quote':'原始证据','method':'native_text'}],
            'claims':[{'id':'c1','kind':'viewpoint','text':'观点','status':'candidate','evidence_ids':['e1']}], 'charts':[], 'summary':{'points':[],'risks':[]}}
    def test_accepts_linked_result(self):
        self.assertTrue(validate_analysis(self.prepared,self.analysis)['valid'])
    def test_rejects_duplicate_coverage(self):
        self.analysis['page_coverage'].append({'page_number':1})
        with self.assertRaises(ModelOutputError): validate_analysis(self.prepared,self.analysis)
    def test_rejects_missing_evidence(self):
        self.analysis['claims'][0]['evidence_ids']=['absent']
        with self.assertRaises(ModelOutputError): validate_analysis(self.prepared,self.analysis)
    def test_rejects_invalid_bbox(self):
        self.analysis['evidence'][0]['bbox']=[0,0,1.1,1]
        with self.assertRaises(ModelOutputError): validate_analysis(self.prepared,self.analysis)
    def test_rejects_non_strict_schema_before_network(self):
        with self.assertRaises(ValueError): responses_json(text='',image_paths=[],schema={'type':'object','properties':{}})
    def test_refusal_incomplete_json_and_sensitive_transport_error(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from types import SimpleNamespace
        from PIL import Image
        from agent.paths import ROOT
        schema={'type':'object','properties':{},'required':[],'additionalProperties':False}
        with TemporaryDirectory(dir=ROOT/'tmp') as directory:
            image=Path(directory)/'page.png';Image.new('RGB',(8,8),'white').save(image)
            def client(response=None,error=None):
                def create(**kwargs):
                    if error:raise error
                    return response
                return SimpleNamespace(responses=SimpleNamespace(create=create))
            responses=[SimpleNamespace(status='incomplete'),
                SimpleNamespace(status='completed',output=[SimpleNamespace(content=[SimpleNamespace(type='refusal')])]),
                SimpleNamespace(status='completed',output=[],output_text='{bad-json')]
            for response in responses:
                with self.subTest(response=response),self.assertRaises(ModelOutputError):
                    responses_json(text='test',image_paths=[image],schema=schema,client=client(response))
            with self.assertRaises(ModelOutputError) as caught:
                responses_json(text='test',image_paths=[image],schema=schema,
                    client=client(error=RuntimeError('TEST_ONLY_SENSITIVE_SENTINEL')))
            self.assertNotIn('TEST_ONLY_SENSITIVE_SENTINEL',str(caught.exception))
if __name__ == '__main__': unittest.main()
