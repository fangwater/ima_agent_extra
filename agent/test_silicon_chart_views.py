"""Display projection tests use synthetic dictionaries, never database writes."""
import unittest
from agent.silicon_chart_views import aggregate,grouping_key


def doc(ident='a',variant='unstated',value='10',status='observed',scope='全国社会库存',day='2024-02-08'):
    s=dict(id=ident,source_kind='public_preview',source={'publisher':'SMM'},subject='工业硅',statistical_scope_literal=scope,scope_variant=variant,measure_kind='absolute_total',axis_mode='statistical_date',unit='万吨')
    p=dict(date=day,value=value,status=status,current_selection=None,correction_history=[],break_before=False,variants=[dict(id=ident,value=value or '10',active=status!='retracted',citations=[dict(status='active' if status!='retracted' else 'value_withdrawn',quote='原文')])])
    return dict(series=s,points=[p])


class ChartViewsTests(unittest.TestCase):
    def test_variant_only_merges(self):
        a,b=doc(),doc('b','delivery_explicit')
        self.assertEqual(grouping_key(a['series']),grouping_key(b['series']))
        d=aggregate([a,b]);self.assertEqual(len(d['points']),1)
        self.assertEqual(len(d['points'][0]['variants']),1)
        self.assertEqual(len(d['points'][0]['variants'][0]['citations']),2)
        self.assertNotEqual(grouping_key(a['series']),grouping_key(doc(scope='主要地区社会库存')['series']))

    def test_conflict_never_averaged(self):
        p=aggregate([doc(),doc('b',value='11')])['points'][0]
        self.assertIsNone(p['value']);self.assertEqual(p['status'],'conflict')

    def test_withdrawn_and_unresolved_never_resurrect(self):
        self.assertIsNone(aggregate([doc(value=None,status='retracted')])['points'][0]['value'])
        self.assertIsNone(aggregate([doc(value=None,status='conflict'),doc('b')])['points'][0]['value'])

    def test_selected_effective_value_honored(self):
        a=doc(status='selected');a['points'][0]['variants'].append(dict(id='rejected',value='11',active=True,citations=[]))
        self.assertEqual(aggregate([a,doc('b')])['points'][0]['value'],'10')

    def test_official_calendar_holidays_and_missing(self):
        a=doc();a['series'].update(source_kind='official_gfex_warehouse',variety='si')
        b=doc(day='2024-02-19');a['points']+=b['points']
        d=aggregate([a],['2024-02-08','2024-02-19']);self.assertFalse(d['points'][1]['break_before'])
        d=aggregate([a],['2024-02-08','2024-02-09','2024-02-19']);self.assertTrue(d['points'][1]['break_before'])
        self.assertEqual(d['points'][1]['missing_trading_dates_before'],['2024-02-09'])

if __name__=='__main__':unittest.main()
