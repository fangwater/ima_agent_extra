import csv
from io import StringIO
import unittest

import pymupdf

from .luna_digest_v2_contract import project_page_extraction
from .luna_digest_v2_labels import (
    aggregate_bucket_quant_metrics, compute_signal_eligibility, compute_view_score, enrich_view_labels,
    views_to_event_csv,
)
from .market_side_attribution import DIAGNOSTIC, decision, project_candidate
from .test_luna_digest_v2_m4 import view


BULL = "天然橡胶RU多头认为东南亚橡胶林现状可能橡胶增产有限。"
BEAR = "天然橡胶空头认为宏观预期边际转差，供应增加，需求季节性淡季。"


def _page(physical, printing):
    for x, y, text in printing:
        physical.insert_text((x, y), text, fontname="china-s", fontsize=10)
    width, height = physical.rect.width, physical.rect.height
    return {"page_number": 1, "blocks": [
        {"id": f"p1-b{i}", "text": text.strip(), "bbox": [x0 / width, y0 / height, x1 / width, y1 / height]}
        for i, (x0, y0, x1, y1, text, *_) in enumerate(physical.get_text("blocks"))
    ]}


def _row(quote, page, **overrides):
    raw = view(**{
        "quote": quote, "statement": quote, "subject": "天然橡胶", "target_product": "天然橡胶",
        "attribution_kind": "author", "attribution_name": None, "price_implication": "bullish",
        "price_direction": "up", "strategy_action": "none", **overrides,
    })
    result, = project_page_extraction({"views": [raw]}, page, "a" * 64)["views"]
    return {**result, "review_status": "needs_code_repair"}


class MarketSideAttributionTests(unittest.TestCase):
    def test_adjacent_native_operating_views_keep_both_quotes_without_scores(self):
        with pymupdf.open() as pdf:
            physical = pdf.new_page()
            page = _page(physical, [(42, 80, BULL), (42, 101, BEAR)])
            for quote, opposite, side in ((BULL, BEAR, "天然橡胶RU多头"), (BEAR, BULL, "天然橡胶空头")):
                with self.subTest(side=side):
                    row = _row(quote, page)
                    result = project_candidate(row, page, physical)
                    self.assertEqual((result["attribution_kind"], result["attribution_name"]), ("cited_source", side))
                    self.assertEqual(result["quote"], row["quote"])
                    self.assertEqual(result["evidence"], row["evidence"])
                    self.assertEqual(result["review_status"], "needs_code_repair")
                    self.assertIn(DIAGNOSTIC, result["diagnostics"])
                    self.assertEqual(result["code_repairs"][-1]["source_proof"]["opposite_context"]["raw_text"], opposite)
                    self.assertEqual(result["price_implication"], row["price_implication"])
                    self.assertEqual(result["price_direction"], row["price_direction"])
                    score = compute_view_score({**result, "derived_implication_v1": "bullish"})[0]
                    self.assertIsNone(score)
                    self.assertFalse(compute_signal_eligibility(result, score)[1])

    def test_combined_reported_views_are_not_a_two_sided_author_call(self):
        text = "多头认为供需矛盾尚未充分兑现，运价仍有冲高空间；空头则认为高运价已透支未来预期，顶部区域正在形成。"
        with pymupdf.open() as pdf:
            physical = pdf.new_page()
            page = _page(physical, [(42, 80, text)])
            row = _row(text, page, target_product="集运指数（欧线）", price_implication="two_sided", price_direction=None)
            result = project_candidate(row, page, physical)
            self.assertEqual(result["price_implication"], "unknown")
            self.assertIsNone(result["attribution_name"])
            self.assertEqual([s["side"] for s in result["code_repairs"][-1]["source_proof"]["side_spans"]],
                             ["多头", "空头"])

    def test_cited_explicit_price_is_retained_and_admitted_rows_are_audit_only(self):
        bull = "多方认为期货有上行空间。"
        bear = "空方认为盘面仍有下行空间。"
        with pymupdf.open() as pdf:
            physical = pdf.new_page()
            page = _page(physical, [(42, 80, bull), (42, 101, bear)])
            row = _row(bear, page, attribution_kind="cited_source", attribution_name="空方",
                       price_implication="bearish", price_direction="down")
            result = project_candidate(row, page, physical)
            self.assertEqual((result["price_implication"], result["price_direction"]), ("bearish", "down"))
            self.assertIsNone(project_candidate(result, page, physical))
            self.assertEqual(result["code_repairs"][-1]["source_proof"]["side_spans"][0]["explicit_price_phrases"],
                             ["盘面仍有下行空间"])
            verified = {**row, "review_status": "verified"}
            self.assertIsNotNone(decision(verified, page, physical))
            self.assertIsNone(project_candidate(verified, page, physical))

    def test_true_author_views_and_unrelated_columns_stay_intact(self):
        for verse in (
            BULL + "我们认为，短期天然橡胶价格有望反弹。",
            BULL + "天然橡胶盘面短期或走强。",
            "我们认为天然橡胶价格有望反弹。" + BULL,
        ):
            with self.subTest(verse=verse), pymupdf.open() as pdf:
                physical = pdf.new_page()
                page = _page(physical, [(42, 80, verse), (42, 101, BEAR)])
                row = _row(verse, page)
                self.assertIsNone(project_candidate(row, page, physical))
        with pymupdf.open() as pdf:
            physical = pdf.new_page()
            page = _page(physical, [(42, 80, "多头认为供应不足。"), (320, 84, "空头认为后期需求承压。")])
            row = _row("多头认为供应不足。", page)
            self.assertIsNone(project_candidate(row, page, physical))

    def test_report_denominator_and_csv_keep_author_and_cited_fields_separate(self):
        with pymupdf.open() as pdf:
            physical = pdf.new_page()
            page = _page(physical, [(42, 80, BULL), (42, 101, BEAR)])
            raw = _row(BEAR, page, price_implication="bearish", price_direction="down")
            cited = project_candidate(raw, page, physical)
            cited = enrich_view_labels({**cited, "item_id": "cited", "pdf_sha256": "a", "institution": "机构",
                                        "horizon_bucket": "short_term", "derived_implication_v1": "bearish"})
            genuine = enrich_view_labels({**raw, "item_id": "author", "pdf_sha256": "a", "institution": "机构",
                                          "horizon_bucket": "short_term", "horizon_text": None,
                                          "price_implication": "bullish", "price_direction": "up"})
            self.assertIsNotNone(compute_view_score({**raw, "attribution_kind": "cited_source"})[0])
            self.assertEqual(cited["price_evidence_status"], "cited_market_side")
            actual = aggregate_bucket_quant_metrics([cited, genuine])
            baseline = aggregate_bucket_quant_metrics([genuine])
            for field in ("conclusion_score_incl_pending", "composite_mean", "n_institutions_voting",
                          "n_institutions_effective"):
                self.assertEqual(actual[field], baseline[field])
            event, = actual["report_events"]
            self.assertEqual(event["primary_item_id"], "author")
            exported, = list(csv.DictReader(StringIO(views_to_event_csv([cited]))))
            self.assertEqual(exported["price_implication"], "unknown")
            self.assertEqual(exported["extracted_price_implication"], "bearish")
            self.assertEqual(exported["extracted_price_direction"], "down")
            self.assertEqual(exported["view_score"], "")
