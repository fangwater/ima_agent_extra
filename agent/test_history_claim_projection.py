import copy
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf

from .history_claim_batch import _project
from .history_claim_inventory import inspect
from .history_claim_projection import REVIEW_VERSION, adapt_route, project_parent, replay_projection
from .luna_digest_v2_contract import VIEW_GUARD_V10
from .luna_digest_v2_store import compute_run_id
from .page_field_evidence import V6_VERSION
from .paths import ROOT, read_json, relative, sha256, write_json


def _build(directory, *, mode="partial_item_level_text_only_no_review", dates=("2026年12月7日", "2026年12月6日")):
    pdf = directory / "source.pdf"
    with pymupdf.open() as doc:
        for issue in dates:
            source = doc.new_page()
            source.insert_text((60, 90), "螺纹钢日报 " + issue, fontname="china-s")
        doc.save(pdf)
    digest = sha256(pdf)
    old = {"item_id": "fact-1", "page_number": 1, "review_status": "needs_code_repair",
           "diagnostics": ["test_pending"], "subject": "螺纹钢", "quote": "支撑",
           "statement": "关注支撑。", "evidence": {}}
    pending_archive = {
        "version": "legacy-runner", "model": "archived-model", "pdf_sha256": digest, "pdf_path": relative(pdf),
        "page_count": len(dates), "admission_mode": mode, "facts": [old], "views": [],
        "counts": {"facts_total": 1, "facts_code_validated": 0, "views_total": 0, "repair_needed": 1},
        "usage": {"calls": 5, "input_tokens": 120}, "repair_needed": [{"item_id": "fact-1"}],
    }
    route = {
        "version": "luna-digest-v2-router-v4", "pdf_sha256": digest, "page_count": len(dates),
        "page_tasks": [{"page_number": n, "blocks": [{"block_id": f"p{n}-b0", "bbox": [.1, .1, .6, .2],
                                                      "text": "螺纹钢日报 " + issue}]}
                       for n, issue in enumerate(dates, 1)],
        "table_tasks": [], "skipped_pages": [],
    }
    path = directory / "bundle.json"
    write_json(path, pending_archive)
    write_json(path.with_name("route.json"), route)
    return path, pending_archive, route, pdf


def _reviewer(facts, views, _route, _sha, _options, *, admitted, **_kwargs):
    repaired = {**facts[0], "statement": "关注短期支撑。", "review_status": "code_validated" if admitted else "ready_for_review",
                "diagnostics": [], "code_repairs": [{"rule_version": "test_source_proof"}],
                "evidence": {"page_number": 1, "block_ids": ["p1-b0"], "bboxes": [[.1,.1,.6,.2]]}}
    return {"facts": [repaired], "views": views, "exclusions": [], "duplicates": [], "audit": []}


