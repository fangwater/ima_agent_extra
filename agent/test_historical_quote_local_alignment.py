import unittest

from .historical_quote_local_alignment import LocalAlignmentIndex


def _sentence(text, page=1):
    return {"text": text, "page_number": page, "source_unit": ["b0"],
            "layer": "native_pdf", "source": "test", "bboxes": [[.1, .2, .8, .3]]}


class HistoricalLocalAlignmentTest(unittest.TestCase):
    def test_coordinates_and_other_edition_remain_distinct(self):
        line = "当前欧洲天然气库存水平较过去五年均值低17%。"
        query = {"quote": line[:-1], "subject": "欧洲天然气库存"}
        result = LocalAlignmentIndex([_sentence(line), _sentence(line, 2)]).locate(query, [1])
        self.assertEqual(result["outcome"], "multiple_local_candidates")
        self.assertEqual([r["active_edition"] for r in result["candidates"]], [True, False])

    def test_amount_and_unit_conflicts_are_not_semantic_support(self):
        query = {"quote": "全国浮法玻璃样本库存为6896.2万吨", "subject": "玻璃"}
        result = LocalAlignmentIndex([_sentence("全国浮法玻璃样本库存为6886.2万吨。")]).locate(query, [1])
        self.assertEqual(result["outcome"], "amount_conflict")
        changed = LocalAlignmentIndex([_sentence("全国浮法玻璃样本库存为6896.2吨。")]).locate(query, [1])
        self.assertEqual(changed["outcome"], "unit_conflict")

    def test_missing_condition_and_literal_excerpt_are_different(self):
        source = "若补库恢复，预计铁矿主力价格上涨。"
        index = LocalAlignmentIndex([_sentence(source)])
        result = index.locate({"quote": "预计铁矿主力价格上涨", "subject": "铁矿"}, [1])
        self.assertEqual(result["outcome"], "literal_in_context")
        self.assertEqual(result["candidates"][0]["text"], source)
        result = index.locate({"quote": "铁矿主力价格可能上涨", "subject": "铁矿"}, [1])
        self.assertEqual(result["outcome"], "qualifier_conflict")
