import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .section_technical_levels import decision


def _block(n, text, bbox):
    return {"id": f"p1-b{n}", "text": text, "bbox": bbox}


def _page(*body, title="【冠通期货研究报告】", publication="发布日期：2026 年12 月7 日"):
    return {
        "page_number": 1,
        "blocks": [
            _block(0, title, (.37, .10, .62, .115)),
            _block(1, publication, (.59, .16, .83, .175)),
            *[_block(n + 2, text, (.15, .24 + n * .026, .85, .254 + n * .026)) for n, text in enumerate(body)],
        ],
    }


def _row(**changes):
    return {
        "kind": "observed", "subject": "短纤", "metric": "短纤压力位", "metric_category": "price",
        "raw_value_text": "8000", "value": None, "unit": "元/吨", "measure_type": "range",
        "comparison_kind": "unknown", "comparison_basis_text": None, "period_text": None,
        "asof": "2026-12-07", "source_name": None, "source_role": "unknown",
        "statement": "短纤压力位在8000附近。", "quote": "短纤支撑7740 附近，压力8000 附近",
        **changes,
    }


def _try(row, page):
    return decision(row, bind_quote_to_page(row["quote"], page), page, {1: page})


class SectionTechnicalLevelsTests(unittest.TestCase):
    def setUp(self):
        self.a = "截至12 月07 日收盘，短纤主力震荡调整，最高7912 元/吨，最低7734 元"
        self.b = "/吨，收跌0.78%报7856 元/吨，短纤支撑7740 附近，压力8000 附近。"

    def test_same_column_price_unit_and_paired_level_are_proved(self):
        source = _page(self.a, self.b)
        result = _try(_row(), source)
        self.assertEqual(result["rule"], "dated_contract_technical_level")
        self.assertEqual(result["fields"], {"kind": "estimate", "measure_type": "level", "value": "8000", "unit": "元/吨"})
        self.assertEqual(result["evidence"]["block_ids"], ["p1-b2", "p1-b3"])
        self.assertEqual(result["metadata_anchors"]["issue_date"]["block_id"], "p1-b1")
        self.assertEqual(result["metadata_anchors"]["price_unit_text"], "7856元/吨")
        self.assertIn("附近", result["source_span"])

    def test_different_column_and_spot_unit_do_not_prove_futures_unit(self):
        source = _page(self.a, self.b)
        source["blocks"][-1]["bbox"] = (.01, .266, .12, .28)
        self.assertIsNone(_try(_row(), source))
        spot = "短纤现货价格为7856元/吨。"
        section = "截至12月7日收盘，短纤主力开盘7912，收盘价7856，短纤支撑7740 附近，压力8000 附近。"
        self.assertIsNone(_try(_row(), _page(spot, section)))

    def test_disagreeing_bounds_date_identity_and_source_are_held(self):
        source = _page(self.a, self.b)
        alternatives = (
            {"asof": "2026-12-04"}, {"subject": "PTA"}, {"raw_value_text": "7740"},
            {"unit": "美元/吨"}, {"source_name": "文华财经", "source_role": "cited_source"},
            {"statement": "短纤压力位在8000。"}, {"statement": "短纤压力位肯定为8000附近。"},
        )
        for changes in alternatives:
            with self.subTest(changes=changes):
                self.assertIsNone(_try(_row(**changes), source))
        self.assertIsNone(_try(_row(), _page("如果此前市场出现新的供需重大变化，" + self.a, self.b)))

    def test_named_short_term_contract_uses_independent_masthead_date(self):
        source = _page("盘面前期起伏。短期", "LH2701 合约支撑位9000 元/吨，压力位10500 元/吨。",
                       title="期货研究", publication="2026 年12 月06 日\n二\n〇\n二\n六\n年\n度")
        row = _row(subject="生猪", metric="LH2701合约压力位", raw_value_text="10500", value="10500",
                   period_text="短期", asof="2026-12-06", statement="短期LH2701合约压力位为10500元/吨。",
                   quote="压力位10500 元/吨")
        assigned = _try(row, source)
        self.assertEqual(assigned["metadata_anchors"]["contract"], "LH2701")
        self.assertEqual(assigned["metadata_anchors"]["contract_text"], "LH2701合约")
        self.assertIsNone(_try({**row, "period_text": "长期"}, source))

    def test_conflicting_close_blocks_pressure_but_not_valid_support(self):
        source = _page("天然橡胶：截至12 月07 日收盘，天然橡胶主力合约收盘价19945 元/吨，",
                       "当日涨跌幅+2.92%。压力在19800 附近，支撑在18000 附近。")
        pressure = _row(subject="天然橡胶", metric="天然橡胶压力位", raw_value_text="19800", unit=None,
                        statement="天然橡胶压力在19800附近。", quote="压力在19800 附近")
        self.assertIsNone(_try(pressure, source))
        support = {**pressure, "metric": "天然橡胶支撑位", "raw_value_text": "18000",
                   "statement": "天然橡胶支撑在18000附近。", "quote": "支撑在18000 附近"}
        self.assertEqual(_try(support, source)["fields"]["unit"], "元/吨")
