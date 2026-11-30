"""Exact-title semantic overrides, persistence, and protected source classifications."""
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.classify_report_catalog import ROOT, apply_title_semantic_review
from scripts.assemble_title_semantic_review import assemble


def sha(text):return hashlib.sha256(text.encode()).hexdigest()


def semantic_entry(identifier,title,category='equity_research'):
    return {'public_id':identifier,'title_sha256':sha(title),'main_category':category,'secondary_categories':[],
            'basis':'title_semantic_review','confidence':'medium','needs_review':True,
            'title_semantic_evidence':{'literal_span':title,'reason':'企业经营','reviewed':True,'reviewer':'Sol','review_id':'group'}}


class ApplySemantics(unittest.TestCase):
    def test_resolved_unresolved_and_original_page_classification_are_separate(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            root=Path(temporary);folder=root/'data/report_categories';folder.mkdir(parents=True)
            base={'title':'企业业务扩张','main_category':'unclassified','basis':'title_keywords','confidence':'low','rule_ids':['UNKNOWN'],'secondary_categories':[]}
            resolved={**copy.deepcopy(base),'public_id':'a'};unknown={**copy.deepcopy(base),'public_id':'b','title':'春华秋实'}
            protected={**copy.deepcopy(base),'public_id':'c','main_category':'commodity_futures','basis':'cover_or_abstract_evidence','content_evidence':[{'physical_page':1,'quote':'original page'}]}
            before=copy.deepcopy(protected)
            entries=[semantic_entry('a',resolved['title']),semantic_entry('b',unknown['title'],'unclassified'),semantic_entry('c',protected['title'])]
            (folder/'title_semantic.current.json').write_text(json.dumps({'entries':entries}))
            with patch('scripts.classify_report_catalog.ROOT',root):result=apply_title_semantic_review([resolved,unknown,protected])
            self.assertEqual((result['reviewed_refs'],result['resolved_refs'],result['reviewed_unresolved_refs']),(2,1,1))
            self.assertEqual(unknown['main_category'],'unclassified');self.assertEqual(unknown['basis'],'title_semantic_review')
            self.assertTrue(unknown['title_semantic_evidence']['reviewed']);self.assertEqual(protected,before)

    def test_renamed_title_never_uses_old_semantic_decision(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            root=Path(temporary);folder=root/'data/report_categories';folder.mkdir(parents=True)
            (folder/'title_semantic.current.json').write_text(json.dumps({'entries':[semantic_entry('a','旧标题')]}))
            item={'public_id':'a','title':'新标题','main_category':'unclassified','basis':'title_keywords'}
            with patch('scripts.classify_report_catalog.ROOT',root):result=apply_title_semantic_review([item])
            self.assertEqual(result['title_sha_mismatch_refs'],1);self.assertEqual(item['basis'],'title_keywords')


class AssembleSemantics(unittest.TestCase):
    def queue(self,root,name,identifier,title):
        folder=root/name;folder.mkdir();group={'group_id':name,'subject_sha256':sha(title),'subject':title,
                                             'records':[{'public_id':identifier,'title':title,'title_sha256':sha(title)}]}
        (folder/'manifest.json').write_text(json.dumps({'items':[group],'queue_version':name,'source_metadata_sha256':'0'*64,'pending_records':1}))
        (folder/'sol_retained.queue.json').write_text(json.dumps({'assigned_reviewer':'Sol','items':[group]}))
        decision={'group_id':name,'subject_sha256':sha(title),'reviewed':True,'main_category':'equity_research','confidence':'medium',
                  'needs_review':True,'reviewer':'Sol','literal_span':title,'reason':'企业经营'}
        (folder/'sol.decisions.jsonl').write_text(json.dumps(decision)+'\n');return folder

    def test_two_batches_preserve_history_repeat_is_idempotent_and_new_title_replaces_identity(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            root=Path(temporary);first=self.queue(root,'first','a','甲公司产品扩展');second=self.queue(root,'second','b','乙公司订单增长')
            with patch('scripts.assemble_title_semantic_review.ROOT',root):
                assemble(first,require_complete=True);result=assemble(second,require_complete=True)
                current=root/'data/report_categories/title_semantic.current.json';before=current.read_bytes()
                self.assertEqual(result['reviewed_refs'],1);self.assertEqual(result['historical_projection_refs'],2)
                assemble(second,require_complete=True);self.assertEqual(current.read_bytes(),before)
                third=self.queue(root,'third','a','甲公司全新标题');result=assemble(third,require_complete=True)
                rows=json.loads(current.read_text())['entries'];self.assertEqual(len(rows),2)
                self.assertEqual(next(x for x in rows if x['public_id']=='a')['title_sha256'],sha('甲公司全新标题'))
                self.assertEqual(result['historical_total_reference_identities'],3)
                self.assertTrue(list((root/'data/report_categories/semantic_history').glob('*.json')))

    def test_incomplete_queue_and_absent_literal_are_rejected(self):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as temporary:
            root=Path(temporary);folder=self.queue(root,'first','a','公司经营')
            path=folder/'sol.decisions.jsonl';original=path.read_text();path.write_text('')
            with patch('scripts.assemble_title_semantic_review.ROOT',root),self.assertRaisesRegex(ValueError,'incomplete'):assemble(folder,require_complete=True)
            row=json.loads(original);row['literal_span']='不存在的片段';path.write_text(json.dumps(row)+'\n')
            with patch('scripts.assemble_title_semantic_review.ROOT',root),self.assertRaisesRegex(ValueError,'span'):assemble(folder,require_complete=True)


if __name__=='__main__':unittest.main()
