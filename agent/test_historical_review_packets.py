import tempfile
import unittest
import json
import zlib
from copy import deepcopy
from pathlib import Path

from .independent_review_v10 import QUARTERLY_VERSION, _hash, prepare_review
from .paths import ROOT
from .test_independent_review_v10 import _request, _rows


class HistoricalReviewPacketsTest(unittest.TestCase):
    def test_new_native_family_keeps_same_page_legacy_request_separate(self):
        from .historical_review_packets import _separate_native_family_requests
        from .native_driver_families import VERSION
        from .native_driver_projection import REASON

        def raw(item_id):
            return ("run", "views", item_id, "pdf", "bundle", "{}")

        legacy, previous, family = map(raw, ("old-protocol", "old-native", "new-family"))
        archive = {
            ("views", "old-protocol"): {"page_number": 2, "review_reason": "product_scope"},
            ("views", "old-native"): {"page_number": 2, "review_reason": REASON},
            ("views", "new-family"): {"page_number": 2, "review_reason": REASON,
                                      "code_repairs": [{"source": {"projection_version": VERSION}}]},
        }
        self.assertEqual(_separate_native_family_requests([legacy, family, previous], archive),
                         ([legacy], [family, previous]))
        self.assertEqual(_separate_native_family_requests([legacy, previous], archive), ())
        self.assertEqual(_separate_native_family_requests([family, previous], archive), ())
        archive["views", "new-family"]["review_reason"] = "unrelated"
        self.assertEqual(_separate_native_family_requests([legacy, family, previous], archive), ())

    def test_scanned_close_keeps_shared_page_text_out_of_sibling_review(self):
        from .historical_review_packets import _pack
        from .paths import local_path, read_json

        manifest = ROOT / "data/agent_improvements/historical-printed-dated-close-comparison-v1-20261210/manifest.json"
        if not manifest.is_file():
            self.skipTest("Frozen dated close archive unavailable")
        comparisons = 0
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as work:
            for entry in read_json(manifest)["runs"]:
                child = read_json(local_path(entry["bundle_path"]))
                fact, = [row for row in child["facts"] if row["item_id"] in entry["fact_ids"]]
                siblings = [row for row in child["views"] if row["review_status"] == "review_required"
                            and row["page_number"] == fact["page_number"]]
                if not siblings:
                    continue
                run = entry["child_run"]

                def packets(rows):
                    packed_rows = [(run, kind, row["item_id"], entry["pdf_sha256"], entry["bundle_path"],
                                    json.dumps(row, ensure_ascii=False)) for kind, row in rows]
                    outcomes, requests = _pack((Path(work), "gpt-6-luna", {"test_rule": "1" * 64}, run, packed_rows))
                    self.assertTrue(all(outcome[-1] is None for outcome in outcomes), outcomes)
                    self.assertEqual(len(outcomes), len(rows))
                    return {key: json.loads(zlib.decompress(blob)) for key, blob in requests}

                fact_rows = [("facts", fact)]
                view_rows = [("views", view) for view in siblings]
                fact_packets, view_packets = packets(fact_rows), packets(view_rows)
                self.assertEqual(packets(fact_rows + view_rows), {**fact_packets, **view_packets})
                self.assertEqual(packets(view_rows + fact_rows), {**fact_packets, **view_packets})
                fact_page, = next(iter(fact_packets.values()))["request"]["context"]["pages"]
                self.assertEqual(fact_page["text"], fact["quote"])
                for packet in view_packets.values():
                    shared = next(page for page in packet["request"]["context"]["pages"]
                                  if page["page_number"] == fact["page_number"])
                    self.assertFalse(shared["text"].strip())
                    self.assertEqual(shared["image_sha256"], fact_page["image_sha256"])
                comparisons += len(siblings)
        self.assertEqual(comparisons, 5)

    def test_weekly_inventory_change_binds_to_its_own_commodity_in_the_complete_list(self):
        import pymupdf
        from . import weekly_inventory_review, weekly_inventory_list
        from .independent_review_v10 import INVENTORY_VERSION
        from .paths import read_json, local_path

        manifest = ROOT / "data/agent_improvements/weekly-inventory-list-20261209/manifest.json"
        if not manifest.is_file():
            self.skipTest("Frozen inventory archive unavailable")
        edge = read_json(manifest)["runs"][0]
        bundle = read_json(local_path(edge["bundle_path"]))
        iid = edge["fact_ids"][0]
        row = next(r for r in bundle["facts"] if r["item_id"] == iid)
        proof = bundle["revision_projection"]["proofs"][iid]["source_proof"]
        number = row["page_number"]
        with pymupdf.open(local_path(bundle["pdf_path"])) as doc, tempfile.TemporaryDirectory(dir=ROOT / "tmp") as folder:
            page = {"page_number": number, "text": doc[number - 1].get_text()}
            image = Path(folder) / "page.png"
            doc[number - 1].get_pixmap().save(image)
            def request(candidate, page_text=page, images=None):
                return prepare_review([candidate], [page_text], images=images, reviewer="reviewer",
                                      dependencies=_request()["context"]["source"], table_aware=True)
            packet = request(row, images={number: image})
            self.assertEqual(packet["version"], INVENTORY_VERSION)
            item = packet["context"]["items"][iid]
            self.assertEqual(item["weekly_inventory_source"], {
                "source_sentence": proof["source_span"], "commodity_entry": proof["entry"]})
            original = packet["context"]["pages"][0]
            weekly_inventory_review.verify_original(row, doc, original, weekly_inventory_list.overlaps(bundle["facts"]))
            with self.assertRaises(ValueError):
                weekly_inventory_review.verify_original(row, doc, original, {iid: ["peer"]})
            for candidate, context, images in ((row, page, None), (row, {**page, "text": row["quote"]}, {number: image}),
                                                ({**row, "value": "0"}, page, {number: image})):
                with self.assertRaises(ValueError):
                    request(candidate, context, images)

    def test_quantity_percentage_review_keeps_original_level_and_comparison(self):
        import pymupdf
        from .independent_review_v10 import QUANTITY_PERCENTAGE_VERSION
        from .paths import local_path, read_json
        from .quantity_percentage_review import verify_original

        manifest = ROOT / "data/agent_improvements/historical-quantity-percentage-v1-final-20261209/manifest.json"
        if not manifest.is_file():
            self.skipTest("Frozen quantity change archive unavailable")
        entry = read_json(manifest)["runs"][1]
        bundle = read_json(local_path(entry["bundle_path"]))
        iid = entry["fact_ids"][0]
        row = next(f for f in bundle["facts"] if f["item_id"] == iid)
        proof = bundle["revision_projection"]["proofs"][iid]["source_proof"]
        number = row["page_number"]
        with pymupdf.open(local_path(bundle["pdf_path"])) as doc, tempfile.TemporaryDirectory(dir=ROOT / "tmp") as folder:
            page = {"page_number": number, "text": doc[number - 1].get_text()}
            image = Path(folder) / "page.png"
            doc[number - 1].get_pixmap().save(image)

            def request(candidate, content=page, images=None):
                return prepare_review([candidate], [content], images=images, reviewer="reviewer",
                                      dependencies=_request()["context"]["source"], table_aware=True)

            packet = request(row, images={number: image})
            self.assertEqual(packet["version"], QUANTITY_PERCENTAGE_VERSION)
            source = packet["context"]["items"][iid]["quantity_percentage_source"]
            self.assertEqual(source["source_sentence"], proof["source_span"])
            self.assertEqual(source["quantity_value"] + source["quantity_unit"], proof["quantity_level"])
            self.assertIn("周环比降幅0.6%", source["same_metric_comparison"])
            verify_original(row, doc, packet["context"]["pages"][0])
            with self.assertRaises(ValueError):
                request(row)
            with self.assertRaises(ValueError):
                request(row, {**page, "text": row["quote"]}, {number: image})
            with self.assertRaises(ValueError):
                request({**row, "value": "0"}, images={number: image})
            wrong = {**row, "evidence": {**row["evidence"], "bboxes": [[0, 0, .001, .001]]}}
            with self.assertRaises(ValueError):
                verify_original(wrong, doc, packet["context"]["pages"][0])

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


    def test_product_scope_requires_the_bound_section_and_every_source_page(self):
        from .product_sentiment_list_scope import correct, PRODUCT_CONFLICT
        from .test_product_sentiment_list_scope import ProductSentimentListScopeTests

        scope = ProductSentimentListScopeTests().sample(author="王明")
        _, view = _rows()
        view.update(page_number=2, target_product="玻璃", quote="2.采购放缓",
                    statement="采购放缓，对玻璃形成利空影响。", attribution_name="王明",
                    evidence=scope["original_binding"], diagnostics=[PRODUCT_CONFLICT], price_implication="bearish")
        row = correct(view, scope)
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as folder:
            image = Path(folder) / "original-page"
            image.write_bytes(b"page image fixture")
            def assemble(candidate, proof, pages):
                return prepare_review(
                    [candidate], [{"page_number": n, "text": "原页"} for n in (1, 2)],
                    dependencies=_request()["context"]["source"], reviewer="reviewer", table_aware=True,
                    images={n: image for n in pages}, product_scopes=proof,
                )
            evidence = {row["item_id"]: scope}
            request = assemble(row, evidence, (1, 2))
            item = request["context"]["items"][row["item_id"]]
            self.assertEqual(item["product_scope_source"], scope)
            self.assertEqual(item["original_evidence"], view["evidence"])
            for candidate, proof, pages in (
                (row, None, (1, 2)), (row, evidence, (2,)),
                ({**row, "diagnostics": [*row["diagnostics"], "other"]}, evidence, (1, 2)),
                ({**row, "price_implication": "bullish"}, evidence, (1, 2)),
                (row, {row["item_id"]: {**scope, "target_product": "纯碱"}}, (1, 2)),
            ):
                with self.assertRaises(ValueError):
                    assemble(candidate, proof, pages)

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
