import copy
import json
import unittest
from agent.report_digest_measure import (VERSION,PREVIOUS_VERSION,LEGACY_VERSION,extend_extraction_schema,
    validate_claim_measure,validate_payload_measure,measure_identity,measure_gaps,measure_rules,MEASURE_FIELDS)

class MeasureSemanticsTests(unittest.TestCase):
    def claim(self,quote='10月产量387.9万吨',**extra):
        c={'id':'c1','kind':'observed','value':'387.9','unit':'万吨','statement':quote,'raw_value_text':'387.9万吨','period_text':'10月','evidence_ids':['e1'],'field_evidence':{},'measure_type':'level','comparison_kind':'unknown','comparison_basis_text':None}
        c.update(extra)
        for key in MEASURE_FIELDS:
            if c.get(key) not in (None,'unknown'):c['field_evidence'][key]=['e1']
        c['field_evidence']['unit']=['e1']
        return c,{'e1':{'id':'e1','page_number':1,'quote':quote}}
    def test_old_payload_is_untouched_and_no_defaults_change_fingerprints(self):
        legacy={'id':'old','value':'1','unit':'吨','evidence_ids':[]};before=json.dumps(legacy,sort_keys=True)
        result=validate_claim_measure(legacy,{});self.assertEqual(result['status'],'legacy_unchanged');self.assertEqual(measure_identity(legacy),{});self.assertEqual(json.dumps(legacy,sort_keys=True),before)
        payload={'claims':[legacy],'evidence':[],'mentions':[]};snapshot=copy.deepcopy(payload);validate_payload_measure(payload);self.assertEqual(payload,snapshot)
    def test_schema_is_additive_copy_and_new_fields_get_evidence_slots(self):
        original={'properties':{'claims':{'items':{'properties':{'field_evidence':{'properties':{}}},'required':['id']}}}};snapshot=copy.deepcopy(original);updated=extend_extraction_schema(original)
        self.assertEqual(original,snapshot);claim=updated['properties']['claims']['items'];self.assertTrue(MEASURE_FIELDS<=set(claim['properties']));self.assertTrue(MEASURE_FIELDS<=set(claim['properties']['field_evidence']['properties']));self.assertTrue(MEASURE_FIELDS<=set(claim['required']))
    def test_level_yoy_and_monthly_change_stay_distinct(self):
        level,e=self.claim();self.assertFalse(validate_claim_measure(level,e)['comparability_granted'])
        yoy,e=self.claim('10月产量同比增加1.89%',measure_type='relative_change',comparison_kind='yoy',comparison_basis_text='同比',value='1.89',unit='%',raw_value_text='同比+1.89%');validate_claim_measure(yoy,e)
        mom,e=self.claim('10月产量环比增加3.47%',measure_type='relative_change',comparison_kind='mom',comparison_basis_text='环比',value='3.47',unit='%',raw_value_text='环比+3.47%');validate_claim_measure(mom,e)
        self.assertNotEqual(measure_identity(level),measure_identity(yoy));self.assertNotEqual(measure_identity(yoy),measure_identity(mom))
    def test_bare_sequential_change_does_not_guess_month(self):
        c,e=self.claim('产量环比增加3.47%',measure_type='relative_change',comparison_kind='mom',comparison_basis_text='环比',period_text=None,value='3.47',unit='%',raw_value_text='环比+3.47%')
        with self.assertRaisesRegex(ValueError,'frequency'):validate_claim_measure(c,e)
        c['comparison_kind']='unknown';validate_claim_measure(c,e);self.assertIn('comparison_kind_unknown',measure_gaps(c))
    def test_weekly_环比上周_is_target_bound_and_versioned(self):
        quote='国内铝下游加工龙头企业开工率环比上周回升0.1个百分点'
        c,e=self.claim(quote,statement=quote,measure_type='rate_change',comparison_kind='wow',
            comparison_basis_text='环比上周',value='0.1',unit='个百分点',raw_value_text='回升0.1个百分点')
        c['field_evidence']['statement']=['e1']
        self.assertEqual(VERSION,'report-digest-measure-v3')
        validate_claim_measure(c,e)
        with self.assertRaisesRegex(ValueError,'frequency'):
            with measure_rules(LEGACY_VERSION):validate_claim_measure(c,e)
        with measure_rules(PREVIOUS_VERSION):validate_claim_measure(c,e)

    def test_weekly_frequency_does_not_borrow_another_metric_or_named_weekday(self):
        quote='开工率环比增加0.1个百分点，库存环比上周下降7.3%'
        c,e=self.claim(quote,statement='开工率环比增加0.1个百分点',measure_type='rate_change',
            comparison_kind='wow',comparison_basis_text='环比',value='0.1',unit='个百分点',raw_value_text='增加0.1个百分点')
        c['field_evidence']['statement']=['e1']
        with self.assertRaisesRegex(ValueError,'frequency'):validate_claim_measure(c,e)
        quote='开工率较上周四回升0.1个百分点'
        c,e=self.claim(quote,statement=quote,measure_type='rate_change',comparison_kind='wow',
            comparison_basis_text='较上周四',value='0.1',unit='个百分点',raw_value_text='回升0.1个百分点')
        c['field_evidence']['statement']=['e1']
        with self.assertRaisesRegex(ValueError,'frequency'):validate_claim_measure(c,e)
        quote='开工率环比上周四回升0.1个百分点'
        c,e=self.claim(quote,statement=quote,measure_type='rate_change',comparison_kind='wow',
            comparison_basis_text='环比上周四',value='0.1',unit='个百分点',raw_value_text='回升0.1个百分点')
        c['field_evidence']['statement']=['e1']
        with self.assertRaisesRegex(ValueError,'frequency'):validate_claim_measure(c,e)

    def test_weekly_and_yearly_bases_cannot_be_mixed(self):
        quote='开工率环比上周回升，同时库存同比下降'
        c,e=self.claim(quote,statement=quote,measure_type='rate_change',comparison_kind='wow',
            comparison_basis_text='环比上周回升，同时库存同比下降',value='0.1',unit='个百分点',raw_value_text='回升0.1个百分点')
        c['field_evidence']['statement']=['e1']
        with self.assertRaisesRegex(ValueError,'distinct references'):validate_claim_measure(c,e)
    def test_rate_change_unit_and_unknown_delta_are_not_guessed(self):
        c,e=self.claim('开工率环比增加0.2个百分点',measure_type='rate_change',comparison_basis_text='环比',value='0.2',unit='个百分点',raw_value_text='增加0.2个百分点');validate_claim_measure(c,e)
        c['unit']='%'
        with self.assertRaisesRegex(ValueError,'rate_change'):validate_claim_measure(c,e)
        c,e=self.claim('上周开工率54.51%（+2.7）',measure_type='rate_change',value='2.7',unit='个百分点',raw_value_text='+2.7')
        with self.assertRaisesRegex(ValueError,'Parenthesized'):validate_claim_measure(c,e)
        c['unit']=None;c['measure_type']='unknown';result=validate_claim_measure(c,e);self.assertIn('measure_unit_unknown',result['gaps']);self.assertFalse(result['comparability_granted'])
    def test_new_annotations_need_exact_same_claim_original_evidence(self):
        c,e=self.claim();c['field_evidence']['measure_type']=[]
        with self.assertRaisesRegex(ValueError,'same-claim'):validate_claim_measure(c,e)
        c,e=self.claim();c['comparison_basis_text']='同比';c['field_evidence']['comparison_basis_text']=['e1']
        with self.assertRaisesRegex(ValueError,'not in'):validate_claim_measure(c,e)
        c,e=self.claim();c['field_evidence']['measure_type']=['other'];e['other']={'id':'other','page_number':1,'quote':'10月'}
        with self.assertRaisesRegex(ValueError,'same-claim'):validate_claim_measure(c,e)
    def test_explicit_atomic_conflicts_are_rejected_without_inspecting_causal_periods(self):
        c,e=self.claim('10月产量同比增加1.89%、环比增加3.47%',measure_type='relative_change',comparison_kind='unknown',comparison_basis_text='同比增加1.89%、环比增加3.47%',value='1.89',unit='%',raw_value_text='1.89%')
        with self.assertRaisesRegex(ValueError,'distinct references'):validate_claim_measure(c,e)
        c,e=self.claim();c['raw_value_text']='54.51%（+2.7）'
        with self.assertRaisesRegex(ValueError,'multiple numeric'):validate_claim_measure(c,e)
        c,e=self.claim();c.update(horizon='短期下行，中期回升')
        with self.assertRaisesRegex(ValueError,'multiple target'):validate_claim_measure(c,e)
        c,e=self.claim();c.update(horizon='短期',condition='中期供给增加可能制约短期价格',statement='因中期供给预期变化，短期偏弱');validate_claim_measure(c,e)
        mentions={'a':{'entity_kind':'commodity','normalization':{'status':'confirmed','entity_id':'commodity:a'}},'b':{'entity_kind':'commodity','normalization':{'status':'confirmed','entity_id':'commodity:b'}}};c['subject_mention_ids']=['a','b']
        with self.assertRaisesRegex(ValueError,'mix confirmed subjects'):validate_claim_measure(c,e,mentions)
    def test_subject_scope_qualifiers_are_not_parallel_targets(self):
        c,e=self.claim();mentions={'china':{'entity_kind':'region','normalization':{'status':'confirmed','entity_id':'region:china'}},'poly':{'entity_kind':'commodity','normalization':{'status':'confirmed','entity_id':'commodity:poly'}},'company':{'entity_kind':'company','normalization':{'status':'confirmed','entity_id':'company:a'}}}
        c['subject_mention_ids']=['china','poly'];validate_claim_measure(c,e,mentions)
        c['subject_mention_ids']=['company','poly'];validate_claim_measure(c,e,mentions)
        mentions['other_company']={'entity_kind':'company','normalization':{'status':'confirmed','entity_id':'company:b'}};c['subject_mention_ids']=['company','other_company']
        with self.assertRaisesRegex(ValueError,'mix confirmed subjects'):validate_claim_measure(c,e,mentions)

    def test_numeric_range_and_qualitative_state_have_different_contracts(self):
        c,e=self.claim('价格区间23000至24000元/吨',measure_type='range',value=None,unit='元/吨',raw_value_text='23000至24000元/吨',value_relation='range');validate_claim_measure(c,e)
        c['measure_type']='level'
        with self.assertRaisesRegex(ValueError,'multiple numeric'):validate_claim_measure(c,e)
        c,e=self.claim('高位宽幅震荡',measure_type='qualitative_state',value=None,unit=None,raw_value_text=None);validate_claim_measure(c,e)
        c['value']='0'
        with self.assertRaisesRegex(ValueError,'Qualitative'):validate_claim_measure(c,e)

    def test_signed_changes_reject_only_explicit_own_direction_contradictions(self):
        for measure,unit in [('absolute_change','吨'),('relative_change','%'),('rate_change','个百分点')]:
            for value,direction in [('11.25','down'),('-11.25','up')]:
                c,e=self.claim('变化11.25',measure_type=measure,value=value,unit=unit,raw_value_text=value,direction=direction)
                snapshot=copy.deepcopy(c)
                with self.subTest(measure=measure,value=value,direction=direction),self.assertRaisesRegex(ValueError,'contradicts its explicit direction'):validate_claim_measure(c,e)
                self.assertEqual(c,snapshot)
            for value,direction in [('-11.25','down'),('+11.25','up'),('0','down'),('-0.00','up'),('11.25','unknown'),('-11.25',None)]:
                c,e=self.claim('变化11.25',measure_type=measure,value=value,unit=unit,raw_value_text=value,direction=direction);validate_claim_measure(c,e)
        legacy={'id':'old','value':'11.25','direction':'down'};before=copy.deepcopy(legacy)
        self.assertFalse(validate_claim_measure(legacy,{})['annotated']);self.assertEqual(legacy,before)
        c,e=self.claim('水平值11.25',value='11.25',raw_value_text='11.25',direction='down');validate_claim_measure(c,e)

if __name__=='__main__':unittest.main()
