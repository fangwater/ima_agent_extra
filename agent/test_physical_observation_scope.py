from copy import deepcopy
import unittest

import pymupdf

from agent.luna_digest_v2_router import bind_quote_to_page
from agent.paths import ROOT, local_path, read_json
from agent.physical_observation_scope import analyze
from agent.prepare_physical_observation_previews import replay
from agent.price_read_protection import UNPROVEN


class PhysicalObservationScopeTest(unittest.TestCase):
    def source(self, quote, *, statement=None, heading="玻璃日报", source=None, table=False, **fields):
        with pymupdf.open() as doc:
            native = doc.new_page()
            native.insert_text((72, 70), heading, fontname="china-s")
            native.insert_text((72, 160), source or quote, fontname="china-s")
            w,h = native.rect.width,native.rect.height
            blocks = [
                {"id":f"p1-b{i}","text":block[4],
                 "bbox":[block[0]/w,block[1]/h,block[2]/w,block[3]/h]}
                for i,block in enumerate(native.get_text("blocks"))
            ]
            page = {"page_number":1,"blocks":blocks}
            if table:
                page["tables"] = [{"bbox":blocks[-1]["bbox"]}]
            row = {
                "page_number":1,"kind":"viewpoint","review_status":"needs_code_repair",
                "diagnostics":[UNPROVEN],"topic_slot":"inventory","stance_type":"fundamental_driver",
                "assertion_role":"monitoring","attribution_kind":"author","strategy_action":"none",
                "target_product":"玻璃","subject":"玻璃库存","metric_direction":"tight_or_draw",
                "price_direction":"up","price_implication":"bullish","price_level":"unknown",
                "quote":quote,"statement":statement or quote,"evidence":bind_quote_to_page(quote,page),
                **fields,
            }
            original = deepcopy(row)
            result = analyze(row,page,native,["玻璃"],cover_page=page,cover=native)
            self.assertEqual(row, original)
            return result

    def test_typed_stock_decline_is_separate_from_archived_price_direction(self):
        status, proof = self.source("玻璃库存本周环比小幅下降3万吨至120万吨。",
                                    statement="玻璃库存本周环比小幅减少3万吨至120万吨。")
        self.assertEqual(status,"physical_observation_pending_review")
        observed = proof["source"]["inventory"]
        self.assertEqual((observed["direction"],observed["change"],observed["level"]),
                         ("down","3万吨","120万吨"))
        self.assertEqual(proof["title_anchors"][0]["quote"],"玻璃日报")
        self.assertFalse(proof["admission"])

    def test_scope_does_not_absorb_opposite_scope_conditions_forecasts_and_prices(self):
        quote = "玻璃库存本周环比小幅下降3万吨至120万吨。"
        cases = (
            {"statement":quote.replace("3万","4万")},
            {"statement":quote.replace("本周","上周")},
            {"statement":quote.replace("下降","上升")},
            {"heading":"纯碱日报"},
            {"source":"研究机构表示，"+quote},
            {"source":quote+"因此玻璃价格获支撑。"},
            {"source":quote+"仍可逢低买入。"},
            {"source":quote+"纯碱库存明显下降。"},
            {"table":True},
        )
        for fields in cases:
            with self.subTest(fields=fields):
                self.assertIsNone(self.source(quote,**fields)[1])
        for source in (
            "预计玻璃库存继续下降。",
            "若开工下降，玻璃库存仍在下降。",
            "玻璃库存下降，玻璃盘面上涨。",
            "玻璃库存下降，玻璃仓单增加。",
            "机构观点为玻璃库存下降。",
        ):
            with self.subTest(source=source):
                self.assertIsNone(self.source(source)[1])

    def test_archived_pure_looking_prose_keeps_competing_price_scope_pending(self):
        directory = ROOT / "data/agent_improvements/historical-physical-observation-2025-20261209"
        if not (directory / "screening.json").is_file():
            self.skipTest("Read-only archive census unavailable")
        audit = read_json(directory / "screening.json")
        self.assertEqual(audit["publication"],"preview_only")
        for candidate in audit["physical_checks"]:
            preview = read_json(local_path(candidate["preview"]))
            self.assertEqual(replay(preview),preview)
            if preview["proof"]:
                self.assertTrue(preview["extraction_receipt"]["receipt_file_sha256"])
            else:
                self.assertEqual(preview["original_item"]["review_status"],"needs_code_repair")
        rejected = [read_json(local_path(c["preview"])) for c in audit["physical_checks"]
                    if c["target_product"]=="螺纹钢" and c["proof_status"]!="physical_observation_pending_review"]
        self.assertTrue(any("偏多" in p["original_item"]["evidence"]["matched_text"] for p in rejected))
