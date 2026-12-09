import json
from copy import deepcopy
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from . import scoped_price_patch_origin as origin
from .luna_digest_initial import _hash


class ScopedPricePatchOriginTests(TestCase):
    def test_price_revision_identity_includes_the_projected_review_reason(self):
        from . import historical_qualified_price_outlook as revision
        from .luna_digest_v2_store import compute_run_id
        row = {"item_id": "view-1", "review_status": "needs_code_repair", "diagnostics": [],
               "direction": "up", "price_direction": "up", "price_implication": "bullish"}
        control = {**row, "item_id": "view-2", "review_status": "code_validated"}
        parent = {"pdf_sha256": "a" * 64, "version": "test", "model": "archived", "views": [row, control],
                  "repair_needed": [row], "counts": {"views_code_validated": 2}, "usage": {}}
        receipt = {"route_path": "route.json", "route_sha256": "1" * 64, "source_proof": {},
                   "extraction_receipt": {}, "edition_scope": {}}
        with (patch.object(revision, "local_path", return_value=Path("parent.json")),
              patch.object(revision, "relative", return_value="parent.json"),
              patch.object(revision, "read_json", return_value=parent),
              patch.object(revision, "sha256", return_value="2" * 64),
              patch.object(revision, "preview", return_value=("printed_direction_and_magnitude_bound", receipt)),
              patch.object(revision, "build_template_statement", return_value="same"),
              patch.object(revision, "project_bound_outlook", side_effect=[
                  {**row, "review_reason": reason} for reason in ("conflict", "remaining_fields", "remaining_fields")
              ])):
            first, second, repeat = (revision.project("parent.json", compute_run_id(parent), ["view-1"])
                                     for _ in range(3))
        self.assertNotEqual(compute_run_id(first), compute_run_id(second))
        self.assertEqual(second, repeat)
        self.assertEqual(second["counts"]["views_code_validated"], 1)
        self.assertEqual(second["counts"]["repair_needed"], 1)

    def test_only_three_documented_price_fields_can_be_restored(self):
        from .historical_qualified_price_outlook import _restored_fields

        source = {"printed_direction": "up"}
        raw = {"direction": "up", "price_direction": "up", "price_implication": "bullish", "metric_direction": "up"}
        patched = {"direction": "flat", "price_direction": "flat", "price_implication": "neutral", "metric_direction": "flat"}
        changes = {k: {"from": value, "to": patched[k]} for k, value in raw.items()}
        trace = {"original_fields": raw, "patch_field_changes": changes}
        self.assertEqual(_restored_fields(patched, source, trace),
                         {"direction": "up", "price_direction": "up", "price_implication": "bullish"})
        for tampered in ({"original_fields": {**raw, "price_direction": "down"}},
                         {"patch_field_changes": {**changes, "direction": {"from": "range", "to": "flat"}}}):
            with self.assertRaises(ValueError):
                _restored_fields(patched, source, {**trace, **tampered})

    def archives(self):
        prompt = "Original scoped patch\nInput JSON follows:\n" + json.dumps({"items": [{"item_id": "old"}]})
        body = {"stage": "scoped_view_patch", "version": "test-version", "simulation": False,
                "images": [], "prompt_sha256": _hash(prompt)}
        key = _hash(body)
        return {"request.json": {**body, "prompt": prompt, "request_sha256": key},
                "receipt.json": {"stage": body["stage"], "version": body["version"], "request_sha256": key,
                                 "status": "returned", "response": {"patches": [{"item_id": "old"}]}}}

    def check(self, docs):
        def read(path):
            return deepcopy(docs[path.name]), _hash(docs[path.name])
        with (patch.object(origin, "_read_archive", side_effect=read),
              patch.object(origin, "local_path", side_effect=lambda p: p),
              patch.object(origin, "relative", return_value="stages/view-patch-0")):
            return origin._patch_stage(Path("stages/view-patch-0"), "test-version")

    def test_patch_prompt_request_and_receipt_are_bound_to_the_same_run(self):
        docs = self.archives()
        inputs, outputs, source = self.check(docs)
        self.assertEqual(inputs, outputs)
        self.assertEqual(source["request_sha256"], docs["request.json"]["request_sha256"])
        for file, field, invalid in (("request.json", "prompt", "edited"), ("request.json", "simulation", True),
                                     ("receipt.json", "request_sha256", "other request"),
                                     ("receipt.json", "version", "previous")):
            broken = deepcopy(docs)
            broken[file][field] = invalid
            with self.subTest(file=file, field=field), self.assertRaises(ValueError):
                self.check(broken)
