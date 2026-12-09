import unittest

from .historical_option_comparison import decision
from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_router import bind_quote_to_page
from .test_luna_digest_v2_m13 import _fact


class HistoricalOptionComparisonTests(unittest.TestCase):
    def line(self, idx, text, x, y, width=.04):
        return {"id": f"p2-ocr{idx}", "text": text, "bbox": [x, y, x + width, y + .012]}

    def fixture(self):
        specifications = [
            ("碳酸锂（LC）-市场数据与策略建议", .03, .045, .2),
            ("2026-11-20", .91, .045, .06),
            ("标的期货市场数据", .04, .104, .10),
            ("标的合约", .23, .123, .04),
            ("最新价", .32, .123, .04),
            ("标的涨跌", .4, .123, .04),
            ("涨跌幅", .49, .123, .04),
            ("LC(碳酸锂期权)", .08, .143, .11),
            ("LC2701", .23, .143, .04),
            ("91500", .32, .143, .04),
            ("500", .4, .143, .04),
            ("0.54%", .49, .143, .04),
            ("期权因子-量仓PCR", .04, .179, .10),
            ("成交量", .25, .197, .04),
            ("量变化", .34, .197, .04),
            ("持仓量", .42, .197, .04),
            ("仓变化", .5, .197, .04),
            ("LC(碳酸锂看涨期权)", .07, .218, .12),
            ("246303", .25, .218, .04),
            ("-17958", .34, .218, .04),
            ("208928", .42, .218, .04),
            ("4275", .5, .218, .04),
            ("LC(碳酸锂看跌期权)", .07, .238, .12),
            ("157983", .25, .238, .04),
            ("-4432", .34, .238, .04),
            ("103569", .42, .238, .04),
            ("5362", .5, .238, .04),
            ("（1）LC2701合约昨日收盘价91500元，相较前日收盘上涨500元，上涨0.54%，成交量330709手，较前日减少52706手，持仓量342568手，较前日减少535手", .049, .699, .85),
            ("（2）LC看涨期权，昨日成交量246303手，较前日减少17958手，持仓量208928手，较前日增加4275手。LC看跌期权，昨日成交量157983手，较前日减少4432手，持仓量103569手，较前日增加5362", .049, .715, .89),
            ("手。", .042, .731, .017),
        ]
        lines = [self.line(i, *spec) for i, spec in enumerate(specifications)]
        return {"page_number": 2, "blocks": [], "ocr": {"lines": lines}}

    def fact(self, quote, **overrides):
        return _fact(quote, **{
            "subject": "LC2701合约", "metric": "价格变化", "unit": "元",
            "value": "500", "raw_value_text": "500", "measure_type": "absolute_change",
            "statement": "LC2701合约收盘价较前日上涨500元。", "period_text": "昨日",
            "comparison_kind": "dod", "comparison_basis_text": "相较前日收盘",
            "diagnostics": ["comparison_frequency_not_explicit"], **overrides,
        })

    def prove(self, raw, source):
        original = bind_quote_to_page(raw["quote"], source)
        proof = decision(raw, original, source, {2: source})
        if proof:
            proposed = {**raw, **proof["fields"]}
            proposed.pop("diagnostics")
            actual, = project_page_extraction({"facts": [proposed]}, source, "a" * 64)["facts"]
            self.assertEqual(actual["diagnostics"], [])
            self.assertEqual(proof["evidence"]["bboxes"], actual["evidence"]["bboxes"])
            self.assertTrue(all(actual[key] == value for key, value in proposed.items()))
        return proof

    def test_futures_price_reconciles_the_contract_close_and_relative_change(self):
        source = self.fixture()
        raw = self.fact("相较前日收盘上涨500元", asof="2026-11-20")
        proven = self.prove(raw, source)
        self.assertEqual(proven["fields"]["asof"], None)
        self.assertIn("LC2701合约昨日收盘价91500元", proven["fields"]["quote"])
        self.assertEqual(proven["comparison_frequency"]["reference"], "相较前日收盘")
        version = self.fact("上涨0.54%", metric="涨跌幅", unit="%", raw_value_text="0.54%", value="0.54",
                            measure_type="relative_change", statement="LC2701合约较前日上涨0.54%。",
                            comparison_basis_text="上涨0.54%")
        self.assertEqual(self.prove(version, source)["fields"]["comparison_basis_text"], "相较前日收盘")

    def test_conflicting_date_symbol_column_or_number_is_rejected(self):
        raw = self.fact("相较前日收盘上涨500元")
        self.assertIsNone(self.prove({**raw, "asof": "2026-11-19"}, self.fixture()))
        self.assertIsNone(self.prove({**raw, "statement": "PS2701合约上涨500元。"}, self.fixture()))
        for old, new in (("500", "-500"), ("91500", "92500"), ("0.54%", "1.54%"), ("LC(碳酸锂期权)", "LC(工业硅期权)")):
            source = self.fixture()
            next(line for line in source["ocr"]["lines"] if line["text"] == old)["text"] = new
            self.assertIsNone(self.prove(raw, source))
        source = self.fixture()
        next(line for line in source["ocr"]["lines"] if line["text"] == "500")["bbox"] = [.59, .143, .64, .155]
        self.assertIsNone(self.prove(raw, source))

    def test_call_volume_cannot_land_on_the_put_row_or_a_physical_demand_metric(self):
        raw = self.fact(
            "较前日减少17958手", subject="碳酸锂看涨期权", metric="成交量变化", metric_category="demand",
            value="-17958", raw_value_text="17958", unit="手", comparison_basis_text="较前日",
            statement="碳酸锂看涨期权成交量较前日减少17958手。",
        )
        good = self.prove(raw, self.fixture())
        self.assertEqual(good["fields"]["metric_category"], "other")
        self.assertIn("LC看涨期权", good["fields"]["quote"])
        bad = {**raw, "subject": "碳酸锂看跌期权"}
        self.assertIsNone(self.prove(bad, self.fixture()))

    def test_trailing_unit_requires_the_exact_continuation_and_the_put_row(self):
        raw = self.fact(
            "较前日增加5362", subject="碳酸锂看跌期权", metric="持仓量变化", metric_category="other",
            value="5362", raw_value_text="5362", unit="手", comparison_basis_text="较前日",
            statement="碳酸锂看跌期权持仓量较前日增加5362手。",
        )
        proof = self.prove(raw, self.fixture())
        self.assertEqual(len(proof["evidence"]["block_ids"]), 2)
        self.assertTrue(proof["source_span"].endswith("5362\n手"))
        source = self.fixture()
        source["ocr"]["lines"][-1]["bbox"][0] = .30
        self.assertIsNone(self.prove(raw, source))

    def test_underlying_volume_units_are_not_inherited_from_the_pcr_grid(self):
        raw = self.fact(
            "较前日减少52706手", subject="LC2701合约", metric="成交量变化", metric_category="other",
            value="-52706", raw_value_text="52706", unit="手", comparison_basis_text="较前日",
            statement="LC2701合约成交量较前日减少52706手。",
        )
        self.assertIsNone(self.prove(raw, self.fixture()))
