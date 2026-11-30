import unittest
from copy import deepcopy
from agent.report_digest_bootstrap import registration_document

class DeterministicRegistration(unittest.TestCase):
    def test_no_semantic_analysis_or_model_results_fabricated(self):
        prepared={'schema_version':'1.0','sha256':'a'*64,'pdf_path':'source.pdf','parser_version':'parser','page_count':2,'pages':[{'page_number':1,'text':'actual native'},{'page_number':2,'text':''}]}
        original=deepcopy(prepared);document=registration_document(prepared)
        self.assertEqual(prepared,original);self.assertEqual(document['pages'],prepared['pages']);self.assertEqual(document['status'],'partial')
        self.assertEqual(document['provenance']['mode'],'source_registration');self.assertEqual(document['provenance']['model_calls'],0)
        self.assertIsNone(document['provenance']['extractor_model']);self.assertIsNone(document['provenance']['reviewer_model'])
        for field in ['claims','evidence','charts']:self.assertEqual(document[field],[])
        self.assertTrue(all(page['status']=='not_reviewed' for page in document['page_coverage']))

    def test_storage_boundary_accepts_only_nonsemantic_registration(self):
        import tempfile
        from pathlib import Path
        import pymupdf
        from agent.paths import ROOT,relative,sha256
        from agent.storage import validate_document
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            path=Path(temporary)/'source.pdf'
            with pymupdf.open() as pdf:
                page=pdf.new_page();page.insert_text((30,40),'Original native source');pdf.save(path)
            with pymupdf.open(path) as pdf:
                page=pdf[0];prepared={'schema_version':'1.0','sha256':sha256(path),'pdf_path':relative(path),'parser_version':'deterministic-test','page_count':1,'pages':[{'page_number':1,'width':page.rect.width,'height':page.rect.height,'text':page.get_text('text',sort=True)}]}
            document=registration_document(prepared);validate_document(document)
            for mutate in [lambda d:d['provenance'].update(model_calls=1),lambda d:d['provenance'].update(extractor_model='invented model'),lambda d:d.update(summary={'text':'Invented interpretation'}),lambda d:d['page_coverage'][0].update(status='reviewed')]:
                changed=deepcopy(document);mutate(changed)
                with self.assertRaises(ValueError):validate_document(changed)
