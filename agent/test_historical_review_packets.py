import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from .independent_review_v10 import prepare_review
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
