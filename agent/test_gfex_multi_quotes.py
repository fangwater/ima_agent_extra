"""Validate LC/PT/PD unit and raw-row boundaries before any database operation."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from agent.storage import ROOT
from agent.silicon_history_import import import_quotes

CANDIDATES = ROOT/'data/agent/public_sources/gfex_multi_commodity_20261112/quotes_candidates.json'

@unittest.skipUnless(CANDIDATES.exists(), 'Locally captured official multi-commodity fixtures required')
class MultiCommodityQuoteGuards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        points = json.loads(CANDIDATES.read_text())['candidates']
        cls.pt = next(c for c in points if c['variety'] == 'pt')
        cls.lc = next(c for c in points if c['variety'] == 'lc')

    def reject(self, point, message):
        with tempfile.TemporaryDirectory(dir=ROOT/'tmp') as directory:
            path = Path(directory)/'candidate.json'
            path.write_text(json.dumps({'candidates': [point]}, ensure_ascii=False))
            with self.assertRaisesRegex(ValueError, message):
                import_quotes(str(path))

    def test_platinum_cannot_use_silicon_quote_unit(self):
        point = copy.deepcopy(self.pt)
        point['unit'] = '元/吨'
        self.reject(point, 'unit mismatch')

    def test_unit_evidence_sha_is_required_and_checked(self):
        point = copy.deepcopy(self.pt)
        point['unit_source_raw_sha256'] = '0'*64
        self.reject(point, 'checksum mismatch')

    def test_unit_evidence_cannot_change_product_page(self):
        point = copy.deepcopy(self.pt)
        point['unit_source_url'] = 'http://www.gfex.com.cn/gfex/tsl/sspz.shtml'
        self.reject(point, 'evidence mismatch')

    def test_literal_row_and_date_are_bound_to_original_csv(self):
        point = copy.deepcopy(self.lc)
        point['selected_row']['结算价'] = '0'
        point['value'] = '0'
        self.reject(point, 'raw row mismatch')

    def test_csv_bytes_cannot_change(self):
        point = copy.deepcopy(self.lc)
        point['raw_snapshot_sha256'] = '0'*64
        self.reject(point, 'CSV SHA mismatch')
