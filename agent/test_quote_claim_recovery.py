import unittest

from .luna_digest_v2_router import bind_quote_to_page
from .quote_claim_recovery import recover, recover_proof


def unit(text, id="p7-b1", bbox=(.1, .2, .8, .22)):
    return {"id": id, "text": text, "bbox": bbox}


class QuoteClaimRecoveryTests(unittest.TestCase):
    def test_escaped_wind_power_price_wrap(self):
        source = "陆上风电含塔筒、不含塔筒中标均价分别约为2213.4 元/kW、\n1557.9 元/kW"
        page = {"page_number": 7, "blocks": [unit(f"根据样本，{source}，较10月分别上涨约19%。")]}
        row = {"page_number": 7, "quote": source.replace("\n", r"\n"), "statement": "原结论"}
        self.assertEqual(recover(row, page, "facts"), {"quote": source})
        self.assertEqual(recover_proof(row, page, "facts")["evidence"], bind_quote_to_page(source, page))
        self.assertEqual(row["statement"], "原结论")
        self.assertEqual(recover(row, {"page_number": 8, "blocks": page["blocks"]}, "facts"), {})

    def test_escaped_wrap_requires_corresponding_source_break(self):
        quote = r"库存继续\n去化至120万吨"
        for source in ("库存继续去化至120万吨", "库存继续去化至\n120万吨", "库存继续\n增至120万吨"):
            with self.subTest(source=source):
                self.assertEqual(recover({"quote": quote}, {"page_number": 7, "blocks": [unit(source)]}, "facts"), {})

    def test_exact_ocr_line_wrap(self):
        first = "在那之前，盘面大概率维持「联盟托底有支"
        second = "撑、货量跟不上就承压」的震荡回吐结构。"
        ocr = {"lines": [
            unit(first, id="p7-ocr1", bbox=(.1, .2, .8, .22)),
            unit(second, id="p7-ocr2", bbox=(.1, .23, .8, .25)),
        ]}
        page = {"page_number": 7, "ocr": ocr}
        self.assertEqual(recover({"quote": first + r"\n" + second}, page, "views"), {"quote": first + "\n" + second})

    def test_prose_separator_and_punctuation_width(self):
        source = "建筑钢材库存总量为354.47万吨，较上周环比减少4.39万吨。"
        quote = source.replace("，", "；")
        page = {"page_number": 7, "blocks": [unit(source)]}
        self.assertEqual(recover({"quote": quote}, page, "facts"), {"quote": source})
        source = "焦炭1-5月差+174元/吨(+25)。"
        page["blocks"] = [unit(source)]
        self.assertEqual(recover({"quote": source.replace("(", "（").replace(")", "）")}, page, "facts"), {"quote": source})

    def test_sign_numeric_unit_and_qualifier_are_preserved(self):
        cases = (
            (r"库存环比\n下降3.5万吨", "库存环比\n下降33.5万吨"),
            (r"库存继续\n下降", "预计库存继续\n下降"),
            (r"支持追涨\n交易操作", "不支持追涨\n交易操作"),
            (r"库存环比\n变化+3.5万吨", "库存环比\n变化-3.5万吨"),
            (r"库存环比\n降至3", "库存环比\n降至3,500吨"),
            (r"库存环比\n降至3", "库存环比\n降至3.5万吨"),
            (r"库存环比\n降至3.5万吨", "库存环比\n降至3.5吨"),
            (r"库存环比\n降至3.5万吨", "库存环比\n可能降至3.5万吨"),
            ("库存环比降至３；５万吨", "库存环比降至3,5万吨"),
        )
        for quote, source in cases:
            with self.subTest(quote=quote, source=source):
                self.assertEqual(recover({"quote": quote}, {"page_number": 7, "blocks": [unit(source)]}, "facts"), {})

    def test_reject_same_text_at_two_locations(self):
        source = "库存环比\n下降3.5万吨"
        quote = source.replace("\n", r"\n")
        for blocks in ([unit(source), unit(source, "p7-b2")], [unit(f"{source}。{source}")]):
            with self.subTest(blocks=blocks):
                self.assertEqual(recover({"quote": quote}, {"page_number": 7, "blocks": blocks}, "facts"), {})

    def test_reject_cross_column_join(self):
        blocks = [unit("库存环比", "p7-b1", (.1, .2, .2, .22)), unit("下降3.5万吨", "p7-b2", (.5, .2, .8, .22))]
        quote = r"库存环比\n下降3.5万吨"
        self.assertEqual(recover({"quote": quote}, {"page_number": 7, "blocks": blocks}, "facts"), {})

    def test_original_native_order_restores_exact_same_column_wrap(self):
        import pymupdf

        from .prepare import _bbox
        from .quote_claim_recovery import recover_native_page

        first = "需求沿海与内陆分"
        second = "化，后续连续降温将推动电煤消耗回升；"
        with pymupdf.open() as doc:
            src = doc.new_page()
            src.insert_text((50, 100), "综上，" + first, fontname="china-s", fontsize=10)
            src.insert_text((50, 117), second, fontname="china-s", fontsize=10)
            src.insert_text((350, 117), "动力煤震荡偏强", fontname="china-s", fontsize=10, rotate=90)
            blocks = [unit(b[4], f"p1-b{i}", _bbox(b[:4], src)) for i, b in enumerate(src.get_text("blocks"))]
            self.assertEqual(len(blocks), 3)
            interloper = {**blocks[2], "bbox": (.084, .122, .33, .136)}
            page = {"page_number": 1, "blocks": [blocks[0], interloper, blocks[1]]}
            row = {"page_number": 1, "quote": first + second}
            self.assertIsNone(bind_quote_to_page(row["quote"], page))
            ordered, proof = recover_native_page(row, page, "views", src)
            self.assertEqual(proof["quote"], first + "\n" + second)
            self.assertEqual(bind_quote_to_page(proof["quote"], ordered)["block_ids"], ["p1-b0", "p1-b1"])
            self.assertEqual(page["blocks"][1]["id"], "p1-b2")
            self.assertIsNone(recover_native_page({"quote": first + second.replace("回升", "下跌")}, page, "views", src))
            changed = {**page, "blocks": [blocks[0], blocks[2], {**blocks[1], "bbox": (.1, .4, .3, .5)}]}
            self.assertIsNone(recover_native_page(row, changed, "views", src))
