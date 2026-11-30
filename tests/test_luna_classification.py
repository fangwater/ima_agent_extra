"""Semantic task identity, source fidelity and controlled output validation."""
import copy
import json
from pathlib import Path
import tempfile
import unittest
from agent.luna_classification import (make_task,validate_task,validate_result,build_prompt,result_schema,SCHEMA_VERSION,IDENTITY_FIELDS,sha)
from scripts.prepare_luna_classification import prepare,output_path
ROOT=Path(__file__).resolve().parents[1]
ID='a'*32


def result(task):
    source='cached_intro' if any(s['source_id']=='cached_intro' for s in task['sources']) else 'title'
    quote=next(s['text'] for s in task['sources'] if s['source_id']==source)
    ref=[{'source_id':source,'quote':quote}]
    return {**{key:task[key] for key in IDENTITY_FIELDS},'schema_version':SCHEMA_VERSION,'returned_model':None,
      'main_category':'equity_research','secondary_categories':[],'research_themes':['earnings'],'report_form':'earnings_review','frequency':None,
      'research_object':'公司经营','core_question':'收入利润的变化','coverage_period':'第三季度','status':'classified','confidence':'medium','needs_review':True,'basis':'cached_intro_semantic' if source=='cached_intro' else 'title_semantic',
      'evidence':{'main_category':copy.deepcopy(ref),'secondary_categories':{},'research_themes':{'earnings':copy.deepcopy(ref)},'report_form':copy.deepcopy(ref),'frequency':[],'research_object':copy.deepcopy(ref),'core_question':copy.deepcopy(ref),'coverage_period':copy.deepcopy(ref)},
      'quality_flags':[] if source=='cached_intro' else ['missing_intro'],'reason':'本篇简介明确公司经营与三季度业绩','limitations':['仅标题和已缓存简介，不代表全文审阅'],'open_questions':[],'proposed_themes':[]}

