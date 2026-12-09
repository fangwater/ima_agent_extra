import unittest

import pymupdf

from . import named_option_volatility_state, option_volatility_state as rule
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .paths import ROOT, local_path, read_json


class VolatilityStateTest(unittest.TestCase):
    def test_named_state_carries_only_its_own_products_reference(self):
        source = {"product": "橡胶", "symbol": "RU", "printed_benchmark_ratio": "0.2476", "narrative_side": "上"}
        row = {"kind": "observed", "metric": "天然橡胶期权隐含波动率水平", "subject": "天然橡胶期权",
               "measure_type": "qualitative_state", "unit": None, "value": "0.2476", "raw_value_text": "0.2476",
               "quote": "RU(橡胶期权)隐含波动率维持在均值0.2476上方水平波动",
               "statement": "RU期权隐含波动率在均值0.2476上方波动。"}
        self.assertTrue(named_option_volatility_state.candidate(row))
        self.assertTrue(named_option_volatility_state._agrees(row, source))
        for changes in ({"subject": "合成橡胶"}, {"metric": "BR期权隐含波动率水平"},
                        {"statement": row["statement"].replace("RU", "BR")},
                        {"subject": "天然橡胶", "statement": row["statement"].removeprefix("RU期权")}):
            with self.subTest(changes=changes):
                self.assertFalse(named_option_volatility_state._agrees({**row, **changes}, source))
        for changes in ({"metric": "天然橡胶期权隐含波动率均值"}, {"metric": "加权隐含波动率"},
                        {"quote": "实际隐含波动率0.2417，" + row["quote"]}, {"value": "0.2417"},
                        {"raw_value_text": "0.2417"}, {"measure_type": "relative_change"}, {"kind": "estimate"}):
            with self.subTest(changes=changes):
                self.assertFalse(named_option_volatility_state.candidate({**row, **changes}))

    def test_unbound_state_does_not_enter_single_pass_admission(self):
        raw = {"kind": "observed", "metric": "隐含波动率相对均值", "measure_type": "level",
               "value": "0.5692", "unit": None, "quote": "隐含波动率维持在均值0.5692上方水平波动",
               "review_status": "ready_for_review", "diagnostics": []}
        annual = {**raw, "metric": "年平均隐含波动率"}
        reviewed = {**raw, "review_status": "verified"}
        held, annual_after, reviewed_after = rule.hold_unproved([raw, annual, reviewed])
        self.assertEqual(held["diagnostics"], [rule.UNPROVED])
        self.assertEqual(held["review_status"], "needs_code_repair")
        self.assertEqual(held["value"], raw["value"])
        self.assertEqual([annual_after, reviewed_after], [annual, reviewed])

    def test_november_benchmark_recovery_keeps_printed_contradiction(self):
        folder = ROOT / "data/agent_improvements/historical-option-volatility-state-v1-20261209"
        if not (folder / "manifest.json").is_file():
            self.skipTest("Requires the frozen November lithium carbonate report")
        iid = "v2-fact-2-c7016ed963c3c0f2"
        entry = next(r for r in read_json(folder / "manifest.json")["runs"] if iid in r["fact_ids"])
        meta = read_json(local_path(entry["bundle_path"]))["revision_projection"]
        path = local_path(meta["parent_bundle"])
        parent = read_json(path)
        row = next(f for f in parent["facts"] if f["item_id"] == iid)
        _, route, _ = _archived_route(path, parent)
        page = build_pages_from_route(route)[0][row["page_number"]]
        ref = meta["prepared_ref"]
        with pymupdf.open(local_path(parent["pdf_path"])) as document:
            physical = document[row["page_number"] - 1]
            def prove(record, reference=ref):
                return rule.proof(record, page, physical, parent["pdf_sha256"], reference)
            proof = prove(row)
            self.assertEqual(proof, meta["proofs"][iid]["source_proof"])
            self.assertIsNone(proof["fields"]["value"])
            self.assertEqual(proof["fields"]["comparison_basis_text"], "均值0.5692")
            self.assertEqual(proof["source_diagnostics"], [rule.PRICE_COMPARISON, rule.TIME_SCOPE])
            self.assertIsNone(prove(row, None))
            for changes in ({"subject": "沪铜期权"}, {"metric": "年平均隐含波动率"},
                            {"comparison_basis_text": "去年同期"}, {"value": "0.5190"},
                            {"statement": row["statement"].replace("上方", "下方")}):
                with self.subTest(changes=changes):
                    self.assertIsNone(prove({**row, **changes}))
