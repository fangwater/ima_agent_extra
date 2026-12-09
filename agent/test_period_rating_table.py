from copy import deepcopy
from types import SimpleNamespace
import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .period_rating_table import decision


def fixture():
    labels = ["品种","短期","中期","日内","观点参考"]
    cells = [labels, ["焦煤2601","震荡","震荡","上涨","震荡思路"], ["焦炭2601","震荡","震荡","下跌","震荡思路"]]
    native = SimpleNamespace(
        rows=[SimpleNamespace(cells=[(20+80*c,100+40*r,100+80*c,140+40*r) for c in range(5)])
              for r in range(3)], extract=lambda:cells)
    source = SimpleNamespace(number=0, rect=SimpleNamespace(width=600,height=800),
                             find_tables=lambda:SimpleNamespace(tables=[native]))
    page = {"page_number":1,"tables":[{"rows":cells}],"blocks":[
        {"id":"p1-b4","text":"宝城期货煤焦早报（2025 年10 月23 日）","bbox":[.24,.086,.77,.105]},
        {"id":"p1-b16","text":"品种：焦煤（JM）","bbox":[.095,.556,.32,.574]},
        {"id":"p1-b17","text":"日内观点：上涨  中期观点：震荡","bbox":[.095,.602,.45,.616]},
    ]}
    row = {"page_number":1,"diagnostics":["historical_price_recap_not_view"], "target_product":"焦煤",
           "subject":"焦煤日内走势","attribution_kind":"author","attribution_name":"宝城期货","stance_type":"price_outlook",
           "assertion_role":"forecast_or_view","topic_slot":"price","price_direction":"up","price_implication":"bullish",
           "direction":"up","metric_direction":"up","price_level":"unknown","conviction":"moderate","driver_tags":[],
           "horizon_text":"日内","horizon_bucket":"daily","quote":"日内观点：上涨","statement":"焦煤日内看涨。"}
    return row,page,source,cells


class PeriodRatingTests(unittest.TestCase):
    def test_native_period_and_contract_row_agree_with_local_product_heading(self):
        row,page,source,table=fixture()
        evidence=bind_quote_to_page(row["quote"],page)
        def run():
            return decision(row,evidence,page,{1:page},source)
        proof=run()
        self.assertEqual([c["text"] for c in proof["table_cells"]],["日内","焦煤2601","上涨"])
        self.assertEqual(proof["fields"],{"conviction":"unknown"})
        table[1][2],table[1][3]=table[1][3],table[1][2]
        self.assertIsNone(run())

    def test_competing_product_and_unsupported_time_are_not_inherited(self):
        row,page,source,table=fixture()
        evidence=bind_quote_to_page(row["quote"],page)
        for patch in ({"target_product":"焦炭"},{"horizon_text":"中期","horizon_bucket":"medium_term"},{"attribution_name":"其他期货"}):
            self.assertIsNone(decision({**row,**patch},evidence,page,{1:page},source))
        table.append(deepcopy(table[1]))
        self.assertIsNone(decision(row,evidence,page,{1:page},source))
