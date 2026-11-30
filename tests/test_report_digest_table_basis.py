import unittest

from agent.report_digest_measure import (
    VERSION, PREVIOUS_VERSION, LEGACY_VERSION, measure_rules, validate_claim_measure,
)


class TableBasisTests(unittest.TestCase):
    header = '品种 最新 日变化 周变化 合约 最新 日变化 周变化'
    row = '伦敦铂金（美元/盎司） 1542.10 29.10 104.60'

    def claim(self, label, kind, statement=None, basis=None, proof=None):
        header = {'id': 'e3', 'page_number': 1, 'quote': self.header}
        row = {'id': 'e4', 'page_number': 1, 'quote': self.row}
        statement = statement or f'伦敦铂金{label}为29.10美元/盎司'
        basis = basis or label
        comparison_proof = proof or f'{self.header} {label}'
        claim = {
            'id': 'c1', 'kind': 'observed', 'statement': statement,
            'value': '29.10', 'unit': '美元/盎司', 'raw_value_text': '29.10',
            'measure_type': 'absolute_change', 'comparison_kind': kind,
            'comparison_basis_text': basis, 'evidence_ids': ['e3', 'e4'],
            'field_evidence': {
                'measure_type': ['e4'], 'comparison_kind': ['e3', 'e4'],
                'comparison_basis_text': ['e3'], 'statement': ['e3', 'e4'],
                'unit': ['e4'], 'value': ['e4'],
            },
        }
        return claim, {'e3': header, 'e4': row}

    def test_explicit_daily_and_weekly_table_labels_are_accepted_in_v3(self):
        self.assertEqual(VERSION, 'report-digest-measure-v3')
        for label, kind in [('日变化', 'dod'), ('周变化', 'wow')]:
            claim, evidence = self.claim(label, kind)
            validate_claim_measure(claim, evidence)

    def test_table_labels_require_matching_basis_statement_and_claim_evidence(self):
        invalid = [
            self.claim('日变化', 'wow'),
            self.claim('周变化', 'dod'),
            self.claim('周变化', 'wow', statement='伦敦铂金日变化为29.10美元/盎司'),
            self.claim('较上周四', 'wow'),
            self.claim('环比上周四', 'wow'),
            self.claim('环比', 'wow'),
            self.claim('日变化和周变化', 'dod', statement='伦敦铂金日变化和周变化均有数值'),
            self.claim('日变化率', 'dod'),
            self.claim('日变化', 'dod', statement='伦敦铂金日变化与周变化均为29.10美元/盎司'),
        ]
        for claim, evidence in invalid:
            with self.subTest(basis=claim['comparison_basis_text'], statement=claim['statement']):
                with self.assertRaises(ValueError):
                    validate_claim_measure(claim, evidence)

        claim, evidence = self.claim('周变化', 'wow', statement='伦敦铂金变化为29.10美元/盎司')
        with self.assertRaises(ValueError):
            validate_claim_measure(claim, evidence)
        claim, evidence = self.claim('周变化', 'wow')
        claim['field_evidence']['comparison_kind'] = ['e4']
        with self.assertRaises(ValueError):
            validate_claim_measure(claim, evidence)

    def test_v1_and_v2_replay_rejects_new_table_labels(self):
        for label, kind in [('日变化', 'dod'), ('周变化', 'wow')]:
            claim, evidence = self.claim(label, kind)
            for version in (LEGACY_VERSION, PREVIOUS_VERSION):
                with self.subTest(label=label, version=version):
                    with measure_rules(version), self.assertRaisesRegex(ValueError, 'frequency'):
                        validate_claim_measure(claim, evidence)

    def test_v2_weekly_phrase_behavior_is_preserved(self):
        phrase = '环比上周'
        claim, evidence = self.claim(phrase, 'wow', statement=f'伦敦铂金{phrase}为29.10美元/盎司',
                                     proof=f'{self.header} {phrase}')
        evidence['e4']['quote'] += f' {phrase}'
        evidence['e3']['quote'] += f' {phrase}'
        with measure_rules(PREVIOUS_VERSION):
            validate_claim_measure(claim, evidence)


if __name__ == '__main__':
    unittest.main()
