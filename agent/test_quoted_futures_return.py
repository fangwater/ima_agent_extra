import unittest

from agent.luna_digest_v2_router import bind_quote_to_page
from agent.quoted_futures_return import decision


class QuotedFuturesReturnTest(unittest.TestCase):
    def bind(self, **changes):
        row = {
            "item_id": "fixture",
            "page_number": 1,
            "subject": "中证500股指",
            "metric": "当月合约周度涨跌幅",
            "kind": "observed",
            "metric_category": "price",
            "measure_type": "rate_change",
            "unit": "%",
            "value": "0.80",
            "raw_value_text": "0.80%",
            "comparison_kind": "wow",
            "comparison_basis_text": "周度",
            "period_text": "截至12月4日",
            "review_status": "needs_code_repair",
            "diagnostics": ["rate_change_requires_percentage_points_or_bp"],
            "quote": "IC当月合约周度上涨0.80%至6358点",
            "statement": "IC当月合约周度上涨0.80%。",
            **changes,
        }
        page = {
            "page_number": 1,
            "blocks": [{"text": "截至12月4日，"+row["quote"]+"。", "bbox": [.1,.1,.8,.2], "id": "p1-b1"}],
        }
        evidence = bind_quote_to_page(row["quote"], page)
        return row, evidence, page

    def test_observation_window_is_not_an_unprinted_base(self):
        proof = decision(*self.bind())
        self.assertEqual(proof["fields"], {
            "measure_type": "relative_change",
            "comparison_kind": "unknown",
            "comparison_basis_text": None,
        })
        self.assertEqual(proof["closing_level_in_same_clause"], "6358")
        self.assertEqual(proof["printed_observation_window"], "周度")
        self.assertIsNone(proof["printed_comparator"])

    def test_explicit_reference_and_close_are_separate(self):
        proof = decision(*self.bind(
            quote="IC当月合约较上周上涨0.80%至6358点",
            statement="IC当月合约较上周上涨0.80%。",
            comparison_basis_text="较上周",
        ))
        self.assertEqual(proof["fields"]["comparison_basis_text"], "较上周")
        self.assertEqual(proof["fields"]["comparison_kind"], "wow")

    def test_holds_wrong_instrument_negative_sign_or_point_difference(self):
        for change in (
            {"subject": "中证1000股指"},
            {"statement": "IM当月合约周度上涨0.80%。"},
            {"value": "-0.80"},
            {"quote": "IC当月合约周度上涨0.80个百分点"},
            {"metric": "当月合约基差涨幅"},
            {"quote": "IC当月合约预期上涨0.80%至6358点"},
            {"statement": "IC当月合约周度上涨0.80%至6600点。"},
            {"comparison_basis_text": "2026年初"},
            {"quote": "IC主力合约周度上涨0.80%至6358点"},
        ):
            with self.subTest(change=change):
                self.assertIsNone(decision(*self.bind(**change)))

    def test_rejects_wrong_contract_ticker_or_false_original_scope(self):
        wrong = self.bind(
            subject="焦煤",
            metric="焦煤主力日内涨幅",
            quote="焦煤主力（J2701合约）日内收涨0.80%",
            statement="焦煤主力日内收涨0.80%。",
            comparison_basis_text=None,
        )
        self.assertIsNone(decision(*wrong))
        row, evidence, page = self.bind()
        page["blocks"][0]["text"] = "预计，" + row["quote"] + "。"
        self.assertIsNone(decision(row, bind_quote_to_page(row["quote"], page), page))
        row, evidence, page = self.bind()
        self.assertIsNone(decision(row, {**evidence, "source_kind": "ocr_line"}, page))

    def test_normal_runner_sends_corrected_fact_for_independent_review(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        import pymupdf

        from .fact_projection_policy import STRUCTURE_V8
        from .luna_digest_v2_runner import run_document_v2
        from .paths import ROOT, sha256
        from .quoted_futures_return import PROOF_KEY

        row, _, _ = self.bind()
        raw = {
            **{key: value for key, value in row.items() if key not in
               ("item_id", "page_number", "review_status", "diagnostics")},
            "asof": None, "source_name": None, "source_role": "unknown",
        }
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            directory = Path(folder)
            pdf = directory / "return.pdf"
            source = f"截至12月4日，{raw['quote']}。"
            with pymupdf.open() as document:
                page = document.new_page(width=720, height=300)
                page.insert_text((40,80), source, fontsize=10, fontname="china-s")
                document.save(pdf)
                native = page.get_text("blocks")[0]
                blocks = [{"id": "p1-b0", "text": native[4],
                           "bbox": [v / (page.rect.height if i%2 else page.rect.width) for i,v in enumerate(native[:4])]}]
            prepared = {"sha256": sha256(pdf), "pdf_path": str(pdf), "page_count": 1,
                        "pages": [{"page_number": 1, "text": source, "blocks": blocks}]}
            reviewed = []

            def respond(prompt, schema, model, **kwargs):
                request = json.loads(prompt.rsplit("Input JSON follows:\n",1)[1])
                if "items" in request:
                    reviewed.extend(request["items"])
                    return {"decisions": [], "omissions": []}, {}
                return {"pages": [{"page_number":1, "page_role":"fundamental_data", "facts":[raw],
                                   "views":[], "visual_gaps":[]}]}, {}

            options = {"prepared": prepared, "expected_sha256": prepared["sha256"], "text_only": True,
                       "run_review": True, "enable_recall_probe": False, "enable_view_patch": False,
                       "report_products": ["中证500股指"]}
            with patch("agent.luna_digest_v2_runner.SOURCE_STRUCTURE", STRUCTURE_V8):
                result = run_document_v2(pdf, directory/"review", transport=respond, **options)
            self.assertFalse(result["stage_failures"])
            fact, = result["facts"]
            sent, = reviewed
            self.assertEqual(sent["item_id"], fact["item_id"])
            self.assertEqual(sent["measure_type"], "relative_change")
            self.assertEqual(sent["comparison_kind"], "unknown")
            self.assertEqual(fact["review_status"], "review_required")
            self.assertEqual(fact["review_reason"], "missing_review_decision")
            self.assertFalse(fact[PROOF_KEY]["admission"])
