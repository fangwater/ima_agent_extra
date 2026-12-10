import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import native_balance_prose_v2 as balance, native_driver_coverage as coverage
from . import native_driver_coverage_review as review, view_projection_policy as policy
from .native_coverage_byline import _credential
from .luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
from .luna_digest_v2_runner import run_document_v2
from .paths import ROOT, read_json, write_json
from .price_read_protection import price_evidence_hold

DIGEST = "1abea4367b2ac0e3141bb1c789a15590cdaa640f5a71672e19f3ad641e2f82ac"
ARCHIVE = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / DIGEST


class CoverageTests(unittest.TestCase):
    def test_competing_market_and_observed_move(self):
        fields = {"strategy_action": "none", "topic_slot": "price", "price_implication": "bullish"}
        row = {"target_product": "大豆", "statement": "库存去化，油脂价格有望抬升。"}
        proof = {"semantics": {"kind": "direction", "needs_scope": True, "modal": "有望"}}
        self.assertTrue(coverage.scope_issue(row, {**fields, "quote": "大豆菜籽到港缺口仍存，库存去化，价格有望抬升。"}, proof))
        proof = {"semantics": {"kind": "direction", "sentence": "短期盘面有所回调，主要因为需求停滞。"}}
        self.assertTrue(coverage.scope_issue({"target_product": "尿素"}, {**fields, "quote": proof["semantics"]["sentence"]}, proof))
        self.assertIsNone(coverage.scope_issue({"target_product": "白银"}, {**fields, "quote": "宏观环境总体仍有利于支撑白银价格。"}, {}))
        fields.update(topic_slot="basis_spread", price_implication="unknown")
        self.assertTrue(coverage.scope_issue({"target_product":"豆油"}, {**fields, "quote":"基差走强，支撑豆油跟涨。"}, {}))
        self.assertTrue(coverage.scope_issue(row, {**fields, "quote": "多PTA空PF对冲"}, {}))
        self.assertTrue(coverage.scope_issue({**row, "attribution_kind": "author"}, {
            **fields, "quote": "尽管该消息未经证实，但是分析人士指出，冲突结束可能会增加出口量。"}, {}))
        self.assertTrue(coverage.scope_issue(row, {**fields, "quote": "整体成本偏低，预计磨底时间较长。"}, {}))

    def test_metric_state_requires_matching_owners_and_predicates(self):
        self.assertTrue(balance._agrees(balance._states("乙二醇供需维持紧平衡格局"), balance._states("乙二醇供需紧平衡")))
        states = balance._states("纯碱供大于求，库存偏高")
        self.assertEqual(json.loads(json.dumps(states)), states)
        self.assertFalse(balance._agrees(balance._states("供应偏高，库存偏低"), balance._states("供应偏高，库存偏高")))
        self.assertTrue(balance._unsupported_levels("预计后市仍维持高位"))
        self.assertFalse(balance._unsupported_levels("库存维持高位"))

    def test_credentials_do_not_cross_columns(self):
        def line(t, x, y):
            return {"text": t, "bbox": [x, y, x + .07, y + .012]}
        role = line("作者：", .08, .12)
        signer = line("俞杨烽", .19, .12)
        rows = [line("从业资格证号：", .08, .14), line("F3081543", .19, .14),
                line("投资咨询证号：", .60, .16), line("Z0015361", .71, .16)]
        self.assertFalse(_credential(rows, role, signer))
        rows[-2:] = [line("投资咨询证号：", .08, .16), line("Z0015361", .19, .16)]
        self.assertTrue(_credential(rows, role, signer))

    @unittest.skipUnless((ARCHIVE / "bundle.json").exists(), "Archived iron ore report required")
    def test_original_first_extraction_changes_only_with_new_policy(self):
        record = read_json(ARCHIVE / "bundle.json")
        pages, _ = build_pages_from_route(read_json(ARCHIVE / "route.json"))
        response = read_json(ARCHIVE / "stages/text-views-chunk-0/receipt.json")["response"]
        prepared = {"sha256": DIGEST, "pdf_path": record["pdf_path"], "page_count": record["page_count"],
                    "pages": [pages.get(n, {"page_number": n, "text": "", "blocks": []})
                              for n in range(1, record["page_count"] + 1)]}
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            for version in (policy.NATIVE_RELATIONS_VERSION, policy.NATIVE_FAMILIES_VERSION, policy.NATIVE_COVERAGE_VERSION, policy.NATIVE_DRIVER_VERSION):
                folder = Path(tmp) / ("fresh" if version == policy.NATIVE_RELATIONS_VERSION else version.rsplit(".", 1)[-1])
                if version != policy.NATIVE_RELATIONS_VERSION:
                    marker = read_json(Path(tmp) / "fresh/view_repair_version.json")
                    write_json(folder / "view_repair_version.json", {**marker, policy.VERSION_KEY: version})
                result = run_document_v2(record["pdf_path"], folder, prepared=prepared, expected_sha256=DIGEST,
                                         text_only=True, views_only=True, report_products=["铁矿石"], run_review=False,
                                         enable_recall_probe=False, enable_view_patch=False,
                                         transport=lambda *args, **kwargs: (deepcopy(response), {}))
                item, = (v for v in result["views"] if v["item_id"] == "v2-view-1-960f28e0bbf27aff")
                self.assertEqual(result[policy.VERSION_KEY], version)
                self.assertIn(item, reproject_bundle_dir(folder)["views"])
                if version == policy.NATIVE_DRIVER_VERSION:
                    self.assertFalse(coverage.original.has_receipt(item))
                    continue
                self.assertEqual((item["metric_direction"], item["price_direction"], item["review_status"]),
                                 ("down", None, "review_required"))
                self.assertEqual(price_evidence_hold(item), "no_price_evidence")
                self.assertEqual(item["attribution_name"], "纪晓云")
                sources, contexts, _ = review.ordinary_review_inputs([item], record["pdf_path"], DIGEST, folder)
                self.assertEqual(sources[item["item_id"]]["byline"]["rule"], "credentialed_split_cover_author")
                self.assertTrue(contexts)
                with self.assertRaises(ValueError):
                    review.review_source(item, {}, DIGEST)
