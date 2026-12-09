import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf

from .historical_scanned_subreport import (
    VERSION, _bound_render, _masthead, prove_scanned_subreport,
)
from .historical_scanned_basis_revision import project_scanned_basis_revisions, replay_scanned_basis_revisions
from .history_claim_projection import _archived_route
from .luna_digest_v2_reproject import build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .scanned_basis_forecast_fields import decision
from .scanned_basis_reconciliation import freeze_scanned_basis_prepared_ref, reconcile_scanned_basis
from .scanned_basis_prepared import archive_scanned_basis_prepared, load_scanned_basis_prepared_ref
from .paths import PHYSICAL_ROOT, sha256


class HistoricalScannedSubreportTest(unittest.TestCase):
    # Immutable local originals used by the historical basis release screen.
    FIRST = "5a42997d15d624aea84cd8b7f7fade5b945c0f6afb4494dfb2cd1fe89ec8109b"
    SECOND = "8aa9493c1020d1e84c96d4e8ff9539c36c54c276ccab1a69df6f1139183afb16"

    def sources(self, digest):
        parent = (PHYSICAL_ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna"
                  / digest / "bundle.json")
        prepared = PHYSICAL_ROOT / "artifacts" / digest / "parse/84b359b2a680/prepared.json"
        if not (parent.is_file() and prepared.is_file()):
            self.skipTest("Frozen historical PDF and OCR regression corpus unavailable")
        return parent, prepared

    def test_same_issue_different_titles_and_independent_byline(self):
        for digest, issue, raw_title in [
            (self.FIRST, "2025-04-09", "粗类产业期现日报"),
            (self.SECOND, "2025-04-10", "粕类产业期现日报"),
        ]:
            with self.subTest(issue=issue):
                bundle, prepared = self.sources(digest)
                proof = prove_scanned_subreport(bundle, prepared, 2, pinned_prepared_sha256=sha256(prepared))
                self.assertEqual(proof["rule_version"], VERSION)
                self.assertEqual(proof["pdf_sha256"], digest)
                self.assertEqual(proof["edition_scope"]["active_pages"], [1])
                self.assertEqual(proof["cover"]["report_date"], issue)
                self.assertEqual(proof["subreport"]["report_date"], issue)
                self.assertEqual(proof["cover"]["anchors"]["author"]["text"], "王泽辉")
                self.assertEqual(proof["cover"]["anchors"]["author_registration"]["text"], "Z0019938")
                self.assertEqual(proof["subreport"]["anchors"]["author"]["text"], "朱迪")
                self.assertEqual(proof["subreport"]["ocr_title"], raw_title)
                self.assertEqual(proof["subreport"]["anchors"]["author_registration"]["text"], "Z0015979")
                self.assertEqual(proof["subreport"]["institution"], "广发期货")
                self.assertEqual(proof["ocr_artifact"]["sha256"], sha256(prepared))

    def test_original_page_swap_rejects_the_other_issues_ocr(self):
        _, first = self.sources(self.FIRST)
        _, second = self.sources(self.SECOND)
        prepared = json.loads(first.read_bytes())
        frozen = json.loads(second.read_bytes())["pages"][1]
        with pymupdf.open(PHYSICAL_ROOT / prepared["pdf_path"]) as doc:
            self.assertIsNone(_bound_render(doc[1], frozen, prepared["parse_config"]["dpi"]))

    def test_duplicate_masthead_date_and_missing_route_anchor_rejected(self):
        bundle_path, prepared_path = self.sources(self.FIRST)
        parent = json.loads(bundle_path.read_bytes())
        _, route, _ = _archived_route(bundle_path, parent)
        task = next(row for row in route["page_tasks"] if row["page_number"] == 2)
        frozen = json.loads(prepared_path.read_bytes())["pages"][1]
        self.assertIsNotNone(_masthead(frozen, task))
        conflict = copy.deepcopy(frozen)
        conflict["ocr"]["lines"].append({"id": "p2-ocr999", "text": "出版日期 2025-04-08",
                                         "bbox": [.1, .05, .4, .06]})
        self.assertIsNone(_masthead(conflict, task))
        removed = {**task, "ocr_lines": [line for line in task["ocr_lines"] if line["text"] != "朱迪"]}
        self.assertIsNone(_masthead(frozen, removed))

    def test_archived_cutoff_blocks_later_same_issue_scanned_page(self):
        bundle, prepared = self.sources(self.FIRST)
        self.assertIsNotNone(prove_scanned_subreport(bundle, prepared, 3))
        path, route, digest = _archived_route(bundle, json.loads(bundle.read_bytes()))
        skipped = {"page_number": 2, "reason": "historical_daily_compilation_tail"}
        changed = {**route, "skipped_pages": [*route["skipped_pages"], skipped]}
        with patch("agent.historical_scanned_subreport._archived_route", return_value=(path, changed, digest)):
            self.assertIsNone(prove_scanned_subreport(bundle, prepared, 3))

    def test_wrong_pinned_ocr_snapshot_rejected(self):
        bundle, prepared = self.sources(self.FIRST)
        with self.assertRaisesRegex(ValueError, "frozen OCR checksum differs"):
            prove_scanned_subreport(bundle, prepared, 2, pinned_prepared_sha256="0" * 64)


    def test_revision_replays_and_retains_untouched_fields_and_other_claims(self):
        bundle_path, prepared = self.sources(self.SECOND)
        parent = json.loads(bundle_path.read_bytes())
        target = next(row for row in parent["views"]
                      if row["quote"] == "预计豆粕现货基差短期震荡偏弱格局不变。")
        child = project_scanned_basis_revisions(
            bundle_path, compute_run_id(parent), [], [target["item_id"]], prepared, report_date="2025-04-10",
        )
        self.assertEqual(replay_scanned_basis_revisions(json.loads(json.dumps(child))), child)
        self.assertEqual(child["facts"], parent["facts"])
        differences = [(old, new) for old, new in zip(parent["views"], child["views"]) if old != new]
        self.assertEqual(len(differences), 1)
        old, new = differences[0]
        self.assertEqual(old, target)
        self.assertEqual(new["price_direction"], None)
        self.assertEqual(new["price_implication"], "unknown")
        self.assertEqual(new["review_status"], "needs_code_repair")
        for field in ("quote", "statement", "evidence", "attribution_name", "metric_direction", "direction"):
            self.assertEqual(old[field], new[field])
        revised_receipt = copy.deepcopy(child)
        revised_receipt["revision_projection"]["report_date"] = "2025-04-09"
        with self.assertRaisesRegex(ValueError, "date differs"):
            replay_scanned_basis_revisions(revised_receipt)

    def test_real_same_page_compound_basis_sentence_stays_pending(self):
        bundle_path, prepared = self.sources(self.SECOND)
        parent = json.loads(bundle_path.read_bytes())
        target = next(row for row in parent["views"] if row["quote"].startswith("菜籽未来供应不确定性大"))
        self.assertIn("基差偏弱", target["quote"])
        _, route, _ = _archived_route(bundle_path, parent)
        pages, _ = build_pages_from_route(route)
        frozen = json.loads(prepared.read_bytes())["pages"][1]
        receipt = prove_scanned_subreport(bundle_path, prepared, 2)
        self.assertIsNone(decision(target, pages[2], frozen, receipt))

    def test_real_quote_rejects_wrong_accountability_or_changed_context(self):
        bundle_path, prepared = self.sources(self.SECOND)
        parent = json.loads(bundle_path.read_bytes())
        target = next(row for row in parent["views"]
                      if row["quote"] == "预计豆粕现货基差短期震荡偏弱格局不变。")
        _, route, _ = _archived_route(bundle_path, parent)
        pages, _ = build_pages_from_route(route)
        frozen = json.loads(prepared.read_bytes())["pages"][1]
        receipt = prove_scanned_subreport(bundle_path, prepared, 2)
        self.assertIsNotNone(decision(target, pages[2], frozen, receipt))
        self.assertIsNone(decision({**target, "attribution_name": "王泽辉"}, pages[2], frozen, receipt))
        altered = copy.deepcopy(frozen)
        altered["ocr"]["lines"][-1]["text"] += "。"
        self.assertIsNone(decision(target, pages[2], altered, receipt))


    def test_ordinary_projection_uses_only_exact_prepared_ref(self):
        bundle_path, prepared_path = self.sources(self.SECOND)
        parent = json.loads(bundle_path.read_bytes())
        prepared = json.loads(prepared_path.read_bytes())
        target = next(row for row in parent["views"]
                      if row["quote"] == "预计豆粕现货基差短期震荡偏弱格局不变。")
        _, route, _ = _archived_route(bundle_path, parent)
        pages, _ = build_pages_from_route(route)
        rows = [target]
        ref = freeze_scanned_basis_prepared_ref(prepared, prepared_path)
        self.assertEqual(ref, freeze_scanned_basis_prepared_ref(prepared))
        self.assertIsNone(freeze_scanned_basis_prepared_ref({**prepared, "parse_key": "0" * 12}))
        self.assertIsNone(freeze_scanned_basis_prepared_ref({**prepared, "created_at": "wrong"}))

        def reconcile(reference, pdf=parent["pdf_path"]):
            return reconcile_scanned_basis(rows, pages, pdf, parent["pdf_sha256"], route, reference)

        self.assertEqual(reconcile(ref)[0]["price_implication"], "unknown")
        self.assertEqual(reconcile(ref), reconcile(json.loads(json.dumps(ref))))
        self.assertIs(reconcile(None), rows)
        self.assertIs(reconcile({**ref, "path": "tmp/not-a-scan.json"}), rows)
        self.assertIs(reconcile({**ref, "sha256": "0" * 64}), rows)
        self.assertIs(reconcile(ref, "tmp/missing-basis-scan.pdf"), rows)


    def test_snapshot_survives_parser_cache_replacement_and_removal(self):
        with TemporaryDirectory(dir=PHYSICAL_ROOT / "tmp") as root_name:
            root = Path(root_name)
            document = {"sha256": "d" * 64, "parse_key": "b" * 12, "reports": []}
            source = root / "artifacts" / document["sha256"] / "parse" / document["parse_key"] / "prepared.json"
            source.parent.mkdir(parents=True)
            source.write_text(json.dumps(document))
            with patch("agent.scanned_basis_prepared.PHYSICAL_ROOT", root):
                reference = archive_scanned_basis_prepared(document, source)
                self.assertIsNotNone(reference)
                source.write_text(json.dumps({**document, "reports": ["new catalog metadata"]}))
                self.assertIsNone(archive_scanned_basis_prepared(document, source))
                snapshot, saved = load_scanned_basis_prepared_ref(reference)
                self.assertEqual(saved, document)
                source.unlink()
                self.assertEqual(load_scanned_basis_prepared_ref(reference), (snapshot, document))
                with self.assertRaises(ValueError):
                    load_scanned_basis_prepared_ref({**reference, "sha256": "a" * 64})
                snapshot.chmod(0o600)
                snapshot.write_text("{}")
                with self.assertRaisesRegex(ValueError, "snapshot checksum differs"):
                    load_scanned_basis_prepared_ref(reference)

    def test_ordinary_and_historical_replay_ignore_unavailable_original_ocr_cache(self):
        bundle_path, source = self.sources(self.SECOND)
        parent = json.loads(bundle_path.read_bytes())
        prepared = json.loads(source.read_bytes())
        target = next(row for row in parent["views"]
                      if row["quote"] == "预计豆粕现货基差短期震荡偏弱格局不变。")
        _, route, _ = _archived_route(bundle_path, parent)
        pages, _ = build_pages_from_route(route)
        reference = freeze_scanned_basis_prepared_ref(prepared, source)
        child = project_scanned_basis_revisions(bundle_path, compute_run_id(parent), [], [target["item_id"]], source)
        read_bytes = Path.read_bytes

        def read_without_original(path):
            if path == source:
                raise FileNotFoundError(path)
            return read_bytes(path)

        with patch.object(Path, "read_bytes", read_without_original):
            ordinary = reconcile_scanned_basis([target], pages, parent["pdf_path"], parent["pdf_sha256"], route, reference)
            self.assertEqual(ordinary[0]["price_implication"], "unknown")
            self.assertEqual(replay_scanned_basis_revisions(child), child)