class HistoricalClaimProjectionTests(unittest.TestCase):
    def test_new_archive_replays_without_relabeling_original_edition_or_model(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            path, original, route, _ = _build(Path(folder))
            with patch("agent.claim_review.review_historical_document", side_effect=_reviewer, create=True) as call:
                successor, notes = project_parent(path, compute_run_id(original), ["螺纹钢"], audit=True)
                self.assertEqual(replay_projection(successor), successor)
                self.assertEqual(call.call_args.args[4]["view_guard_version"], VIEW_GUARD_V10)
                self.assertTrue(call.call_args.kwargs["admitted"])
                altered = copy.deepcopy(successor)
                altered["facts"][0]["statement"] = "伪造"
                with self.assertRaisesRegex(ValueError, "reproduces"):
                    replay_projection(altered)
            self.assertEqual(read_json(path), original)
            self.assertEqual(read_json(path.with_name("route.json")), route)
            self.assertEqual(successor["model"], original["model"])
            self.assertNotIn("report_edition_version", successor)
            self.assertNotIn("view_guard_version", successor)
            self.assertNotIn("page_field_version", successor)
            self.assertEqual(successor["history_claim_projection"]["edition_scope"]["active_pages"], [1])
            self.assertEqual(successor["usage"], {"calls": 0, "input_tokens": 0, "source_extraction_usage": original["usage"]})
            self.assertEqual(len(notes), 1)

    def test_v6_independent_review_proposals_remain_in_audit(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            path, original, _, _ = _build(Path(folder), mode="partial_item_level_text_only")
            with patch("agent.claim_review.review_historical_document", side_effect=_reviewer, create=True) as call:
                child, notes = project_parent(path, compute_run_id(original), ["螺纹钢"], audit=True, review_version=V6_VERSION)
            self.assertIsNone(child)
            self.assertFalse(call.call_args.kwargs["admitted"])
            self.assertEqual(notes[0]["outcome"], "unresolved")
            self.assertEqual(notes[0]["proposed_fields"], {"statement": "关注短期支撑。"})
            self.assertEqual(notes[0]["steps"][-1]["blocked"], "historical_independent_review_required")

    def test_corrected_fields_wait_for_the_original_independent_review(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            path, original, _, _ = _build(Path(folder), mode="partial_item_level_text_only")
            with patch("agent.claim_review.review_historical_document", side_effect=_reviewer):
                child, notes = project_parent(path, compute_run_id(original), ["螺纹钢"], audit=True)
                self.assertEqual(replay_projection(child), child)
            self.assertEqual(child["facts"][0]["review_status"], "review_required")
            self.assertEqual(child["counts"]["facts_code_validated"], 0)
            self.assertEqual(child["counts"]["repair_needed"], 0)
            self.assertEqual(child["admission_mode"], original["admission_mode"])
            self.assertEqual(child["history_claim_projection"]["review_required_ids"], ["fact-1"])
            self.assertEqual(notes[0]["outcome"], "review_required")
            self.assertEqual(read_json(path), original)

    def test_older_edition_and_mismatched_physical_page_count(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            _, original, route, pdf = _build(Path(folder))
            adapted, scope = adapt_route(route, pdf, original)
            self.assertEqual([task["page_number"] for task in adapted["page_tasks"]], [1])
            self.assertEqual(scope["blocked_pages"], [[2, "historical_daily_compilation_tail"]])
            invalid = {**route, "page_count": 3}
            with self.assertRaisesRegex(ValueError, "page count"):
                adapt_route(invalid, pdf, original)

    def test_missing_route_gets_audit_checksum_change_fails_closed(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            path, original, _, pdf = _build(Path(folder))
            archived_route = path.with_name("route.json")
            moved = archived_route.with_name("saved.json")
            archived_route.rename(moved)
            successor, notes = project_parent(path, compute_run_id(original), [], audit=True)
            self.assertIsNone(successor)
            self.assertEqual(notes[0]["steps"], [{"blocked": "archived_route_missing"}])
            moved.rename(archived_route)
            with pdf.open("ab") as stream:
                stream.write(b"changed")
            with self.assertRaisesRegex(ValueError, "original PDF"):
                project_parent(path, compute_run_id(original), [], audit=True)

    def test_locked_ancestral_route_hash_cannot_silently_change(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            path, original, route, _ = _build(Path(folder))
            child = path.parent / "child" / "bundle.json"
            meta = {"parent_run": compute_run_id(original), "parent_bundle": relative(path),
                    "parent_sha256": sha256(path), "route_sha256": sha256(path.with_name("route.json"))}
            historical = {**original, "version": original["version"] + "+archived", "view_recovery_projection": meta}
            write_json(child, historical)
            write_json(path.with_name("route.json"), {**route, "new": "changed"})
            with self.assertRaisesRegex(ValueError, "pinned projection ancestry"):
                project_parent(child, compute_run_id(historical), [], audit=True)

    def test_already_replayed_batch_audits_pending_items_with_verified_source(self):
        with TemporaryDirectory(dir=ROOT / "tmp") as folder:
            directory = Path(folder)
            path, original, route, pdf = _build(directory)
            route_path = path.with_name("route.json")
            child = directory / "child" / "bundle.json"
            historical = {
                **original, "version": original["version"] + "+archived",
                "history_claim_projection": {
                    "review_version": REVIEW_VERSION,
                    "parent_run": compute_run_id(original),
                    "parent_bundle": relative(path),
                    "parent_sha256": sha256(path),
                    "route_sha256": sha256(route_path),
                },
            }
            write_json(child, historical)
            report = {
                "run_id": compute_run_id(historical), "pdf_sha256": original["pdf_sha256"],
                "bundle_path": relative(child), "admission_mode": original["admission_mode"],
                "products": [], "items": {"fact-1": ("facts", ["test_pending"])},
            }
            pin = inspect(report)
            self.assertEqual(pin["status"], "checked")
            with patch("agent.claim_review.review_historical_document") as run_review:
                _, new_run, _, _, rows, error = _project((report, pin, directory))
                run_review.assert_not_called()
            self.assertIsNone(error)
            self.assertIsNone(new_run)
            self.assertEqual(len(rows), 1)
            item, kind, outcome, raw = rows[0]
            self.assertEqual((item, kind, outcome), ("fact-1", "facts", "unresolved"))
            receipt = json.loads(gzip.decompress(raw))
            self.assertEqual(receipt["steps"], [{"blocked": "historical_policy_already_replayed"}])
            self.assertEqual(receipt["route_path"], pin["route_path"])
            self.assertEqual(receipt["route_sha256"], pin["route_hash"])
            self.assertEqual(receipt["pdf_sha256"], pin["pdf_sha256"])

            write_json(route_path, {**route, "changed": True})
            self.assertIn("pinned projection ancestry", _project((report, pin, directory))[-1])
            write_json(route_path, route)
            with pdf.open("ab") as stream:
                stream.write(b"changed")
            self.assertIn("original PDF differs", _project((report, pin, directory))[-1])
