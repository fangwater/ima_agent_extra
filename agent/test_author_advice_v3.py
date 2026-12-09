from __future__ import annotations

import json
from pathlib import Path
import unittest

from agent.author_advice_v3 import VERSION, explicit_author_advice_v3
from agent.luna_digest_v2_labels import enrich_view_labels
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.view_usage import explicit_wording


ROOT = Path(__file__).resolve().parents[1]
CASES = (
    ("d51a35579850320c3e56a42b779fc52c20d24f86420065a3ed5ce2225c30db36", "v2-view-12-89e6b2199d5271cb"),
    ("ad4117510ab93725fef5038e920c4f596e23899e7d602054f92d98e208f99320", "v2-view-12-c186c037b033801a"),
    ("a34a25b7e58378ce3efa0d80cc40f08b9a36477ea2c7a6d3e6d6bb436e80bd95", "v2-view-13-1d71efba77d30ad6"),
    ("1392e0841e4fc5fbb7848e32267ede1bcfc20c533e4463d0e6c098ce2ebf6e7c", "v2-view-8-311a5ff9b602de73"),
)


def cached(sha: str, item_id: str) -> dict:
    paths = list((ROOT / "data/digest_v2").glob(f"*/{sha}/bundle.json"))
    if not paths:
        raise unittest.SkipTest(f"Historical bundle missing: {sha}")
    return next(v for v in json.loads(paths[0].read_text())["views"] if v["item_id"] == item_id)


class AuthorAdviceV3Test(unittest.TestCase):
    def test_real_copper_advice_and_normal_label_route(self):
        self.assertEqual(VERSION, "explicit-author-advice-v3")
        for sha, item_id in CASES:
            with self.subTest(item_id=item_id):
                view = cached(sha, item_id)
                self.assertEqual(explicit_author_advice_v3(view), "wait_and_see")
                self.assertEqual(explicit_wording(view)[1], "wait_and_see")
                self.assertEqual(explicit_wording({**view, "old_action": "hold"})[1], "hold")

    def test_scope_source_and_advice_counterexamples(self):
        view = cached(*CASES[0])
        evidence = view["evidence"]
        changes = (
            {"attribution_kind": "cited_source"},
            {"condition_text": "若基本面转弱"},
            {"quote": "若铜价反弹，" + view["quote"]},
            {"quote": "据机构称，" + view["quote"]},
            {"quote": view["quote"].replace("策略上建议观望", "策略上或建议观望")},
            {"quote": view["quote"].replace("策略上建议观望", "企业策略上建议观望")},
            {"quote": view["quote"].replace("策略上建议观望", "期权策略上建议观望")},
            {"quote": view["quote"].replace("策略上建议观望", "建议做多，策略上建议观望")},
            {"quote": view["quote"].replace("策略上建议观望", "铜价观望，策略上建议观望")},
            {"statement": view["statement"].replace("建议观望", "建议做空")},
            {"target_product": "铝"},
            {"contract": "CU2608"},
            {"long_leg": "CU2608"},
            {"review_status": "needs_code_repair"},
            {"evidence": {**evidence, "source_kind": "ocr_line"}},
            {"evidence": {**evidence, "matched_text": view["quote"] * 2}},
        )
        for change in changes:
            with self.subTest(change=change):
                self.assertIsNone(explicit_author_advice_v3({**view, **change}))

    def test_cross_product_and_prior_action(self):
        view = cached(*CASES[0])
        quote = view["quote"].replace("铜价造成抑制", "铝价造成抑制")
        self.assertIsNone(explicit_author_advice_v3({**view, "quote": quote,
            "evidence": {**view["evidence"], "matched_text": quote}}))
        self.assertEqual(explicit_wording({**view, "old_action": "hold"})[1], "hold")

    def test_zero_call_replay_and_normal_enrichment(self):
        for sha, item_id in CASES:
            with self.subTest(item_id=item_id):
                bundle = list((ROOT / "data/digest_v2").glob(f"*/{sha}/bundle.json"))[0]
                replay = reproject_bundle_dir(bundle.parent)
                view = next(v for v in replay["views"] if v["item_id"] == item_id)
                self.assertEqual(enrich_view_labels(view)["strategy_action"], "wait_and_see")


if __name__ == "__main__":
    unittest.main()
