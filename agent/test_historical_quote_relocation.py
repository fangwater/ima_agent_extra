from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from .historical_quote_index import OriginalQuoteIndex
from .historical_quote_relocation import reproject_candidates
from .paths import ROOT, sha256
from .prepare import _bbox


class HistoricalQuoteRelocationTest(unittest.TestCase):
    def _project(self, pdf, *, reviewed=False, old_edition=False, incorrect_statement=False):
        quote = "1、2 月招标规模分别为4.69GW、2.38GW"
        source = "2026 年国内风电累计招标量约110.61GW。其中，" + quote + "。"
        with pymupdf.open() as doc:
            doc.new_page().insert_text((40, 50), "螺纹钢日报 2026年12月7日", fontname="china-s")
            page = doc.new_page()
            if old_edition:
                page.insert_text((40, 50), "螺纹钢日报 2026年12月6日", fontname="china-s")
            page.insert_text((40, 80), source, fontname="china-s", fontsize=8)
            physical = OriginalQuoteIndex(doc).locate(quote, {1} if old_edition else {1, 2})["evidence"]
            tasks = [{"page_number": p.number + 1, "blocks": [
                {"block_id": f"p{p.number + 1}-b{i}", "bbox": _bbox(b[:4], p), "text": b[4]}
                for i, b in enumerate(p.get_text("blocks"))
            ]} for p in doc]
            doc.save(pdf)
        item = {
            "item_id": "fact-pending", "page_number": 1, "kind": "observed",
            "subject": "国内风电", "metric": "2026年2月风电招标规模", "metric_category": "demand",
            "value": "2.38", "raw_value_text": "2.38", "unit": "GW", "measure_type": "level",
            "comparison_kind": "unknown", "comparison_basis_text": None, "period_text": "2026年2月",
            "asof": None, "source_name": None, "source_role": "unknown", "quote": quote,
            "statement": "2026年2月风电招标规模为4.69GW。" if incorrect_statement else "2026年2月风电招标规模为2.38GW。",
            "diagnostics": ["quote_not_found_on_page"], "review_status": "needs_code_repair",
        }
        digest = sha256(pdf)
        parent = {"pdf_sha256": digest, "page_count": 2, "facts": [item], "views": [],
                  "admission_mode": "partial_item_level_text_only" + ("" if reviewed else "_no_review")}
        planned = {"pdf_sha256": digest, "page_count": 2, "page_tasks": tasks}
        receipt, = reproject_candidates(parent, planned, pdf, [], {item["item_id"]: physical})
        return receipt

    def test_projects_full_source_bound_claim_and_enforces_independent_review(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as path:
            candidate = self._project(Path(path) / "plain.pdf")
            self.assertEqual(candidate["outcome"], "source_checked_candidate")
            self.assertEqual(candidate["candidate"]["page_number"], 2)
            reviewed = self._project(Path(path) / "reviewed.pdf", reviewed=True)
            self.assertEqual(reviewed["outcome"], "independent_review_pending")

    def test_keeps_wrong_semantics_and_previous_edition_pending(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as path:
            incorrect = self._project(Path(path) / "bad-claim.pdf", incorrect_statement=True)
            self.assertEqual(incorrect["outcome"], "full_claim_semantics_unproved")
            old = self._project(Path(path) / "old-edition.pdf", old_edition=True)
            self.assertEqual(old["outcome"], "edition_or_target_route_unproved")