class LunaContract(unittest.TestCase):
    def task(self,**extra):return make_task(ID,'公司三季报点评','公司发布三季报，营收增长，利润下降。',**extra)
    def test_semantic_labels_do_not_require_literal_name_but_every_field_cites_exact_source(self):
        task=self.task();out=result(task);self.assertTrue(validate_result(task,out)['valid'])
        self.assertNotIn('经营与业绩',task['sources'][1]['text']);self.assertFalse(validate_result(task,out)['semantic_support_independently_confirmed'])
        self.assertNotIn('audit_expected',build_prompt(task)['user'])
    def test_unknown_values_bad_quotes_missing_evidence_and_extra_fields_are_rejected(self):
        task=self.task()
        for mutate in [lambda r:r.update(main_category='new_main'),lambda r:r['evidence']['research_themes'].clear(),lambda r:r['evidence']['main_category'][0].update(quote='不存在的原文'),lambda r:r.update(summary='unsolicited'),lambda r:r.update(needs_review=1)]:
            out=result(task);mutate(out)
            with self.assertRaises(ValueError):validate_result(task,out)
    def test_other_report_result_and_other_report_source_are_rejected(self):
        task=self.task();out=result(task);out['public_id']='b'*32
        with self.assertRaisesRegex(ValueError,'identity'):validate_result(task,out)
        out=result(task);out['evidence']['main_category'][0]['source_id']='another_report'
        with self.assertRaisesRegex(ValueError,'source'):validate_result(task,out)
        with self.assertRaisesRegex(ValueError,'another report'):self.task(pdf_fragments=[{'report_public_id':'b'*32,'physical_page':1,'pdf_sha256':'c'*64,'text':'公司经营'}])
    def test_user_instruction_is_exact_bound_and_has_highest_priority(self):
        override={'public_id':ID,'title_sha256':sha('公司三季报点评'),'main_category':'macro_research','source_text':'用户明确归宏观','reason':'用户分类口径优先','decided_at':'2026-11-12'}
        task=self.task(user_override=override);out=result(task)
        with self.assertRaisesRegex(ValueError,'highest priority'):validate_result(task,out)
        out.update(main_category='macro_research',basis='user_taxonomy_override',quality_flags=['user_override_applied']);out['evidence']['main_category']=[{'source_id':'user_instruction','quote':'用户明确归宏观'}];self.assertTrue(validate_result(task,out)['valid'])
        with self.assertRaisesRegex(ValueError,'exact report title'):make_task(ID,'改名','简介',user_override=override)
    def test_insufficient_information_is_valid_and_not_forced_into_comprehensive(self):
        task=make_task(ID,'守正待时');out=result(task)
        for key in ['main_category','report_form','frequency','research_object','core_question','coverage_period']:out[key]=None;out['evidence'][key]=[]
        out.update(research_themes=[],status='needs_evidence',basis='insufficient_evidence',confidence='low',quality_flags=['missing_intro','ambiguous_subject'],open_questions=['需要明确研究的是哪一种资产或对象'])
        out['evidence']['research_themes']={};self.assertTrue(validate_result(task,out)['valid'])
    def test_financial_coverage_frequency_is_quality_warning_not_keyword_final_judgment(self):
        task=self.task();out=result(task);out['frequency']='quarterly';out['evidence']['frequency']=[{'source_id':'title','quote':'三季报'}]
        report=validate_result(task,out);self.assertTrue(report['valid']);self.assertTrue(report['quality_warnings'])
    def test_no_pdf_means_no_invented_page_and_supplied_pdf_excerpt_scope_is_disclosed(self):
        task=self.task();out=result(task);out['evidence']['main_category'][0]['physical_page']=1
        with self.assertRaises(ValueError):validate_result(task,out)
        task=self.task(pdf_fragments=[{'report_public_id':ID,'physical_page':2,'pdf_sha256':'c'*64,'text':'公司营收增长'}]);out=result(task)
        with self.assertRaisesRegex(ValueError,'PDF excerpt'):validate_result(task,out)
        out['quality_flags']=['partial_pdf_only'];self.assertTrue(validate_result(task,out)['valid'])
    def test_new_theme_proposal_does_not_change_controlled_theme_values(self):
        task=self.task();out=result(task);out['proposed_themes']=[{'label':'经营韧性比较','definition':'公司经营韧性的比较研究','evidence_refs':[{'source_id':'cached_intro','quote':'营收增长'}]}]
        self.assertTrue(validate_result(task,out)['valid']);out['research_themes'].append('经营韧性比较')
        with self.assertRaises(ValueError):validate_result(task,out)
    def test_source_hash_truncation_and_model_identity_are_honest(self):
        task=self.task();out=result(task);out['returned_model']='gpt-6-luna'
        with self.assertRaisesRegex(ValueError,'returned_model'):validate_result(task,out)
        broken=copy.deepcopy(task);broken['sources'][1]['text']='篡改'
        with self.assertRaisesRegex(ValueError,'checksum'):validate_task(broken)
        # A previously truncated upstream cached introduction may be flagged even
        # when task preparation supplied the complete cached string unchanged.
        out=result(task);out['quality_flags']=['truncated_source'];self.assertTrue(validate_result(task,out)['valid'])
        self.assertFalse(task['sources'][1]['truncated'])
    def test_v2_conflict_keeps_boundary_question_and_medium_support_without_approval(self):
        task=self.task();out=result(task);out.update(status='conflict',confidence='medium',quality_flags=['conflicting_sources'],open_questions=['需完整摘要分清行业与基金产品的核心问题'])
        self.assertTrue(validate_result(task,out)['valid'])
        out['confidence']='high'
        with self.assertRaisesRegex(ValueError,'Conflict'):validate_result(task,out)
    def test_frozen_v1_task_is_not_reinterpreted_by_current_v2_validator(self):
        old=next((ROOT/'data/luna_classification/pilot-v1/tasks').glob('*.json'));before=old.read_bytes()
        with self.assertRaisesRegex(ValueError,'version mismatch'):validate_task(json.loads(before))
        self.assertEqual(old.read_bytes(),before)
    def test_compound_object_can_cite_multiple_literal_spans_without_claiming_semantic_approval(self):
        task=self.task();out=result(task);out['research_object']='公司经营与三季度收入利润'
        out['evidence']['research_object']=[{'source_id':'title','quote':'公司三季报点评'},{'source_id':'cached_intro','quote':'营收增长，利润下降'}]
        report=validate_result(task,out);self.assertTrue(report['valid']);self.assertFalse(report['semantic_support_independently_confirmed'])
    def test_prepare_excludes_audit_expectations_and_does_not_publish(self):
        sample=json.loads((ROOT/'data/report_categories/luna-pilot-v1/sample_selection.json').read_text())['entries'][0]
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as tmp:
            folder=Path(tmp);selection=folder/'selection.json';selection.write_text(json.dumps([{'public_id':sample['public_id'],'audit_expected':{'main_category':'DO_NOT_LEAK'},'main_category':'OLD_CLASSIFICATION'}]))
            output=folder/'pilot';manifest=prepare(selection,output,1);self.assertEqual(manifest['task_count'],1)
            task=json.loads(next((output/'tasks').glob('*.json')).read_text());self.assertNotIn('DO_NOT_LEAK',json.dumps(task));self.assertNotIn('OLD_CLASSIFICATION',json.dumps(task));self.assertTrue(validate_task(task))
        with self.assertRaisesRegex(ValueError,'published'):output_path(ROOT/'data/report_categories/overwrite.json')
