import hashlib
import json
from pathlib import Path
import unittest

from agent.cost_profit_price_guard import profit_outlook_without_target_price
from agent.luna_digest_v2_contract import VIEW_GUARD_V8, VIEW_GUARD_V9, _view_guard_diagnostics
from agent.paths import ROOT
from agent.luna_digest_v2_reproject import reproject_bundle_dir


SHA_RECEIPTS = (
    ('563e2973fc3baf834da56958391ef1c72cbbf3645e44cf466821bb8ea08ac402',
     '4d40bf7d36ac307a39820fed9044343dd8650ece9658a86dcddf62163f791b99'),
    ('ce5e24daf8940e3c0e6ad49b90bd51e5a8219267570fc12dc752402ac4884bd4',
     '09d422ef1e5a7d45e559b87148533f2c5608544242d1f9e7a043fdcd628f81b2'),
)


class CostProfitPriceGuardTests(unittest.TestCase):
    def test_two_original_receipts_remain_pending_under_v9(self):
        for pdf_sha, receipt_sha in SHA_RECEIPTS:
            with self.subTest(pdf_sha=pdf_sha):
                receipt = (ROOT / 'data/digest_v2/luna-digest-v2.6-text-views-runner'
                           / pdf_sha / 'stages/text-views-chunk-5/receipt.json')
                self.assertEqual(hashlib.sha256(receipt.read_bytes()).hexdigest(), receipt_sha)
                pages = json.loads(receipt.read_text())['response']['pages']
                raw, = (view for page in pages if page['page_number'] == 34
                        for view in page['views'] if '盈利有望向中枢回归' in view.get('quote', ''))
                self.assertEqual(raw['target_product'], '涤纶长丝')
                self.assertEqual(raw['price_implication'], 'bullish')
                self.assertTrue(profit_outlook_without_target_price(raw))
                self.assertNotIn('profit_outlook_not_target_price',
                                 _view_guard_diagnostics(raw, None, version=VIEW_GUARD_V8))
                self.assertIn('profit_outlook_not_target_price',
                              _view_guard_diagnostics(raw, None, version=VIEW_GUARD_V9))
                parent = receipt.parents[2]
                old = reproject_bundle_dir(parent, view_guard_version=VIEW_GUARD_V8)
                new = reproject_bundle_dir(parent, view_guard_version=VIEW_GUARD_V9)
                def claim(bundle):
                    matches = [v for v in bundle['views'] if v['page_number'] == 34
                               and '盈利有望向中枢回归' in v.get('quote', '')]
                    self.assertEqual(len(matches), 1)
                    return matches[0]
                self.assertEqual(claim(old)['review_status'], 'code_validated')
                self.assertEqual(claim(new)['review_status'], 'needs_code_repair')
                self.assertIn('profit_outlook_not_target_price', claim(new)['diagnostics'])

    def test_target_price_wording_preserves_price_effect(self):
        base = {'topic_slot': 'cost_profit', 'target_product': '镍',
                'price_implication': 'bullish', 'price_direction': None,
                'price_level': 'unknown',
                'statement': '利润修复，镍价有望偏强。',
                'quote': '利润修复，镍价有望偏强。'}
        self.assertFalse(profit_outlook_without_target_price(base))
        self.assertNotIn('profit_outlook_not_target_price',
                         _view_guard_diagnostics(base, None, version=VIEW_GUARD_V9))
        base['target_product'] = '涤纶长丝'
        base['statement'] = base['quote'] = '利润修复，涤纶长丝价格有望走强。'
        self.assertFalse(profit_outlook_without_target_price(base))

    def test_other_product_price_does_not_resolve_profit_only_target(self):
        row = {'topic_slot': 'cost_profit', 'target_product': '涤纶长丝',
               'price_implication': 'bullish', 'price_direction': None,
               'price_level': 'unknown',
               'statement': '若需求修复，长丝盈利有望向中枢回归。',
               'quote': '原油价格回落，若需求修复，长丝盈利有望向中枢回归。'}
        self.assertTrue(profit_outlook_without_target_price(row))

    def test_model_added_price_and_negated_source_price_do_not_clear_guard(self):
        row = {'topic_slot': 'cost_profit', 'target_product': '镍',
               'price_implication': 'bullish', 'price_direction': None,
               'price_level': 'unknown',
               'statement': '利润修复，镍价有望偏强。',
               'quote': '镍利润有望修复。'}
        self.assertTrue(profit_outlook_without_target_price(row))
        row['quote'] = '镍利润修复，镍价未必偏强。'
        self.assertTrue(profit_outlook_without_target_price(row))


if __name__ == '__main__':
    unittest.main()
