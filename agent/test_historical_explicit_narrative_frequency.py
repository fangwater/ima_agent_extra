import unittest

from .historical_explicit_narrative_frequency import decision
from .luna_digest_v2_router import bind_quote_to_page


_BASE = {
    "page_number":1, "quote":"较上周增3.6 万吨", "statement":"全国氧化铝库存较上周增加3.6万吨。",
    "subject":"全国氧化铝", "metric":"库存周变化", "comparison_kind":"wow", "comparison_basis_text":"较上周",
    "period_text":"截至11月19日", "source_name":None,"source_role":"unknown","kind":"observed",
    "measure_type":"absolute_change","unit":"万吨","raw_value_text":"3.6","value":"3.6",
    "diagnostics":["comparison_frequency_not_explicit"],
}
_SOURCE = "库存：截至11月19日全国氧化铝库存量为651.9 万吨，较上周增3.6 万吨。"


def _proof(text, row):
    page = {"page_number":1, "blocks":[{"id":"b1","bbox":[.1,.2,.8,.3],"text":text}]}
    return decision(row, bind_quote_to_page(row["quote"],page), page, {1:page})


class HistoricalExplicitNarrativeFrequencyTest(unittest.TestCase):
    def test_bound_weekly_comparison_keeps_level_and_reporting_date(self):
        proof = _proof(_SOURCE, _BASE)
        self.assertEqual(proof["comparison_frequency"],{"kind":"wow","reference":"较上周"})
        self.assertIn("截至11月19日",proof["source_span"])
        self.assertEqual(proof["evidence"]["bboxes"],[[.1,.2,.8,.3]])

    def test_no_cross_subject_observation_period_or_forecast_borrowing(self):
        for data in (
            {**_BASE,"subject":"全国纯碱"}, {**_BASE,"comparison_kind":"mom"},
            {**_BASE,"period_text":"截至11月20日"}, {**_BASE,"value":"3.7"},
            {**_BASE,"kind":"estimate"}, {**_BASE,"statement":"全国氧化铝产量较上周增加3.6万吨。"},
        ):
            self.assertIsNone(_proof(_SOURCE, data))
        self.assertIsNone(_proof(_SOURCE.replace("截至","预计截至"), _BASE))
        different = _SOURCE.replace("，较上周增", "。全国纯碱库存，较上周增")
        self.assertIsNone(_proof(different, _BASE))

    def test_reporting_week_and_prior_weekday_are_not_weekly_benchmarks(self):
        for quote in ("环比增3.6 万吨","较上周四增3.6 万吨"):
            new = _SOURCE.replace("较上周增3.6 万吨", quote)
            self.assertIsNone(_proof(new,{**_BASE,"quote":quote}))
