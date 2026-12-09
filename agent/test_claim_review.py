from datetime import date
import unittest

from .luna_digest_v2_contract import project_page_extraction
from .claim_review import merge_interval_summaries
from .page_field_evidence import V5_VERSION
from .qualitative_fact_recovery import recover
from .repair_non_price_directions import PARENT_FACT_FIELDS, _check_parent_fact_rows
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class PendingReviewTests(unittest.TestCase):
    def test_interval_summary_links_only_to_one_admitted_matching_formula(self):
        def item(name, page, source, *, status="code_validated", season="淡季"):
            proof = {"scope_key": ["生猪", season, "供给过剩", "生产系数平稳"], "scope_source": source,
                     "interval": {"lower": "10.0", "upper": "13.0", "unit": "元/公斤"},
                     "evidence": {"page_number": page}}
            return {"item_id": name, "page_number": page, "review_status": status, "diagnostics": [],
                    "code_repairs": [{"rule_version": V5_VERSION, "steps": [{"source_proof": proof}]}]}

        summary = item("summary", 1, "summary")
        formula = item("formula", 7, "formula")
        parent = {"item_id": "summary", "review_status": "needs_code_repair"}
        result = {"facts": [summary, formula], "audit": [{"item_id": "summary", "steps": []}]}
        merge_interval_summaries(result, {"summary": parent})
        self.assertEqual(result["facts"], [formula])
        duplicate, = result["duplicates"]
        self.assertEqual(duplicate["item"], parent)
        self.assertEqual(duplicate["canonical_item_id"], "formula")
        self.assertEqual(result["audit"][0]["outcome"], "duplicate")
        for others in ([item("formula", 7, "formula", status="ready_for_review")],
                       [item("formula", 7, "formula", season="旺季")],
                       [formula, item("second", 9, "formula")]):
            result = {"facts": [summary, *others]}
            merge_interval_summaries(result, {"summary": parent})
            self.assertEqual(result["facts"], [summary, *others])
            self.assertNotIn("duplicates", result)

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
