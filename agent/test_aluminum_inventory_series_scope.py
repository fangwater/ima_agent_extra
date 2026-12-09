import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from agent.aluminum_inventory_series_scope import (
    BILLET,
    BILLET_SERIES,
    INGOT,
    MIXED,
    NORM_MARKER,
    PRIMARY,
    UNPROVED,
    classify_inventory_form,
    guarded_series_candidate,
    reconcile_normalization,
    retain_stored_normalization,
)
from agent.paths import ROOT, sha256


def fact(
    subject, quote, *, metric="库存", raw="11.3", source="native_block", context=None
):
    return {
        "subject": subject,
        "metric": metric,
        "quote": quote,
        "raw_value_text": raw,
        "series_candidate_key": BILLET_SERIES,
        "page_number": 1,
        "review_status": "verified",
        "diagnostics": [],
        "norm_rule_version": "fact-norm-v6",
        "evidence": {
            "source_kind": source,
            "page_number": 1,
            "block_ids": ["p1-b9"],
            "bboxes": [[0.1, 0.2, 0.8, 0.3]],
            "matched_text": quote if context is None else context,
        },
    }


class AluminumInventorySeriesScopeTest(unittest.TestCase):
    def test_baoc_city_claim_cannot_take_billet_series_from_adjacent_evidence(self):
        quote = "佛山库存由10.3万吨增至11.3万吨"
        row = fact(
            "佛山电解铝",
            quote,
            context="中国主要市场电解铝库存合计38.1万吨。"
            + quote
            + "。铝棒库存12万吨。",
        )
        self.assertEqual(classify_inventory_form(row).form, UNPROVED)
        self.assertIsNone(guarded_series_candidate(row, BILLET_SERIES))
        aggregate = fact("电解铝", "中国主要市场电解铝库存合计38.1万吨")
        self.assertEqual(classify_inventory_form(aggregate).form, PRIMARY)
        self.assertIsNone(guarded_series_candidate(aggregate, BILLET_SERIES))
        self.assertIsNone(
            guarded_series_candidate(
                fact("沪铝", "库存较前日减少1.2万吨"), BILLET_SERIES
            )
        )

    def test_two_physically_distinct_rows_require_bound_amount_and_declared_form(self):
        quote = "铝锭库存降至51.7万吨；铝棒库存降至12.25万吨。"
        billet = fact("铝棒", quote, raw="12.25")
        ingot = fact("铝锭库存", quote, raw="51.7")
        wrong = {**billet, "raw_value_text": "51.7"}
        self.assertEqual(classify_inventory_form(billet).form, BILLET)
        self.assertEqual(classify_inventory_form(ingot).form, INGOT)
        self.assertEqual(guarded_series_candidate(billet, BILLET_SERIES), BILLET_SERIES)
        self.assertIsNone(guarded_series_candidate(ingot, BILLET_SERIES))
        self.assertIsNone(guarded_series_candidate(wrong, BILLET_SERIES))
        duplicate_value = fact("铝棒", "铝棒库存11.3万吨；铝锭库存11.3万吨。")
        self.assertEqual(classify_inventory_form(duplicate_value).form, UNPROVED)
        mixed = fact("铝锭及铝棒", "铝锭及铝棒库存合计60万吨。", raw="60")
        self.assertEqual(classify_inventory_form(mixed).form, MIXED)
        self.assertIsNone(guarded_series_candidate(mixed, BILLET_SERIES))

    def test_listing_a_neighboring_form_is_not_a_stock_attribution(self):
        quote = "铝棒出库量增加至5.56万吨，铝锭库存降至51.7万吨。"
        self.assertEqual(
            classify_inventory_form(fact("铝锭库存", quote, raw="51.7")).form, INGOT
        )
        self.assertIsNone(
            guarded_series_candidate(fact("铝棒", quote, raw="5.56"), BILLET_SERIES)
        )
        form = fact("铝棒", "铝棒库存11.3万吨", source="visual_table_image")
        self.assertIsNone(guarded_series_candidate(form, BILLET_SERIES))
        native = fact("电解铝铝棒", "铝棒库存11.3万吨")
        self.assertEqual(guarded_series_candidate(native, BILLET_SERIES), BILLET_SERIES)

    def test_ordinary_projection_rechecks_pdf_and_changes_only_series_fields(self):
        original = fact("铝锭库存", "电解铝锭库存11.3万吨")
        unrelated = {**original, "series_candidate_key": "al_social_stock"}
        confirmed = fact("铝棒库存", "铝棒库存11.3万吨")
        missing = {**confirmed, "evidence": {}}
        unbound = {**confirmed, "diagnostics": ["quote_not_found_on_page"]}
        wrong_amount = fact("铝棒", "铝棒库存12.25万吨，铝锭出库11.3万吨")
        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            pdf = Path(tmp) / "source.pdf"
            with pymupdf.open() as out:
                out.new_page().insert_text(
                    (125, 190), "铝棒库存11.3万吨", fontname="china-s"
                )
                out.save(pdf)
            actual = reconcile_normalization(
                [original, unrelated, confirmed, missing, unbound, wrong_amount],
                {1: {}},
                pdf,
                sha256(pdf),
            )
        for prior, replacement in zip(
            [original, unrelated, confirmed, missing, unbound, wrong_amount],
            actual,
            strict=True,
        ):
            self.assertEqual(
                prior,
                {
                    **replacement,
                    "series_candidate_key": prior["series_candidate_key"],
                    "norm_rule_version": prior["norm_rule_version"],
                },
            )
        self.assertEqual(
            [r["series_candidate_key"] for r in actual],
            [None, "al_social_stock", BILLET_SERIES, None, None, None],
        )
        self.assertEqual(
            [r["norm_rule_version"] for r in actual],
            [
                NORM_MARKER,
                "fact-norm-v6",
                NORM_MARKER,
                NORM_MARKER,
                NORM_MARKER,
                NORM_MARKER,
            ],
        )

    def test_backfill_and_legacy_import_marker_is_single_key(self):
        old = fact("铝棒库存", "铝棒库存11.3万吨")
        base = {
            "series_candidate_key": BILLET_SERIES,
            "norm_rule_version": "fact-norm-v6",
            "value_std": 11.3,
        }
        guarded = {
            **old,
            "norm_rule_version": NORM_MARKER,
            "series_candidate_key": None,
        }
        self.assertEqual(retain_stored_normalization(old, base), base)
        self.assertEqual(
            retain_stored_normalization(old, base, legacy_v21=True),
            {**base, "series_candidate_key": None, "norm_rule_version": NORM_MARKER},
        )
        self.assertEqual(
            retain_stored_normalization(guarded, base),
            {**base, "series_candidate_key": None, "norm_rule_version": NORM_MARKER},
        )
        confirmed = {**old, "norm_rule_version": NORM_MARKER}
        self.assertEqual(
            retain_stored_normalization(confirmed, base),
            {**base, "norm_rule_version": NORM_MARKER},
        )
        self.assertIsNone(
            retain_stored_normalization({**confirmed, "evidence": {}}, base)[
                "series_candidate_key"
            ]
        )
        unrelated = {**base, "series_candidate_key": "al_social_stock"}
        self.assertEqual(
            retain_stored_normalization(guarded, unrelated, legacy_v21=True), unrelated
        )


if __name__ == "__main__":
    unittest.main()
