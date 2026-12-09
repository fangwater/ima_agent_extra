"""A proposed revision needs review of the revised claim, with its own evidence."""
import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from .historical_scoped_patch_review import OLD_REASON, project, replay
from .luna_digest_initial import _hash
from .luna_digest_v2_batch import document_job_dir, version_jobs_dir
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_runner import TEXT_VIEWS_VERSION, resolve_runner_models
from .luna_digest_v2_store import compute_run_id
from .paths import ROOT, read_json, relative, sha256, write_json
from .prepare_scoped_patch_reviews import _prepare_pdf
from .scoped_patch_review_policy import KEY, REASON, VERSION, pinned


def stage_response(directory, name, stage, payload, response, status="returned"):
    prompt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    req = {"version":"fixture", "stage":stage, "model":"fixture",
           "simulation":False, "prompt_sha256":_hash(prompt)}
    path = directory / "stages" / name
    digest = _hash(req)
    write_json(path / "request.json", {**req, "prompt":prompt, "request_sha256":digest})
    write_json(path / "receipt.json", {"request_sha256":digest, "version":"fixture",
                                       "stage":stage, "status":status, "response":response})


class ScopedPatchAdmissionTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.source = self.work / "origin"
        pdf = self.work / "original.pdf"
        pdf.write_bytes(b"frozen test source")
        self.sha = sha256(pdf)
        statements = ("如果BR跌破有效支撑，建议BR择机买入看跌期权。", "可卖出虚值看跌期权")
        self.rows, outcomes, inputs, patches = [], [], [], []
        for index, statement in enumerate(statements):
            raw = {"statement":statement, "quote":statement, "target_product":("丁二烯橡胶","白银")[index],
                   "strategy_action":"buy" if index == 0 else "sell"}
            previous = {**raw, "strategy_action":"none"}
            old = stable_item_id("v2-view", self.sha, 1, previous)
            iid = stable_item_id("v2-view", self.sha, 1, raw)
            self.rows.append({**raw, "item_id":iid, "page_number":1, "review_status":"verified",
                              "review_reason":OLD_REASON, "diagnostics":[], "evidence":{"matched_text":statement}})
            inputs.append({"item_id":old, "view":previous, "page_number":1})
            patches.append({"item_id":old, "patched_view":raw})
            outcomes.append({"item_id":old, "patched_item_id":iid, "status":"verified"})
        self.parent = {"model":"fixture", "version":"fixture", "admission_mode":"reviewed",
                       "facts":[], "views":self.rows, "counts":{"views_verified":2}, "usage":{},
                       "view_patch_outcomes":outcomes, "pdf_sha256":self.sha, "pdf_path":relative(pdf)}
        self.rid = compute_run_id(self.parent)
        self.path = self.source / "bundle.json"
        write_json(self.path, self.parent)
        write_json(self.source / "route.json", {"pdf_sha256":self.sha})
        self.patch = patches
        stage_response(self.source,"view-patch-0","scoped_view_patch",{"items":inputs},{"patches":patches})
        self.review(self.source, [row["item_id"] for row in inputs])
        self.ids = [row["item_id"] for row in self.rows]

    def review(self, folder, ids, status="returned"):
        stage_response(folder,"review-batch-0","review_batch_0",
                       {"pages":[], "items":[{"item_id":iid} for iid in ids]},
                       {"decisions":[{"item_id":iid,"decision":"needs_revision"} for iid in ids]}, status)

    def prepare(self, actors=(), alternate=()):
        rows = [{"item_id":iid,"pdf_sha256":self.sha,"run_id":self.rid,"bundle_path":relative(self.path),
                 "report_date":"2026-11-03"} for iid in self.ids]
        runs = [(self.rid,relative(self.path),"fixture","fixture","reviewed",self.parent["pdf_path"])]
        return _prepare_pdf(self.work / "preview", rows, runs, set(actors), alternate, "test-snapshot")

    def test_only_admission_changes_and_replay_requires_all_frozen_stages(self):
        entry, rejected = self.prepare()
        self.assertEqual(rejected, [])
        child = read_json(ROOT / entry["bundle_path"])
        self.assertEqual(child, replay(child))
        self.assertEqual(child["counts"]["views_verified"], 0)
        for old, new in zip(self.rows, child["views"]):
            self.assertEqual({**old, "review_status":"review_required","review_reason":REASON}, new)
        meta = child["revision_projection"]
        scope_path = ROOT / meta["scope_path"]
        original = read_json(scope_path)
        for mutate in ("drop", "swap", "repeat"):
            scope = deepcopy(original)
            refs = scope["ordinary_reviews"]
            if mutate == "drop":
                refs.clear()
            elif mutate == "swap":
                refs[0]["receipt"] = refs[0]["request"]
            else:
                refs.append(refs[0])
            write_json(scope_path, scope)
            with self.subTest(mutate=mutate), self.assertRaises(ValueError):
                project(self.path,self.rid,scope_path,sha256(scope_path),self.ids)
        write_json(scope_path, original)
        stage_response(self.source,"review-batch-1","review_batch_1",{"pages":[],"items":[]},{"decisions":[]})
        self.assertEqual(child, replay(child))
        proposal = self.source / "stages/view-patch-0/receipt.json"
        initial = read_json(proposal)
        changed = deepcopy(initial)
        changed["response"]["patches"][0]["patched_view"]["target_product"]="锌"
        write_json(proposal, changed)
        with self.assertRaises(ValueError):
            replay(child)
        write_json(proposal, initial)
        (self.work / "original.pdf").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"original report"):
            replay(child)

    def test_protects_reviewed_equivalents_and_operator_decisions_per_item(self):
        alternative = self.work / "alt" / self.sha
        alt = deepcopy(self.parent)
        alt["version"] = "alternate"
        alt["views"][0]["item_id"] = "other-id"
        write_json(alternative / "bundle.json",alt)
        self.review(alternative, ["other-id"])
        entry, rejected = self.prepare(alternate=[alternative.parent])
        self.assertEqual(entry["item_ids"], self.ids[1:])
        self.assertEqual([r["item_id"] for r in rejected], self.ids[:1])
        self.review(alternative,self.ids[:1])
        entry, rejected = self.prepare(alternate=[alternative.parent])
        self.assertEqual(entry["item_ids"], self.ids[1:])
        # A failed transport without a decision for either view cannot approve it.
        self.review(alternative, ["other-submission"], status="failed")
        entry, rejected = self.prepare(alternate=[alternative.parent])
        self.assertEqual(set(entry["item_ids"]), set(self.ids))
        original_id = self.parent["view_patch_outcomes"][0]["item_id"]
        entry, rejected = self.prepare(actors={original_id})
        self.assertEqual(entry["item_ids"], self.ids[1:])
        entry, rejected = self.prepare(actors={self.rid})
        self.assertIsNone(entry)
        self.assertEqual(len(rejected), 2)

    def test_replay_checks_frozen_archive_and_patch_content_address(self):
        entry, _ = self.prepare()
        child = read_json(ROOT / entry["bundle_path"])
        self.parent["views"][0]["horizon_bucket"] = "long_term"
        write_json(self.path, self.parent)
        with self.assertRaisesRegex(ValueError,"changed"):
            replay(child)
        self.patch[0]["patched_view"]["statement"]="更改后无对应条目"
        receipt = self.source / "stages/view-patch-0/receipt.json"
        raw = read_json(receipt)
        raw["response"]["patches"] = self.patch
        write_json(receipt,raw)
        entry, rejected = self.prepare()
        self.assertEqual(entry["item_ids"], self.ids[1:])
        self.assertEqual([r["item_id"] for r in rejected], self.ids[:1])

    def test_publication_protects_operator_and_later_reviews_without_changing_replay(self):
        from .scoped_patch_publication_guard import check_live_scope

        entry, _ = self.prepare()
        child = read_json(ROOT / entry["bundle_path"])
        meta = child["revision_projection"]

        def connection(operators):
            db = Mock()
            db.execute.side_effect = ([{"run_id":self.rid, "bundle_path":relative(self.path)}],
                                      [], [{"entity_id":iid} for iid in operators])
            return db

        check_live_scope(connection(["unrelated-item"]), meta, self.parent, lock=True)
        with self.assertRaisesRegex(ValueError,"operator decision"):
            check_live_scope(connection([self.ids[1]]), meta, self.parent, lock=True)
        self.review(self.source, self.ids)
        with self.assertRaises(ValueError):
            replay(child)
        stage_response(self.source,"review-batch-1","review_batch_1",{"pages":[],"items":[]},{"decisions":[]})
        with self.assertRaisesRegex(ValueError,"additional or missing review"):
            check_live_scope(connection([]), meta, self.parent, lock=True)

    def test_old_extraction_directory_and_inconsistent_version(self):
        spec = resolve_runner_models(backend="rust_http")
        previous = TEXT_VIEWS_VERSION.removesuffix("+" + VERSION)
        self.assertNotEqual(previous, TEXT_VIEWS_VERSION)
        old = version_jobs_dir(self.work, previous, spec) / self.sha
        write_json(old / "stages/text-views-chunk-0/request.json", {"stage":"extract_text-views-chunk-0"})
        self.assertEqual(document_job_dir(self.work,TEXT_VIEWS_VERSION,spec,self.sha),old)
        self.assertNotEqual(document_job_dir(self.work,TEXT_VIEWS_VERSION,spec,self.sha,resume_previous=False),old)
        for fields, versions in (({},[VERSION]),({KEY:VERSION},[]),({KEY:"unknown"},["unknown"])):
            with self.assertRaises(ValueError):
                pinned(fields,versions)
