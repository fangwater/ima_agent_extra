"""Regression checks for the assessed object, scope, period and source protocol."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import native_driver_relations as relations, native_metric_relations_v4 as metric
from . import native_terminal_outlooks_v4 as terminal, view_projection_policy as policy
from .historical_review_packets import _separate_native_family_requests
from .luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
from .luna_digest_v2_runner import run_document_v2
from .native_driver_coverage_review import ordinary_review_inputs, review_source
from .native_driver_projection import REASON, has_receipt
from .native_price_relations_v4 import _scope
from .paths import ROOT, read_json, write_json
from .price_read_protection import price_evidence_hold

DIGEST = "157f540060bb44893d41f3acfc75a4ba1ab296af3a752b3cdeee6bf29d936a0e"
ARCHIVE = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / DIGEST


def reading(target, topic, quote, summary=None):
    row = {
        "target_product": target,
        "attribution_kind": "author",
        "assertion_role": "forecast_or_view",
        "topic_slot": topic,
        "statement": summary or quote,
    }
    return metric._reading(row, quote)


class MetricRelationTests(unittest.TestCase):
    def test_relative_and_physical_objects(self):
        fee = reading(
            "瓶片",
            "cost_profit",
            "投资建议：供需驱动偏弱，瓶片加工费低位震荡。",
            "瓶片供需驱动偏弱，加工费低位震荡。",
        )
        self.assertEqual((fee["family"], fee["motion"], fee["explicit"]), ("processing_fee", "range", True))
        fee = reading(
            "短纤",
            "cost_profit",
            "短纤：纺织服装需求不及预期，开工高位下短纤加工费压缩",
            "纺织服装需求不及预期，短纤高开工下加工费受到压缩。",
        )
        self.assertEqual((fee["object"], fee["motion"]), ("加工费", "down"))
        self.assertEqual(reading("豆油", "basis_spread", "豆油基差或将继续走弱。")["motion"], "down")
        self.assertEqual(reading("豆粕", "basis_spread", "豆粕现货贴水收窄。")["motion"], "unknown")
        self.assertEqual(reading("玻璃", "inventory", "玻璃去库速度放缓。")["family"], "draw_pace")
        self.assertEqual(reading("玻璃", "inventory", "玻璃去库空间有限。")["motion"], "unknown")
        self.assertEqual(metric._assessment("需求负增长")[0][-1], "unknown")

    def test_mixed_market_or_external_owner(self):
        for target, topic, source in [
            ("镍", "supply", "中期需关注产能释放及外部环境不确定性对镍价形成承压。"),
            ("镍", "supply", "预计2025H1精炼镍过剩压力或限制镍价上方空间。"),
            ("豆粕", "basis_spread", "随着巨量巴西豆到港，豆粕现货及基差仍将承压。"),
            ("铜", "inventory", "铜精矿库存或将增加。"),
            ("豆油", "supply", "二季度国内豆系的供应压力非常庞大，豆油去库能力有限。"),
            ("瓶片", "cost_profit", "瓶片加工费低位震荡，绝对价格主要跟随成本。"),
            ("铁矿石", "supply", "基本面使铁矿短期跌至90美元以下的驱动不足，但中长期供应转向宽松。"),
        ]:
            with self.subTest(source=source):
                self.assertIsNone(reading(target, topic, source))
        self.assertIsNone(_scope("国内白糖价格受到成本支撑，但是供需宽松，白糖期价的反弹空间受限。", "白糖"))

    def test_volatility_keeps_role_and_period_is_local(self):
        self.assertEqual(reading("鸡蛋", "risk", "短期波动风险或将加剧。")["role"], "risk_factor")
        self.assertEqual(reading("鸡蛋", "risk", "关注波动率。")["role"], "monitoring")
        for text in ("短期价格承压下跌，波动风险或将加剧。", "价格若突破前高，波动风险将加剧。"):
            self.assertIsNone(reading("鸡蛋", "risk", text))
        self.assertEqual(metric._period({}, "RU1-5月差重心或维持平水波动", "月差"), (True, None))
        self.assertEqual(metric._period({}, "短期扰动不改过剩环境", "过剩"), (True, None))
        self.assertEqual(metric._period({}, "短期瓶片加工费有望下降", "加工费"), (True, "短期"))
        self.assertEqual(metric._period({}, "3至4月瓶片加工费走低", "加工费"), (True, "3至4月"))
        row = reading("瓶片", "cost_profit", "短期瓶片加工费有望下降。")
        self.assertEqual(metric._local_conviction(row), "hedged")

    def test_terminal_assessment_needs_market_and_forecast_scope(self):
        v = terminal._parse("不锈钢需求表现平平，价格以震荡整理为主。", "不锈钢")
        self.assertEqual((v["direction"], v["forward"]), ("range", True))
        self.assertFalse(terminal._parse("当前供应偏紧，镍价偏强运行。", "镍")["forward"])
        for text in (
            "镍加工费低位震荡。",
            "需求走弱，若供应恢复则镍价偏弱运行。",
            "国内铜价下跌，短期镍价宽幅震荡。",
            "供应下降，但预计镍价可能反弹或下跌。",
        ):
            self.assertIsNone(terminal._parse(text, "镍"))

    def test_v4_keeps_old_request_dependencies_and_batches(self):
        old = {
            "code_repairs": [
                {
                    "source": {
                        "rule": "native-physical-clauses-v3",
                        "projection_version": relations.families.VERSION,
                    }
                }
            ]
        }
        new = {
            "code_repairs": [{"source": {"rule": metric.VERSION, "projection_version": relations.VERSION}}]
        }
        self.assertEqual(relations.review_dependencies([old]), relations.families.review_dependencies([old]))
        self.assertTrue(
            {
                "native_metric_relations_v4",
                "native_driver_families",
                "native_product_digest_rows_v4",
                "native_author_layouts_v4",
            }
            <= set(relations.review_dependencies([new]))
        )
        records = [("run", "facts", "f"), ("run", "views", "v3"), ("run", "views", "v4")]
        archive = {
            ("facts", "f"): {},
            ("views", "v3"): {**old, "review_reason": REASON},
            ("views", "v4"): {**new, "review_reason": REASON},
        }
        self.assertEqual(_separate_native_family_requests(records, archive), (records[:2], records[2:]))
        self.assertEqual(
            _separate_native_family_requests(records[:2], archive), ([records[0]], [records[1]])
        )

    @unittest.skipUnless((ARCHIVE / "bundle.json").is_file(), "Original white sugar report required")
    def test_fresh_report_and_pinned_v3_replay_from_original_response(self):
        bundle = read_json(ARCHIVE / "bundle.json")
        pages, _ = build_pages_from_route(read_json(ARCHIVE / "route.json"))
        response = read_json(ARCHIVE / "stages/text-views-chunk-0/receipt.json")["response"]
        prepared = {"sha256": DIGEST, "pdf_path": bundle["pdf_path"], "page_count": 1, "pages": [pages[1]]}
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            for label, version in [
                ("fresh", policy.NATIVE_RELATIONS_VERSION),
                ("pinned", policy.NATIVE_FAMILIES_VERSION),
            ]:
                base = Path(tmp) / label
                if label == "pinned":
                    prev = read_json(Path(tmp) / "fresh/view_repair_version.json")
                    write_json(base / "view_repair_version.json", {**prev, policy.VERSION_KEY: version})
                result = run_document_v2(
                    bundle["pdf_path"],
                    base,
                    prepared=prepared,
                    expected_sha256=DIGEST,
                    report_products=[],
                    text_only=True,
                    views_only=True,
                    run_review=False,
                    enable_recall_probe=False,
                    enable_view_patch=False,
                    transport=lambda *a, **kw: (deepcopy(response), {}),
                )
                self.assertEqual(result[policy.VERSION_KEY], version)
                (row,) = (r for r in result["views"] if r["item_id"] == "v2-view-1-7a60389e386a30b2")
                self.assertIn(row, reproject_bundle_dir(base)["views"])
                self.assertEqual(has_receipt(row), label == "fresh")
                if label == "fresh":
                    self.assertEqual(
                        (row["price_direction"], row["price_implication"], row["review_status"]),
                        (None, "bearish", "review_required"),
                    )
                    self.assertEqual(price_evidence_hold(row), "product_sentiment_review_pending")
                    sources, contexts, _ = ordinary_review_inputs([row], bundle["pdf_path"], DIGEST, base)
                    self.assertEqual(sources[row["item_id"]]["projection_version"], relations.VERSION)
                    self.assertTrue(contexts)
                    with self.assertRaises(ValueError):
                        review_source(row, {}, DIGEST)
