from datetime import date
import unittest

from .luna_digest_v2_contract import project_page_extraction
from .qualitative_fact_recovery import recover
from .repair_non_price_directions import PARENT_FACT_FIELDS, _check_parent_fact_rows
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class PendingReviewTests(unittest.TestCase):
    def test_db_parent_recheck_agrees_with_written_date(self):
        original = dict.fromkeys(PARENT_FACT_FIELDS)
        original.update(item_id="fact", asof="2026-11", evidence={}, diagnostics=["invalid_asof_iso_date"])
        stored = {**original, "asof": None}
        _check_parent_fact_rows([stored], [original])
        with self.assertRaisesRegex(ValueError, "differs on asof"):
            _check_parent_fact_rows([{**stored, "asof": date(2026, 11, 30)}], [original])
        _check_parent_fact_rows([{**stored, "asof": date(2026, 11, 30)}], [{**original, "asof": "20261130"}])

    def test_movement_and_record_duration_are_not_price_levels(self):
        examples = [
            dict(quote="上周沪锌主力期价窄幅震荡", subject="沪锌主力期价", metric="锌价走势", metric_category="price",
                 measure_type="range", raw_value_text="窄幅震荡", value=None, unit=None, period_text="上周"),
            dict(quote="印度棕榈油进口量创15个月新高。", subject="印度棕榈油进口量", metric="印度棕榈油进口量",
                 metric_category="demand", measure_type="qualitative_state", raw_value_text="15", value="15", unit="个月"),
        ]
        for example in examples:
            raw = _fact(**example)
            source = page(1, raw["quote"])
            row, = project_page_extraction({"facts": [raw]}, source, "e" * 64)["facts"]
            patch = recover(row, row["evidence"], source, row["diagnostics"])
            self.assertEqual(patch["measure_type"], "qualitative_state")
            final, = project_page_extraction({"facts": [{**raw, **patch}]}, source, "e" * 64)["facts"]
            self.assertEqual(final["diagnostics"], [])
            self.assertIsNone(final["value"])
            for change in ({"subject": "另一品种"}, {"statement": "预计" + raw["statement"]}):
                self.assertFalse(recover({**row, **change}, row["evidence"], source, row["diagnostics"]))
