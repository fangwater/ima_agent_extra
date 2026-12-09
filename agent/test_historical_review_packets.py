import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from .independent_review_v10 import QUARTERLY_VERSION, _hash, prepare_review
from .paths import ROOT
from .test_independent_review_v10 import _request, _rows


class HistoricalReviewPacketsTest(unittest.TestCase):
    def test_zero_materialized_cell_is_preserved_for_image_review(self):
        row = _rows()[0]
        row.update(quote="0", raw_value_text="0", value="0", canonical_product="钢材")
        row["evidence"].update(source_kind="table_cell", matched_text="0", row=2, column=0)
        deps = _request()["context"]["source"]
        with tempfile.TemporaryDirectory(dir=ROOT/"tmp") as folder:
            path = Path(folder)/"page"
            path.write_bytes(b"test-only image digest")
            def prepare(r, images=None):
                return prepare_review([r],[{"page_number":3,"text":"原表"}], reviewer="local-review",
                                      dependencies=deps,table_aware=True,images=images)
            record = prepare(row,{3:path})["context"]["items"]["fact-1"]
            self.assertEqual(record["original_evidence"]["column"],0)
            self.assertEqual(record["extraction"]["quote"],"0")
            self.assertEqual(record["derived_fields"]["canonical_product"],"钢材")
            with self.assertRaises(ValueError):
                prepare(row)
            for changes in ({"row":-1},{"source_kind":"native_block"},{"matched_text":"6"}):
                other = deepcopy(row)
                other["evidence"].update(changes)
                with self.assertRaises(ValueError):
                    prepare(other,{3:path})


    def test_quarterly_review_keeps_original_and_supplemental_layers_separate(self):
        row = _rows()[0]
        row.update(review_status="review_required", comparison_kind="unknown")
        assertion = "三季度流量910万桶/日环比+7%"
        original = {**row["evidence"], "source_kind": "table_row", "matched_text": assertion, "bboxes": []}
        supplemental = {**row["evidence"], "source_kind": "native_block", "matched_text": assertion,
                        "physical_pdf_verified": True}
        original_review = {"review_status": "code_validated", "review_reason": "original_review"}
        row["evidence"] = original
        proof = {"original_evidence": original, "supplemental_evidence": supplemental,
                 "bound_assertion": assertion, "proposed_fields": {"comparison_kind": "unknown"},
                 "original_review": original_review, "admission": False}
        deps = _request()["context"]["source"]
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as folder:
            image = Path(folder) / "page"
            image.write_bytes(b"test-only image digest")

            def prepare(candidate=proof, item=row, images=None):
                revision = {"proof_sha256": _hash(candidate), "proof": candidate,
                            "original_fields": {"comparison_kind": "mom"}}
                return prepare_review(
                    [item], [{"page_number": 3, "text": assertion}], reviewer="local-review",
                    dependencies=deps, table_aware=True, images=images,
                    quarterly_revisions={row["item_id"]: revision},
                )

            request = prepare(images={3: image})
            self.assertEqual(request["version"], QUARTERLY_VERSION)
            result = request["context"]["items"][row["item_id"]]
            self.assertEqual(result["original_evidence"], original)
            self.assertEqual(result["supplemental_evidence"], supplemental)
            self.assertEqual(result["evidence_layer"], "supplemental_evidence")
            self.assertEqual(result["evidence"]["bboxes"], supplemental["bboxes"])
            self.assertEqual(result["extraction"]["comparison_kind"], "unknown")
            self.assertEqual(result["quarterly_revision"]["rule_proof"]["original_review"], original_review)
            self.assertEqual(result["quarterly_revision"]["original_fields"]["comparison_kind"], "mom")

            with self.assertRaises(ValueError):
                prepare()
            for change in ({"page_number": 4}, {"physical_pdf_verified": False},
                           {"source_kind": "ocr_line"}, {"matched_text": assertion * 2},
                           {"matched_text": "三季度流量900万桶/日环比+7%"}, {"bboxes": []}):
                with self.subTest(change=change), self.assertRaises(ValueError):
                    prepare({**proof, "supplemental_evidence": {**supplemental, **change}}, images={3: image})

            located = {**original, "bboxes": [[.1, .1, .2, .2]]}
            result = prepare({**proof, "original_evidence": located}, {**row, "evidence": located}, {3: image})
            layers = result["context"]["items"][row["item_id"]]
            self.assertEqual(layers["evidence_layer"], "original_evidence")
            self.assertEqual(layers["evidence"]["bboxes"], located["bboxes"])
            self.assertEqual(layers["supplemental_evidence"], supplemental)
