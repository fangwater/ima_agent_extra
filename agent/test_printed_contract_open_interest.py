from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from . import contract_open_interest_review, printed_contract_open_interest as rule
from .historical_revision_projection import replay_projection
from .history_claim_projection import _archived_route, adapt_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .independent_review_v10 import OPEN_INTEREST_VERSION, prepare_review
from .paths import ROOT, local_path, read_json
from .test_independent_review_v10 import _request


class PrintedContractOpenInterestTest(unittest.TestCase):
    def setUp(self):
        self.folder = ROOT / "data/agent_improvements/historical-open-interest-comparison-v1-20261209"
        if not (self.folder / "manifest.json").is_file():
            self.skipTest("Frozen open-interest sample unavailable")
        entry = read_json(self.folder / "manifest.json")["runs"][0]
        self.child = read_json(local_path(entry["bundle_path"]))
        meta = self.child["revision_projection"]
        original = read_json(local_path(meta["parent_bundle"]))
        iid = entry["fact_ids"][0]
        self.prior = next(f for f in original["facts"] if f["item_id"] == iid)
        self.current = next(f for f in self.child["facts"] if f["item_id"] == iid)
        self.receipt = meta["proofs"][iid]["source_proof"]

    def test_real_original_replays_without_changing_the_measure(self):
        self.assertEqual(replay_projection(self.child), self.child)
        self.assertEqual({k for k in self.prior.keys() | self.current.keys() if self.prior.get(k) != self.current.get(k)},
                         {"diagnostics", "review_status", "review_reason"})
        print_context = rule._source_match(self.prior)
        self.assertEqual(print_context["contract"], self.receipt["contract"])
        self.assertIn("手", print_context["position"])
        self.assertNotIn("%", print_context["position"])
        self.assertEqual(print_context["basis"], "较上一日")

    def test_source_comparator_sign_and_contract_cannot_be_borrowed(self):
        row = self.prior
        source = rule._source_match(row)
        earlier, later = row["evidence"]["matched_text"].split("。", maxsplit=1)
        for changes in (
            {"subject": "螺纹钢主力合约RB2701"},
            {"statement": row["statement"].replace("较上一日", "较前日")},
            {"statement": row["statement"].replace("持仓量", "成交量")},
            {"period_text": "1月1日"},
            {"value": "0"},
            {"evidence": {**row["evidence"], "matched_text": earlier + "。另一只合约。" + later}},
            {"evidence": {**row["evidence"], "matched_text":
                earlier.replace(source["contract"], "RB2701") + "。" + later}},
        ):
            with self.subTest(changes=changes):
                self.assertIsNone(rule._source_match({**row, **changes}))
        original = read_json(self.folder / "unsigned-control.json")
        archive = local_path(original["parent_bundle"])
        control_bundle = read_json(archive)
        self.assertEqual(control_bundle["pdf_sha256"], original["pdf_sha256"])
        self.assertEqual(compute_run_id(control_bundle), original["parent_run"])
        control = next(r for r in control_bundle["facts"] if r["item_id"] == original["item_id"])
        self.assertIsNone(rule._source_match(control))
        self.assertIn("较上一日99608", control["quote"].replace(" ", ""))
        pdf = local_path(control_bundle["pdf_path"])
        _, route, _ = _archived_route(archive, control_bundle)
        effective, _ = adapt_route(route, pdf, control_bundle)
        pages, _ = build_pages_from_route(effective)
        unsigned, = rule.hold_unsigned_changes(
            [{**control, "review_status": "ready_for_review", "diagnostics": []}],
            pages, pdf, original["pdf_sha256"])
        self.assertEqual(unsigned["diagnostics"], [rule.UNSIGNED])
        self.assertEqual(unsigned["review_status"], "needs_code_repair")
        self.assertEqual(unsigned["value"], control["value"])
        self.assertEqual(unsigned["comparison_kind"], control["comparison_kind"])

    def test_review_material_requires_full_original_and_image(self):
        number = self.current["page_number"]
        with pymupdf.open(local_path(self.child["pdf_path"])) as doc, TemporaryDirectory(dir=ROOT / "tmp") as folder:
            page = {"page_number": number, "text": doc[number - 1].get_text()}
            image = Path(folder) / "original.png"
            doc[number - 1].get_pixmap().save(image)

            def packet(content=page, images=None):
                return prepare_review([self.current], [content], reviewer="reviewer", table_aware=True,
                                      dependencies=_request()["context"]["source"], images=images)

            request = packet(images={number: image})
            self.assertEqual(request["version"], OPEN_INTEREST_VERSION)
            context = request["context"]
            item = context["items"][self.current["item_id"]]
            comparison = item["contract_open_interest_source"]
            self.assertEqual(comparison["source_sentence"], self.receipt["source_span"])
            self.assertEqual(comparison["position_comparison"], self.receipt["printed_position_clause"])
            self.assertEqual(comparison["observation_date_label"], self.receipt["observation_date_label"])
            contract_open_interest_review.verify_original(self.current, doc, context["pages"][0])
            with self.assertRaises(ValueError):
                packet()
            with self.assertRaises(ValueError):
                packet({**page, "text": self.current["quote"]}, {number: image})
