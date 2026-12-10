"""Check the daily job policy against a frozen original aluminium report."""

from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from . import view_projection_policy as policy
from .luna_digest_v2_batch import document_job_dir, tiered_document_route, version_jobs_dir
from .luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
from .luna_digest_v2_runner import TEXT_VIEWS_VERSION, resolve_runner_models, run_document_v2
from .native_driver_projection import has_receipt
from .paths import ROOT, read_json, write_json


DIGEST = "ac84d4edeafe9b819ff48cdb0e6a5266fe79270566361a9c2770256fd196bbb5"
ARCHIVE = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / DIGEST


class NativeDriverRuntimeTest(unittest.TestCase):
    def test_daily_selection_resumes_the_previous_extraction(self):
        for page_count in (2, 13):
            with self.subTest(page_count=page_count), TemporaryDirectory(dir=ROOT / "tmp") as work:
                version, _ = tiered_document_route(page_count)
                self.assertIn(policy.NATIVE_RELATIONS_VERSION, version.split("+"))
                previous = version.replace(policy.NATIVE_RELATIONS_VERSION, policy.NATIVE_DRIVER_VERSION)
                model = resolve_runner_models()
                base = Path(work)
                current = version_jobs_dir(base, version, model) / DIGEST
                self.assertEqual(document_job_dir(base, version, model, DIGEST), current)
                old = version_jobs_dir(base, previous, model) / DIGEST
                write_json(old / "stages/text-views-chunk-0/request.json", {"stage": "extract_views"})
                self.assertEqual(document_job_dir(base, version, model, DIGEST), old)

    @unittest.skipUnless((ARCHIVE / "bundle.json").is_file(), "Archived aluminium report required")
    def test_default_and_pinned_runner_use_the_same_printed_aluminium_outlook(self):
        bundle = read_json(ARCHIVE / "bundle.json")
        response = read_json(ARCHIVE / "stages/text-views-chunk-0/receipt.json")["response"]
        pages, _ = build_pages_from_route(read_json(ARCHIVE / "route.json"))
        prepared = {
            "sha256": DIGEST, "pdf_path": bundle["pdf_path"], "page_count": bundle["page_count"],
            "pages": [pages.get(n, {"page_number": n, "text": "", "blocks": []})
                      for n in range(1, bundle["page_count"] + 1)],
        }
        options = dict(prepared=prepared, expected_sha256=DIGEST, text_only=True, views_only=True,
                       report_products=[], run_review=False, enable_recall_probe=False, enable_view_patch=False,
                       transport=lambda *args, **kwargs: (deepcopy(response), {}))
        with TemporaryDirectory(dir=ROOT / "tmp") as work:
            for label, expected in (("fresh", policy.NATIVE_RELATIONS_VERSION),
                                    ("native_v3", policy.NATIVE_FAMILIES_VERSION),
                                    ("native_v2", policy.NATIVE_COVERAGE_VERSION),
                                    ("native_v1", policy.NATIVE_DRIVER_VERSION),
                                    ("resumed", policy.NAMED_AND_CALENDAR_VERSION)):
                folder = Path(work) / label
                if label != "fresh":
                    pinned = read_json(Path(work) / "fresh/view_repair_version.json")
                    write_json(folder / "view_repair_version.json", {**pinned, policy.VERSION_KEY: expected})
                with self.subTest(label=label):
                    result = run_document_v2(bundle["pdf_path"], folder, **options)
                    self.assertEqual(result[policy.VERSION_KEY], expected)
                    self.assertIn(expected, result["version"].split("+"))
                    self.assertIn(policy.NATIVE_RELATIONS_VERSION, TEXT_VIEWS_VERSION.split("+"))
                    row, = (row for row in result["views"] if row["item_id"] == "v2-view-1-3335704ea785bfb4")
                    replay = reproject_bundle_dir(folder)
                    self.assertIn(row, replay["views"])
                    self.assertEqual(has_receipt(row), label != "resumed")
                    if label == "fresh":
                        self.assertEqual((row["price_direction"], row["price_level"], row["horizon_bucket"],
                                          row["review_status"]), ("range", "high", "short_term", "review_required"))
