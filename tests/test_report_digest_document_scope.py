import copy
import csv
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch
from agent import report_digest_api as api
from tests.test_report_digest_api import Counts,sample

class DocumentScopeTests(unittest.TestCase):
    def dataset(self,docs):
        with patch('agent.report_digest.DigestStore.list_digests',return_value=docs):return api.dataset(Counts(len(docs)))
    def lithium(self):
        fixture=json.loads((Path(__file__).parent/'fixtures/digest_lithium_document_scope.json').read_text())
        row=sample(1);row.update(digest_id='lithium-draft',pdf_sha256=fixture.pop('pdf_sha256'));fixture.pop('origin');row['payload']=fixture;row['report']['page_count']=1;row['report']['title']='碳酸锂草稿'
        return row
    def test_lithium_first_five_document_match_does_not_fabricate_subject_links(self):
        row=self.lithium();before=copy.deepcopy(row);data=self.dataset([row]);ident=next(x['id'] for x in data['facets']['report_commodities'] if x['label']=='碳酸锂')
        self.assertEqual(api.filtered(data,{'commodity':ident}),[])
        self.assertEqual(api.filtered(data,{'entity':ident}),[])
        chosen=api.filtered(data,{'commodity_document_scope':ident});self.assertEqual(len(chosen),5)
        for claim in chosen:
            basis=claim['match_basis'];self.assertEqual(basis['type'],'document_commodity_mention');self.assertFalse(basis['direct_subject_match']);self.assertEqual(basis['report_id'],claim['report']['id']);self.assertTrue(basis['supporting_mentions'])
            self.assertNotIn(ident,claim['entity_ids']);self.assertNotIn(ident,claim['commodity_ids'])
            self.assertTrue(all(row['pdf_sha256'] in e['pdf_url'] for m in basis['supporting_mentions'] for e in m['evidence']))
        self.assertEqual(row,before)
        entity=data['entities'][ident];self.assertEqual(entity['claim_ref_count'],0);self.assertEqual(entity['ref_count'],1)
    def test_scope_never_borrows_missing_cross_pdf_or_unmatched_literal_evidence(self):
        for mode in ['foreign','missing','wrong_literal']:
            row=self.lithium();m=next(m for m in row['payload']['mentions'] if m['id']=='m1')
            if mode=='missing':m['evidence_ids']=['absent']
            else:
                e=next(e for e in row['payload']['evidence'] if e['id'] in m['evidence_ids'])
                if mode=='foreign':e['pdf_sha256']='a'*64
                else:m['literal']='无原页支持品种'
            data=self.dataset([row]);self.assertNotIn('碳酸锂',[x['label'] for x in data['facets']['report_commodities']]);self.assertNotIn('无原页支持品种',[x['label'] for x in data['facets']['report_commodities']])
    def test_unknown_aliases_separate_and_counts_groups_unchanged_by_filter(self):
        first=sample(1);second=sample(2)
        for row in [first,second]:
            m=row['payload']['mentions'][0];m['literal']='未归一品种';m['normalization'].update(status='unresolved',entity_id=None,canonical_name=None)
            row['payload']['evidence'][0]['quote']='未归一品种原页明确提及'
        data=self.dataset([first,second]);facets=data['facets']['report_commodities'];self.assertEqual(len(facets),2);self.assertNotEqual(facets[0]['id'],facets[1]['id'])
        before=copy.deepcopy(data);chosen=api.filtered(data,{'commodity_document_scope':facets[0]['id']});self.assertEqual(len(chosen),1);self.assertEqual(data,before)
        self.assertEqual(len(data['groups']),len(before['groups']));self.assertEqual(data['source_entities'],before['source_entities'])
    def test_json_csv_exports_preserve_match_basis_and_query_scope(self):
        data=self.dataset([self.lithium()]);ident=next(x['id'] for x in data['facets']['report_commodities'] if x['label']=='碳酸锂')
        with patch.object(api,'dataset',return_value=data):
            exported=api.response('/api/digests/inputs','commodity_document_scope='+ident,Counts(1))
            listed=api.response('/api/digests/claims','commodity_document_scope='+ident,Counts(1))
        self.assertEqual(len(exported['claims']),5);self.assertEqual(listed['total'],5);self.assertTrue(exported['query_scope']['notice'])
        rows=list(csv.DictReader(io.StringIO(api.factor_csv(exported).decode('utf-8-sig'))));self.assertEqual(len(rows),5)
        self.assertEqual(json.loads(rows[0]['match_basis'])['commodity_id'],ident);self.assertEqual(json.loads(rows[0]['query_scope'])['type'],'document_commodity_mention')
    def test_new_parameter_validated_independently(self):
        self.assertEqual(api.parameters('commodity_document_scope='+'a'*32)['commodity_document_scope'],'a'*32)
        with self.assertRaises(ValueError):api.parameters('commodity_document_scope=not-an-id')

if __name__=='__main__':unittest.main()
