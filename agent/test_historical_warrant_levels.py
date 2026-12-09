import unittest

from .historical_warrant_levels import decision
from .luna_digest_v2_router import bind_quote_to_page


_STEEL = (
    "11 月25 日，螺纹钢主力合约（rb2701）收至3062 元/吨，涨跌幅+1.12%（+34 元/吨）。"
    "当日注册仓单10058\n吨，环比持平。现货端，螺纹钢天津汇总价格为3180 元/吨。"
)
_EXCHANGE = (
    "根据Wind，2026年11⽉17⽇收盘，⼴州期货交易所铂⾦主⼒合约下跌0.69%，报357.85元/克。"
    "仓单数据⽅⾯，据⼴期所数据，11⽉17⽇，⼴期所铂仓单为2556⼿，环⽐+\n4⼿；"
    "⼴期所钯仓单为5113⼿，环⽐-12⼿。"
)
_BASE = {
    "kind": "observed", "measure_type": "level", "comparison_kind": "unknown",
    "metric_category": "inventory", "comparison_basis_text": None, "asof": None,
    "diagnostics": ["quote_not_found_on_page"], "page_number": 1,
}
_STEEL_ROW = {
    **_BASE, "quote": "当日注册仓单10058 吨", "statement": "螺纹钢当日注册仓单为10058吨。",
    "subject": "螺纹钢", "unit": "吨", "value": "10058", "raw_value_text": "10058",
    "period_text": "当日", "metric": "注册仓单", "source_name": None, "source_role": "unknown",
}
_EXCHANGE_ROW = {
    **_BASE, "quote": "据广期所数据，11月17日，广期所铂仓单为2556手，环比+4手。",
    "statement": "11月17日广期所铂仓单为2556手。", "subject": "广期所铂仓单", "unit": "手",
    "value": "2556", "raw_value_text": "2556", "period_text": "11月17日",
    "metric": "仓单数量", "source_name": "广期所", "source_role": "data_producer",
}


def review(row, text):
    page = {"page_number": 1, "blocks": [{"id": "p1-b3", "bbox": [.09, .25, .62, .32], "text": text}]}
    return decision(row, bind_quote_to_page(row["quote"], page), page, {1: page})


class HistoricalWarrantLevelsTest(unittest.TestCase):
    def test_steel_predecessor_owns_warrant_level(self):
        proposal = review(_STEEL_ROW, _STEEL)
        self.assertEqual(proposal["fields"], {"quote": "当日注册仓单10058\n吨"})
        self.assertIn("rb2701", proposal["source_scope"])
        for source in (_STEEL.replace("rb2701", "hc2701"), _STEEL.replace("。当日注册", "。热卷数据如下。当日注册")):
            self.assertIsNone(review(_STEEL_ROW, source))

    def test_exchange_date_and_data_role_stay_separate_from_market_price_source(self):
        proposal = review(_EXCHANGE_ROW, _EXCHANGE)
        self.assertEqual(proposal["fields"], {"quote": "⼴期所铂仓单为2556⼿"})
        self.assertIn("据⼴期所数据，11⽉17⽇", proposal["source_scope"])
        for fields in (
            {"subject": "广期所钯仓单"}, {"period_text": "11月18日"}, {"source_name": "Wind"},
            {"source_role": "report_publisher"}, {"unit": "吨"}, {"value": "5113"},
            {"comparison_kind": "dod"}, {"kind": "forecast"},
            {"statement": "11月17日广期所铂仓单为2556手，环比增加8手。"},
        ):
            with self.subTest(fields=fields):
                self.assertIsNone(review({**_EXCHANGE_ROW, **fields}, _EXCHANGE))

    def test_rejects_duplicate_source_span(self):
        self.assertIsNone(review(_STEEL_ROW, _STEEL + _STEEL))
