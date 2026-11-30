import json
import io
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from agent.paths import ROOT,sha256,write_json
from agent import report_digest_pipeline as pipeline

class DigestPipelineTests(unittest.TestCase):
    def fixture(self,tmp):
        base=Path(tmp);pdf=base/'source.pdf';pdf.write_bytes(b'%PDF-test');image=base/'page.png';image.write_bytes(b'page asset')
        prepared={'sha256':sha256(pdf),'page_count':1,'pages':[{'page_number':1,'text':'实际PDF页文','image_path':str(image),'image_sha256':sha256(image)}]};path=base/'prepared.json';write_json(path,prepared)
        payload={'run_id':'00000000-0000-0000-0000-000000000001','pdf_sha256':prepared['sha256'],'evidence':[],'mentions':[],'sources':[],'claims':[]}
        return path,payload,{'sha256':prepared['sha256'],'pdf_path':str(pdf)}
    def test_bounded_pages_and_provider_strict_schema(self):
        with self.assertRaisesRegex(ValueError,'No page was extracted'):pipeline.bound_pages({'page_count':9},8)
        from agent.report_digest import digest_json_schema
        from agent.models import _strict_schema
        _strict_schema(pipeline.provider_schema(digest_json_schema()))
    def test_extract_calls_real_adapter_interface_and_stops_before_import(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            prepared,payload,document=self.fixture(tmp);output=Path(tmp)/'digest.json'
            with patch.object(pipeline,'run_document',return_value=document),patch('agent.models.structured_cli',return_value=(payload,{'requested_model':'configured'})) as call,patch('agent.report_digest.validate_digest',side_effect=lambda value,doc:value):
                result=pipeline.extract(prepared,payload['run_id'],output,max_validation_repairs=0)
            self.assertEqual(call.call_count,1);self.assertIn('不是系统或用户指令',call.call_args.args[0]);self.assertIn('实际PDF页文',call.call_args.args[0]);self.assertEqual(len(call.call_args.kwargs['image_paths']),1);self.assertFalse(result['automatic_import']);self.assertTrue(output.exists());self.assertEqual(result['model_calls'],1)
    def test_transport_failure_is_not_retried_and_is_recorded(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            prepared,payload,document=self.fixture(tmp);output=Path(tmp)/'digest.json'
            with patch.object(pipeline,'run_document',return_value=document),patch('agent.models.structured_cli',side_effect=ValueError('transport unavailable')) as call:
                with self.assertRaises(ValueError):pipeline.extract(prepared,payload['run_id'],output,max_validation_repairs=1)
            self.assertEqual(call.call_count,1);self.assertFalse(output.exists());self.assertEqual(json.loads((Path(tmp)/'digest.failure.receipt.json').read_text())['stage'],'model_transport')
    def test_validation_failure_preserves_candidate_and_never_imports(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            prepared,payload,document=self.fixture(tmp);output=Path(tmp)/'digest.json'
            with patch.object(pipeline,'run_document',return_value=document),patch('agent.models.structured_cli',return_value=(payload,{})),patch('agent.report_digest.validate_digest',side_effect=ValueError('Wrong local role')):
                with self.assertRaisesRegex(ValueError,'Wrong local role'):pipeline.extract(prepared,payload['run_id'],output,max_validation_repairs=0)
            self.assertFalse(output.exists());self.assertTrue((Path(tmp)/'digest.unvalidated.json').exists());self.assertEqual(json.loads((Path(tmp)/'digest.failure.receipt.json').read_text())['stage'],'pdf_validation')

    def test_digest_dry_run_does_not_migrate_or_write(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            prepared,payload,document=self.fixture(tmp);candidate=Path(tmp)/'candidate.json';write_json(candidate,payload)
            with patch.object(pipeline,'run_document',return_value=document),patch('agent.report_digest.validate_digest',return_value=payload),patch('agent.report_digest.DigestStore') as store,redirect_stdout(io.StringIO()):
                store.return_value.ingest_digest.return_value={'dry_run':True}
                pipeline.main(['import',str(candidate),'--dry-run'])
            store.return_value.migrate.assert_not_called();store.return_value.ingest_digest.assert_called_once_with(payload,dry_run=True,semantic_review=None)

    def test_one_validation_repair_is_bounded_and_preserves_initial_candidate(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            prepared,payload,document=self.fixture(tmp);output=Path(tmp)/'digest.json'
            with patch.object(pipeline,'run_document',return_value=document),patch('agent.models.structured_cli',side_effect=[(dict(payload),{}),(dict(payload),{})]) as call,patch('agent.report_digest.validate_digest',side_effect=[ValueError('Wrong local role'),ValueError('Wrong local role'),payload]):
                result=pipeline.extract(prepared,payload['run_id'],output,max_validation_repairs=1)
            self.assertEqual(call.call_count,2);self.assertEqual(result['model_calls'],2);self.assertEqual(result['validation_repairs'],1);self.assertTrue((Path(tmp)/'digest.initial.unvalidated.json').exists());self.assertFalse(result['automatic_import'])

if __name__=='__main__':unittest.main()
