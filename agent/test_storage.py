import copy
import hashlib
import tempfile
import unittest
from pathlib import Path

from agent.storage import ROOT, document_fingerprint, project_path, validate_document


class EvidenceValidationTests(unittest.TestCase):
    def setUp(self):
        import pymupdf
        (ROOT / 'tmp').mkdir(exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / 'tmp')
        self.directory = Path(self.temp.name)
        path = self.directory / 'source.pdf'
        with pymupdf.open() as pdf:
            page = pdf.new_page(width=400, height=300)
            page.insert_text((30, 40), 'TEST ONLY: inventory 12.5 tonnes on 2026-10-29.')
            pdf.save(path)
        with pymupdf.open(path) as pdf:
            text = pdf[0].get_text('text', sort=True)
        self.document = {
            'schema_version': '1.0', 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'pdf_path': str(path.relative_to(ROOT)), 'parser_version': 'test-only',
            'page_count': 1, 'status': 'partial',
            'provenance': {'mode': 'agent_assisted', 'extractor_model': 'test',
                           'reviewer_model': 'test', 'prompt_version': 'test',
                           'reviewer_record': {'status': 'reviewed', 'reviewed_claim_ids': ['c']}},
            'page_coverage': [{'page_number': 1, 'status': 'partial', 'open_items': ['Test fixture']}],
            'pages': [{'page_number': 1, 'width': 400, 'height': 300, 'text': text}],
            'evidence': [{'id': 'e', 'page_number': 1, 'quote': 'inventory 12.5 tonnes',
                          'method': 'native_text', 'bbox': [0, 0, 1, 1]}],
            'claims': [{'id': 'c', 'kind': 'observation', 'status': 'verified',
                        'text': 'Test inventory is 12.5 tonnes.', 'evidence_ids': ['e'],
                        'value': '12.5', 'unit': 'tonnes'}],
            'summary': {'points': [{'text': 'Test-only statement.', 'claim_ids': ['c']}]},
            'charts': []}

    def tearDown(self):
        self.temp.cleanup()

    def test_native_evidence_is_checked_against_original_pdf(self):
        validate_document(self.document)
        forged = copy.deepcopy(self.document)
        forged['pages'][0]['text'] = 'Invented inventory 999 tonnes'
        forged['evidence'][0]['quote'] = 'inventory 999 tonnes'
        with self.assertRaisesRegex(ValueError, 'not present'):
            validate_document(forged)

    def test_missing_page_reference_and_unreviewed_claim_rejected(self):
        bad = copy.deepcopy(self.document)
        bad['evidence'][0]['page_number'] = 2
        with self.assertRaises(ValueError):
            validate_document(bad)
        bad = copy.deepcopy(self.document)
        bad['provenance']['reviewer_record']['status'] = 'pending'
        with self.assertRaisesRegex(ValueError, 'review'):
            validate_document(bad)

    def test_original_hash_and_page_count_cannot_be_forged(self):
        bad = copy.deepcopy(self.document)
        bad['sha256'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'SHA-256'):
            validate_document(bad)
        bad = copy.deepcopy(self.document)
        bad['page_count'] = 2
        bad['pages'].append({**bad['pages'][0], 'page_number': 2})
        with self.assertRaisesRegex(ValueError, 'page count'):
            validate_document(bad)

    def test_visual_region_needs_verified_asset(self):
        bad = copy.deepcopy(self.document)
        bad['evidence'][0]['method'] = 'visual'
        with self.assertRaisesRegex(ValueError, 'image'):
            validate_document(bad)

    def test_nested_date_resolution_cannot_cite_missing_evidence(self):
        bad = copy.deepcopy(self.document)
        bad['claims'][0]['date_resolution'] = {'basis_evidence_ids': ['invented']}
        with self.assertRaisesRegex(ValueError, 'Nested evidence'):
            validate_document(bad)

    def test_exact_block_supports_columns_and_rejects_source_forgery(self):
        import pymupdf
        from agent.prepare import _bbox
        path=self.directory/'columns.pdf'
        with pymupdf.open() as pdf:
            page=pdf.new_page(width=400,height=300)
            page.insert_textbox((20,20,170,100),'LEFT one\nLEFT two',fontsize=12)
            page.insert_textbox((220,20,380,100),'RIGHT one\nRIGHT two',fontsize=12)
            pdf.save(path)
        with pymupdf.open(path) as pdf:
            page=pdf[0];text=page.get_text('text',sort=True)
            blocks=[{'id':f'p1-b{i}','text':b[4],'bbox':_bbox(b[:4],page)}
                    for i,b in enumerate(page.get_text('blocks',sort=True)) if b[6]==0]
        self.assertNotIn(''.join(blocks[0]['text'].split()),''.join(text.split()))
        doc=copy.deepcopy(self.document)
        doc.update(pdf_path=str(path.relative_to(ROOT)),sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        doc['pages'][0].update(text=text,blocks=blocks)
        doc['evidence'][0].update(block_id=blocks[0]['id'],quote=blocks[0]['text'],bbox=blocks[0]['bbox'],quote_resolution='exact_native_block_v1')
        doc['claims'][0].update(text='Test-only left column.',value=None,unit=None)
        validate_document(doc)
        for tamper in ('text','bbox','block_id'):
            bad=copy.deepcopy(doc)
            if tamper=='text':
                bad['pages'][0]['blocks'][0]['text']='forged source'
                bad['evidence'][0]['quote']='forged source'
            elif tamper=='bbox':
                bad['pages'][0]['blocks'][0]['bbox']=[0,0,1,1]
                bad['evidence'][0]['bbox']=[0,0,1,1]
            else:bad['evidence'][0]['block_id']='p1-b999'
            with self.subTest(tamper=tamper),self.assertRaisesRegex(ValueError,'original PDF block'):
                validate_document(bad)

    def test_source_aliases_do_not_change_processing_identity(self):
        alias = copy.deepcopy(self.document)
        alias.update(reports=[{'source_media_id': 'alias'}], pdf_path='another.pdf', created_at='later')
        self.assertEqual(document_fingerprint(self.document), document_fingerprint(alias))
        alias['claims'][0]['text'] = 'A changed semantic result'
        self.assertNotEqual(document_fingerprint(self.document), document_fingerprint(alias))

    def test_system_partition_path_rejected(self):
        with self.assertRaisesRegex(ValueError, 'NVMe'):
            project_path('/tmp/untrusted.pdf', must_exist=False)


if __name__ == '__main__':
    unittest.main()

class MergedHistoricalNamespaceTests(unittest.TestCase):
    setUp=EvidenceValidationTests.setUp
    tearDown=EvidenceValidationTests.tearDown
    def merged_fixture(self):
        import pymupdf
        from agent.chunks import merge_chunks
        path=self.directory/'two-pages.pdf'
        with pymupdf.open() as pdf:
            for value in ('12.5','13.5'):
                page=pdf.new_page(width=400,height=300);page.insert_text((30,40),'TEST ONLY: inventory '+value+' tonnes on 2026-10-29.')
            pdf.save(path)
        base=copy.deepcopy(self.document);base.update(pdf_path=str(path.relative_to(ROOT)),sha256=hashlib.sha256(path.read_bytes()).hexdigest(),page_count=2)
        analyses=[];pages=[]
        with pymupdf.open(path) as pdf:
            for i,page in enumerate(pdf,1):
                row={'page_number':i,'width':400,'height':300,'text':page.get_text('text',sort=True)};pages.append(row)
                a=copy.deepcopy(base);a['pages']=[row];a['page_coverage'][0]['page_number']=i;a['evidence'][0]['page_number']=i
                value='12.5' if i==1 else '13.5';a['evidence'][0]['quote']='inventory '+value+' tonnes';a['claims'][0]['value']=value;a['claims'][0]['text']='Test inventory is '+value+' tonnes.'
                a['provenance']['input_assets']=[{'page_number':i}]
                a['provenance']['historical_summary']={'points':[{'text':'Original record','evidence_ids':['e'],'claim_ids':['c']}]}
                analyses.append(a)
        base['pages']=pages
        return {**base,**merge_chunks(base,analyses),'pages':pages}
    def test_two_chunks_reuse_local_ids_but_validate_historical_ownership(self):
        merged=self.merged_fixture();validate_document(merged)
        self.assertEqual({e['id'] for e in merged['evidence']},{'b0001_e','b0002_e'})
        for invalid in ('unknown','b0002_e'):
            bad=copy.deepcopy(merged);bad['provenance']['chunk_records'][0]['historical_summary']['points'][0]['evidence_ids']=[invalid]
            with self.assertRaisesRegex(ValueError,'Nested evidence'):validate_document(bad)
        bad=copy.deepcopy(merged);records=bad['provenance']['chunk_records'];records[0],records[1]=records[1],records[0]
        with self.assertRaisesRegex(ValueError,'Nested'):validate_document(bad)
