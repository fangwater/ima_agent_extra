import unittest

from .historical_quote_fact_fields import decision
from .luna_digest_v2_contract import project_page_extraction
from .test_luna_digest_v2_m4 import page
from .test_luna_digest_v2_m13 import _fact


class HistoricalQuoteFactFieldsTests(unittest.TestCase):
    def setUp(self):
        quote = "截至4月2日，本周国内甲醇整体装置开工负荷为79.46%"
        self.raw = _fact(
            quote, subject="国内甲醇装置", metric="整体开工负荷", metric_category="operating_rate",
            raw_value_text="79.46%", value="79.46", measure_type="level", period_text="截至4月2日",
        )
        self.actual = quote.replace("截至", "截止", 1)

    def decide(self, raw, text):
        source = page(2, text)
        baseline, = project_page_extraction({"facts": [raw]}, source, "a" * 64)["facts"]
        proof = decision(baseline, baseline["evidence"], source, {2: source})
        if proof:
            (fixed,) = project_page_extraction({"facts": [{**raw, **proof["fields"]}]}, source, "a" * 64)["facts"]
            self.assertEqual(fixed["diagnostics"], [])
            self.assertEqual(fixed["evidence"]["bboxes"], proof["evidence"]["bboxes"])
        return proof

    def test_exact_original_cutoff_wording_preserves_factual_precision(self):
        proof = self.decide(self.raw, "2、" + self.actual + "，环比下降0.01个百分点。")
        self.assertEqual(proof["fields"], {"quote": self.actual})
        self.assertEqual(proof["evidence"]["page_number"], 2)

    def test_date_scope_scalar_and_occurrence_must_remain_exact(self):
        self.assertIsNone(self.decide(self.raw, self.actual + "。" + self.actual))
        self.assertIsNone(self.decide(self.raw, self.actual + "至81%"))
        self.assertIsNone(self.decide(self.raw, self.actual.replace("4月2日", "4月3日")))
        self.assertIsNone(self.decide(self.raw, self.actual.replace("国内甲醇", "国内乙醇")))
        self.assertIsNone(self.decide({**self.raw, "asof": "2025-04-02"}, self.actual))
        self.assertIsNone(self.decide({**self.raw, "statement": self.raw["statement"].replace("79.46", "79.47")}, self.actual))
