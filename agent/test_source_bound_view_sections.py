from pathlib import Path

import pymupdf
from tempfile import TemporaryDirectory
import unittest


from agent.historical_caption_body_views import _heading_product, _section, analyze
from agent.historical_conjoined_price_drivers import _inventory_context, _parts
from agent.luna_digest_v2_contract import page_extraction_schema
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.luna_digest_v2_runner import run_document_v2, TEXT_ONLY_VERSION, TEXT_VIEWS_VERSION
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, read_json, sha256, write_json
from agent.view_projection_policy import VERSION, VERSION_KEY


class SourceBoundViewSectionsTest(unittest.TestCase):
    def test_inventory_must_bind_a_complete_named_clause(self):
        self.assertEqual(_inventory_context("热卷短期仍累库，", {"热卷"}, "unknown"), ("短期", "热卷短期仍累库"))
        for prefix in ("钢材仍累库，", "热卷仍累库，但下周可能减产，", "热卷可能累库，"):
            self.assertIsNone(_inventory_context(prefix, {"热卷"}, "unknown"))
        self.assertIsNone(_inventory_context("热卷仍累库，", {"热卷"}, "tight_or_draw"))
        self.assertIsNotNone(_parts("热卷利润及价格继续承压", {"热卷"}))
        self.assertIsNone(_parts("钢材利润及价格继续承压", {"热卷"}))
        self.assertIsNone(_parts("热卷利润及价格继续承压，若减产则反弹", {"热卷"}))

    def test_caption_boundary_and_product_symbol(self):
        credit = {"text": "资料来源：研究中心，交易所"}
        self.assertEqual(_heading_product("L"), "聚乙烯")
        self.assertNotEqual(_heading_product("L"), "液化石油气")
        self.assertIsNotNone(_section([credit, {"text": "策略推荐：反弹偏空。"}], "反弹偏空。", "strategy"))
        self.assertIsNone(_section([credit, {"text": "策略推荐：反弹偏空，若减产则观望。"}], "反弹偏空", "strategy"))
        self.assertIsNone(_section([credit, {"text": "风险提示：关注原油价格走势。若原油上涨则偏多。"}],
                                   "关注原油价格走势。", "risk"))

    def test_views_only_recovers_caption_and_replays_legacy(self):
        self.check_caption_runner(views_only=True)

    def test_facts_and_views_recovers_caption_and_replays_legacy(self):
        self.check_caption_runner(views_only=False)

    def check_caption_runner(self, *, views_only):
        archive = ROOT / "data/agent_improvements/historical-source-bound-view-v1/replay-cases.json"
        if not archive.is_file():
            self.skipTest("archived physical caption regression fixture unavailable")
        fixture = read_json(archive)[0]
        row, page = fixture["row"], fixture["page"]
        pdf = ROOT / fixture["pdf_path"]
        if not pdf.is_file():
            self.skipTest("archived physical PDF unavailable")
        digest = sha256(pdf)
        self.assertEqual(digest, fixture["pdf_sha256"])
        with TemporaryDirectory(dir=ROOT / "tmp") as temp:
            old_dir, fresh_dir = Path(temp) / "old", Path(temp) / "fresh"
            keyset = page_extraction_schema()["properties"]["views"]["items"]["required"]
            raw = {key: row.get(key) for key in keyset}
            with pymupdf.open(pdf) as physical:
                self.assertEqual(
                    analyze({**row, "target_product": "液化石油气"}, row["evidence"], page,
                            {row["page_number"]: page}, physical[row["page_number"] - 1])[0],
                    "unproved_or_conflicting_product_heading",
                )
            route_page = page
            # Preserve physical page numbering and original PDF hash. The other
            # pages provide empty inputs so the test targets this source page.
            number = row["page_number"]
            route_page["page_number"] = number
            pages = [{"page_number": n, "text": "", "blocks": []} for n in range(1, fixture["page_count"] + 1)]
            pages[number - 1] = route_page
            prepared = {"sha256": digest, "pdf_path": str(pdf), "page_count": len(pages), "pages": pages}

            def extraction(prompt, schema, model, **kwargs):
                payload = {"page_number": number, "page_role": "viewpoint_summary", "views": [raw]}
                if not views_only:
                    payload.update(facts=[{
                        "kind": "observed", "subject": "PP 装置", "metric": "产能",
                        "metric_category": "supply", "raw_value_text": "50 万吨/年",
                        "value": "50", "unit": "万吨/年", "measure_type": "level",
                        "comparison_kind": "unknown", "comparison_basis_text": None,
                        "period_text": None, "asof": None, "source_name": None, "source_role": "unknown",
                        "statement": "宝丰 PP 装置产能 50 万吨/年。",
                        "quote": "宝丰50 万吨/年PP 装置投料开车成功",
                    }], visual_gaps=[])
                return {"pages": [payload]}, {}

            results = []
            for directory in (fresh_dir, old_dir):
                if directory == old_dir:
                    rules = read_json(fresh_dir / "view_repair_version.json")
                    del rules[VERSION_KEY]
                    write_json(directory / "view_repair_version.json", rules)
                bundle = run_document_v2(
                    pdf, directory, prepared=prepared, expected_sha256=digest, transport=extraction,
                    run_review=False, text_only=True, views_only=views_only,
                    enable_recall_probe=False, enable_view_patch=False, report_products=row["products"],
                )
                replay = reproject_bundle_dir(directory)
                self.assertEqual(bundle["views"], replay["views"])
                self.assertEqual(bundle["facts"], replay["facts"])
                self.assertEqual(len(bundle["facts"]), 0 if views_only else 1)
                self.assertEqual(compute_run_id(bundle), compute_run_id(replay))
                results.append(bundle)
            fresh, legacy = results
            self.assertEqual(fresh["facts"], legacy["facts"])
            self.assertEqual(fresh[VERSION_KEY], VERSION)
            self.assertEqual(fresh["version"], TEXT_VIEWS_VERSION if views_only else TEXT_ONLY_VERSION)
            self.assertNotIn(VERSION_KEY, legacy)
            self.assertNotEqual(fresh["views"][0]["evidence"]["bboxes"], legacy["views"][0]["evidence"]["bboxes"])
            self.assertEqual(fresh["views"][0]["diagnostics"], [])
            self.assertEqual(fresh["views"][0]["item_id"], legacy["views"][0]["item_id"])
            self.assertEqual(fresh["views"][0]["code_repairs"][-1]["source_proof"]["target"], row["target_product"])
            route_path = fresh_dir / "route.json"
            route = read_json(route_path)
            del route[VERSION_KEY]
            write_json(route_path, route)
            with self.assertRaisesRegex(ValueError, "Source-bound view section guard differs"):
                reproject_bundle_dir(fresh_dir)
