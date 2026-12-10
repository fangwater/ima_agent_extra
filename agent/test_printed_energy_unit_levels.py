import unittest

from . import printed_energy_unit_levels as rule
from .historical_percentage_change import text


class PrintedEnergyUnitLevelTests(unittest.TestCase):
    def test_only_the_duplicated_printed_unit_is_removed(self):
        literal = "我国动力和储能电池合计产量为245.1GWh"
        row = {"metric": "合计产量", "value": "245.1", "unit": "GWh", "raw_value_text": "245.1GWh"}
        source, scalar = rule._qualify(row, literal, literal, "10月,")
        self.assertEqual((source["label"], scalar), ("产量", "245.1"))
        for invalid in ("预计" + literal, literal.replace("GWh", "GW"), literal + "左右",
                        literal.replace("245.1", "245.10"), literal.replace("产量", "装车量")):
            with self.subTest(invalid=invalid):
                self.assertIsNone(rule._qualify(row, invalid, literal, "10月,"))

    def test_monthly_attribution_does_not_cover_the_cumulative_rows(self):
        heading = "中国汽车动力电池产业创新联盟发布2026年10月动力电池月度信息"
        scope = ",装车量方面:10月,国内动力电池装车量99.4GWh。其中"
        literal = "磷酸铁锂电池装车量86.3GWh"
        row = {"unit": "GWh", "source_role": "data_producer", "source_name": rule._BATTERY_SOURCE,
               "subject": "磷酸铁锂电池装车量", "period_text": "2026年10月"}
        self.assertEqual(rule._battery_scope(row, text(heading + scope + literal), literal), heading)
        for invalid in (heading + scope + "1-10月," + literal, heading + scope.replace("10月", "9月") + literal,
                        heading.replace("发布", "估计") + scope + literal):
            with self.subTest(invalid=invalid):
                self.assertIsNone(rule._battery_scope(row, text(invalid), literal))
