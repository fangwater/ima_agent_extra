"""Strict source requirements for independent levels and separate admitted changes."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from .fact_projection_policy import STRUCTURE_KEY, STRUCTURE_V1
from .historical_independent_level_fields import prove_level_fields
from .luna_digest_v2_reproject import reproject_bundle_dir
from .luna_digest_v2_runner import run_document_v2
from .paths import ROOT, read_json, sha256, write_json
from .luna_digest_v2_router import bind_quote_to_page


class IndependentLevelFieldsTest(unittest.TestCase):
    pure = "2026年11月23日，全国热卷库存为123.45万吨"
    delta = "较上周下降4.80万吨"

    def physical(self, source):
        doc=pymupdf.open()
        self.addCleanup(doc.close)
        p=doc.new_page(width=720,height=250)
        p.insert_text((40,90),source,fontname="china-s",fontsize=9)
        pages={}
        pages[1]={"page_number":1,"text":p.get_text(),"blocks":[
            {"id":f"p1-b{i}","text":b[4],
             "bbox":[v/(p.rect.height if j%2 else p.rect.width) for j,v in enumerate(b[:4])]}
            for i,b in enumerate(p.get_text("blocks"))
        ]}
        return p,pages

    def row(self, source, pages, **fields):
        return {
            "item_id":"level","page_number":1,"kind":"observed","subject":"热卷","metric":"库存",
            "unit":"万吨","raw_value_text":"123.45","value":"123.45","measure_type":"level",
            "comparison_kind":"wow","comparison_basis_text":"较上周","metric_category":"inventory",
            "period_text":"2026年11月23日","asof":"2026-11-23","source_role":"unknown","source_name":None,
            "review_status":"needs_code_repair","diagnostics":["level_cannot_have_comparison_kind"],
            "quote":source,"statement":source+"。","evidence":bind_quote_to_page(source,pages[1]),
            **fields,
        }

    def test_pure_absolute_preserves_independent_observation(self):
        physical,pages=self.physical(self.pure)
        row=self.row(self.pure,pages)
        status,fact=prove_level_fields(row,pages[1],pages,physical)
        self.assertEqual(status,"proved_pure_level")
        self.assertEqual((fact["quote"],fact["value"],fact["unit"]), (self.pure,"123.45","万吨"))
        self.assertEqual(fact["comparison_kind"],"unknown")
        self.assertEqual(fact["review_status"],"review_required")
        self.assertEqual(row["comparison_kind"],"wow")

    def test_joined_current_level_and_admitted_clause_both_preserved(self):
        original=self.pure+"，"+self.delta
        physical,pages=self.physical(original)
        row=self.row(original,pages)
        sibling={**row,"item_id":"change","quote":self.delta,"evidence":bind_quote_to_page(self.delta,pages[1]),
                 "review_status":"code_validated","diagnostics":[],"measure_type":"absolute_change","value":"-4.80"}
        status,fact=prove_level_fields(row,pages[1],pages,physical,siblings=[sibling])
        self.assertEqual(status,"proved_level_with_independent_change")
        self.assertEqual(fact["quote"],self.pure)
        self.assertEqual(fact["level_field_proof"]["separate_admitted_item"]["item_id"],"change")
        self.assertIsNone(prove_level_fields(row,pages[1],pages,physical,siblings=[])[1])
        self.assertIsNone(prove_level_fields(row,pages[1],pages,physical,
                          siblings=[{**sibling,"review_status":"review_required"}])[1])

    def test_distinct_statement_source_role_and_period_required(self):
        p,pages=self.physical(self.pure)
        for patch in [
            {"statement":"当周全国热卷库存为123.45万吨。"},
            {"period_text":None,"asof":None},
            {"subject":"螺纹钢"},
            {"source_name":"报告编制机构","source_role":"data_producer"},
            {"asof":"2026-11-24"},
            {"unit":"吨"},
        ]:
            with self.subTest(patch=patch):
                self.assertIsNone(prove_level_fields(self.row(self.pure,pages,**patch),pages[1],pages,p)[1])

    def test_comparison_base_approximation_and_forecast_not_promoted(self):
        candidates=("较2026年11月23日全国热卷库存123.45万吨","2026年11月23日全国热卷库存约123.45万吨",
                    "预计2026年11月23日全国热卷库存达到123.45万吨")
        for source in candidates:
            with self.subTest(source=source):
                p,pages=self.physical(source)
                self.assertIsNone(prove_level_fields(self.row(source,pages),pages[1],pages,p)[1])

    def test_normal_runner_retains_wrong_observation_date_and_replays_both_policies(self):
        proven = "2026年11月23日，全国热卷库存降至123.45万吨"
        conflicting = "2026年11月24日，全国热卷库存降至124.45万吨"
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            root = Path(folder)
            pdf = root / "level-regression.pdf"
            with pymupdf.open() as doc:
                page = doc.new_page(width=720, height=300)
                for i, phrase in enumerate((proven + "，较上周下降4.80万吨。", conflicting + "，较上周下降3.80万吨。")):
                    page.insert_text((40, 80 + 25 * i), phrase, fontsize=10, fontname="china-s")
                doc.save(pdf)
                cached_page = {
                    "page_number": 1, "text": page.get_text(),
                    "blocks": [
                        {"id": f"p1-b{i}", "text": block[4],
                         "bbox": [v / (page.rect.height if j % 2 else page.rect.width) for j, v in enumerate(block[:4])]}
                        for i, block in enumerate(page.get_text("blocks")) if block[6] == 0
                    ],
                }
            digest = sha256(pdf)
            prepared = {"sha256": digest, "pdf_path": str(pdf), "page_count": 1, "pages": [cached_page]}

            def sample(quote, value, period):
                return {
                    "kind": "observed", "subject": "热卷", "metric": "库存", "metric_category": "inventory",
                    "raw_value_text": value, "value": value, "unit": "万吨", "measure_type": "level",
                    "comparison_kind": "wow", "comparison_basis_text": "较上周", "period_text": period,
                    "asof": None, "source_name": None, "source_role": "unknown", "quote": quote,
                    "statement": quote.replace("2026年11月24日", period) + "。",
                }

            rows = [sample(proven, "123.45", "2026年11月23日"), sample(conflicting, "124.45", "2026年11月25日")]

            def extract(*args, **kwargs):
                return {"pages": [{"page_number": 1, "facts": rows, "views": [], "visual_gaps": []}]}, {}

            options = dict(prepared=prepared, transport=extract, expected_sha256=digest, report_products=["热卷"],
                           run_review=False, text_only=True, enable_recall_probe=False, enable_view_patch=False)
            current, frozen = root / "current", root / "frozen"
            new = run_document_v2(pdf, current, **options)
            policy = read_json(current / "view_repair_version.json")
            policy[STRUCTURE_KEY] = STRUCTURE_V1
            write_json(frozen / "view_repair_version.json", policy)
            old = run_document_v2(pdf, frozen, **options)
            self.assertEqual(new["facts"], reproject_bundle_dir(current)["facts"])
            self.assertEqual(old["facts"], reproject_bundle_dir(frozen)["facts"])
            new_rows = {row["quote"]: row for row in new["facts"]}
            old_rows = {row["quote"]: row for row in old["facts"]}
            self.assertEqual(new_rows[proven]["review_status"], "review_required")
            self.assertIn("level_field_proof", new_rows[proven])
            self.assertEqual(old_rows[proven]["review_status"], "needs_code_repair")
            self.assertEqual(new_rows[conflicting], old_rows[conflicting])
            self.assertEqual(new_rows[conflicting]["review_status"], "needs_code_repair")


if __name__=="__main__":
    unittest.main()
