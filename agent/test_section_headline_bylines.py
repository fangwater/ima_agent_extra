import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf

from agent.paths import sha256
from agent.section_headline_bylines import VERSION, VERSION_KEY, pdf_headline_bylines

_SHA = "26183fd2f30c6ce05d2eb47849d7984193b8cc505b7e0714925b2e9ac7902cfa"
_PDF = Path("data/hibor/futures-reports-realtime-20250101-20261231/files/"
            "2026-04/2026-04-03/0583cb9ab4ee221c1c14b8a1e67621fe.pdf")
_TITLE = "20260403_国泰君安期货_商品研究晨报~绿色金融与新能源.pdf"


class SectionHeadlineBylineTest(unittest.TestCase):
    def setUp(self):
        if not _PDF.is_file():
            self.skipTest("archived source PDF unavailable")
        self.assertEqual(sha256(_PDF), _SHA)

    def view(self, page_no, product, quote, pdf_path=_PDF):
        with pymupdf.open(pdf_path) as doc:
            page = doc[page_no - 1]
            flags = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
            heading = next(pymupdf.Rect(line["bbox"])
                           for block in page.get_text("dict", flags=flags)["blocks"]
                           for line in block.get("lines", [])
                           if "".join(span["text"] for span in line["spans"]).strip() == quote)
            box = [heading.x0 / page.rect.width, heading.y0 / page.rect.height,
                   heading.x1 / page.rect.width, heading.y1 / page.rect.height]
        return {"item_id": product, "target_product": product, "quote": quote, "page_number": page_no,
                "review_status": "code_validated", "attribution_kind": "author",
                "evidence": {"matched_text": quote, "page_number": page_no, "bboxes": [box]}}

    def bind(self, views, **overrides):
        options = {"institution": "国泰君安期货", "title": _TITLE} | overrides
        return pdf_headline_bylines(_PDF, _SHA, views, **options)

    def test_shared_signature_applies_to_two_physical_headlines(self):
        industrial = self.view(4, "工业硅", "工业硅：盘面弱势格局")
        poly = self.view(4, "多晶硅", "多晶硅：关注现货价格")
        claims = self.bind([industrial, poly])
        self.assertEqual(set(claims), {"工业硅", "多晶硅"})
        for product, proof in claims.items():
            self.assertEqual((proof["version"], proof["name"], proof["cert"]), (VERSION, "张航", "Z0018008"))
            self.assertEqual((proof["pdf_sha256"], proof["signature_page"], proof["product"]), (_SHA, 4, product))
        self.assertEqual(claims["工业硅"]["signature_bbox_points"], claims["多晶硅"]["signature_bbox_points"])
        self.assertNotEqual(claims["工业硅"]["quote_bbox_points"], claims["多晶硅"]["quote_bbox_points"])

    def test_real_multi_signer_and_changed_source_or_subject_stay_unattributed(self):
        lithium = self.view(2, "碳酸锂", "碳酸锂：震荡格局，关注下方空间")
        industrial = self.view(4, "工业硅", "工业硅：盘面弱势格局")
        bad_box = industrial["evidence"] | {"bboxes": [[0.01, 0.8, 0.1, 0.9]]}
        for view in (lithium, industrial | {"target_product": "多晶硅"},
                     industrial | {"page_number": 5}, industrial | {"evidence": bad_box},
                     industrial | {"attribution_kind": "third_party"},
                     industrial | {"attribution_name": "另一个人"},
                     industrial | {"review_status": "needs_code_repair"},
                     industrial | {"section_byline_v1": {"name": "已有审阅署名"}}):
            with self.subTest(view=view):
                self.assertEqual(self.bind([view]), {})
        self.assertEqual(self.bind([industrial], report_analyst="整篇作者"), {})
        self.assertEqual(self.bind([industrial], institution="华福证券"), {})
        self.assertEqual(pdf_headline_bylines(_PDF, "0" * 64, [industrial],
                                             institution="国泰君安期货", title=_TITLE), {})

    def test_marker_separates_new_run_identity_from_legacy_frozen_bundle(self):
        from agent.luna_digest_v2_store import compatible_storage_versions, compute_run_id

        old = {"version": "luna-digest-v2.6-text-runner", "pdf_sha256": _SHA, "model": "test"}
        new = old | {VERSION_KEY: VERSION}
        self.assertNotEqual(compute_run_id(new), compute_run_id(old))
        candidates = compatible_storage_versions(old["version"])
        self.assertIn(old["version"], candidates)
        self.assertIn(f"{old['version']}+{VERSION}", candidates)

    def test_named_contact_requires_the_printed_signer_to_also_be_attributed(self):
        path = Path("data/hibor/futures-reports-realtime-20250101-20261231/files/"
                    "2026-05/2026-05-06/6bf061e358c61b25b58266712c0860eb.pdf")
        if not path.is_file():
            self.skipTest("archived source PDF unavailable")
        digest = sha256(path)
        self.assertEqual(digest, "04d9ad99712db1fa7b3cd4e86a557dcc04b8db4a66a1c97806664ae08295b0c2")
        view = self.view(41, "液化石油气", "LPG：地缘仍有反复，短期高位震荡", path)
        for attribution, expected in (("赵书岑", None), ("陈鑫超、赵书岑", "陈鑫超"),
                                      ("陈鑫超、另一个人", None)):
            with self.subTest(attribution=attribution):
                proof = pdf_headline_bylines(
                    path, digest, [view | {"attribution_name": attribution}],
                    institution="国泰君安期货", title="20260506_国泰君安期货_商品研究晨报.pdf",
                )
                self.assertEqual(proof.get(view["item_id"], {}).get("name"), expected)

    def test_fresh_runner_pins_version_and_an_old_checkpoint_keeps_its_original_policy(self):
        from agent.luna_digest_v2_reproject import build_pages_from_route, reproject_bundle_dir
        from agent.luna_digest_v2_runner import run_document_v2
        from agent.luna_digest_v2_store import _storage_version, compatible_storage_versions, compute_run_id
        from agent.horizon_v4_overlay import INDEPENDENT_ISSUE_RULE, ISSUE_RULE_KEY
        from agent.section_bylines import TAIL_VERSION
        from agent.paths import ROOT, read_json, write_json

        source = ROOT / "data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna" / _SHA
        receipt_path = source / "stages/text-views-chunk-0/receipt.json"
        if not receipt_path.is_file():
            self.skipTest("archived source extraction receipt unavailable")
        archived = read_json(source / "bundle.json")
        receipt = read_json(receipt_path)
        pages, _ = build_pages_from_route(read_json(source / "route.json"))
        prepared = {
            "sha256": _SHA,
            "pdf_path": str(_PDF),
            "page_count": archived["page_count"],
            "pages": [pages.get(n, {"page_number": n, "text": "", "blocks": []})
                      for n in range(1, archived["page_count"] + 1)],
        }

        def archived_transport(*args, **kwargs):
            return receipt["response"], {}

        with TemporaryDirectory(dir=ROOT / "tmp") as tmp:
            fresh, resumed = Path(tmp) / "fresh", Path(tmp) / "resumed"
            options = dict(prepared=prepared, expected_sha256=_SHA, transport=archived_transport,
                           text_only=True, views_only=True, run_review=False,
                           enable_recall_probe=False, enable_view_patch=False,
                           report_products=["碳酸锂", "工业硅", "多晶硅"])
            current = run_document_v2(_PDF, fresh, **options)
            self.assertEqual(current[VERSION_KEY], VERSION)
            self.assertEqual(read_json(fresh / "view_repair_version.json")[VERSION_KEY], VERSION)
            self.assertEqual(current[ISSUE_RULE_KEY], INDEPENDENT_ISSUE_RULE)
            self.assertGreaterEqual(len(current["views"]), 2)
            replayed = reproject_bundle_dir(fresh)
            self.assertEqual(replayed[ISSUE_RULE_KEY], INDEPENDENT_ISSUE_RULE)
            self.assertEqual(compute_run_id(current), compute_run_id(replayed))
            eligible_versions = compatible_storage_versions(current["version"])
            compatible_with_issue = [v for v in eligible_versions if INDEPENDENT_ISSUE_RULE in v]
            self.assertEqual(compatible_with_issue, [_storage_version(current), f"{_storage_version(current)}+{TAIL_VERSION}"])
            old_config = read_json(fresh / "view_repair_version.json")
            del old_config[VERSION_KEY]
            del old_config[ISSUE_RULE_KEY]
            write_json(resumed / "view_repair_version.json", old_config)
            resumed_result = run_document_v2(_PDF, resumed, **options)
            self.assertNotIn(VERSION_KEY, resumed_result)
            self.assertNotIn(VERSION_KEY, reproject_bundle_dir(resumed))
            self.assertNotIn(ISSUE_RULE_KEY, resumed_result)
            self.assertNotIn(ISSUE_RULE_KEY, reproject_bundle_dir(resumed))
            self.assertEqual(current["views"], resumed_result["views"])
            self.assertNotEqual(compute_run_id(current), compute_run_id(resumed_result))


if __name__ == "__main__":
    unittest.main()
