import shutil
import hashlib
import json
import unittest

from agent.luna_digest_omission_execute import execute, _choose, _validate_review, _hash, _sha
from tests.test_luna_digest_omissions import OmissionWorklistTest


class OmissionExecuteTest(unittest.TestCase):
    def test_queue_skips_unreadable_and_duplicate_quote_groups(self):
        rows = [
            {"omission_id":"a", "status":"pending_semantics", "quotes":["q"], "page_number":1,
             "quote_matches":[{"matches":[{}]}], "ambiguity_flags":{"page_has_unreadable_coverage_blocker":True}},
            {"omission_id":"b", "status":"pending_semantics", "quotes":["q"], "page_number":1,
             "quote_matches":[{"matches":[{}]}], "ambiguity_flags":{}},
            {"omission_id":"c", "status":"pending_semantics", "quotes":["r"], "page_number":1,
             "quote_matches":[{"matches":[{}]}], "ambiguity_flags":{}},
        ]
        selected, mode = _choose(rows, None, 2)
        self.assertEqual([x["omission_id"] for x in selected], ["b", "c"])
        self.assertEqual(mode, "deterministic_queue")

    def test_review_requires_exact_ids_and_completeness_consistency(self):
        chosen = [{"omission_id":"o"}]
        mapping = {"o":["claim-1"]}
        with self.assertRaisesRegex(ValueError, "exactly"):
            _validate_review({"decisions":[]}, chosen, mapping)
        with self.assertRaisesRegex(ValueError, "complete omission"):
            _validate_review({"decisions":[{"omission_id":"o","completeness":"complete","reason":"unclear",
                "claims":[{"claim_key":"claim-1","decision":"uncertain"}]}]}, chosen, mapping)

    def test_fake_unresolved_run_is_zero_call_reusable_and_transport_bound(self):
        fixture = OmissionWorklistTest("test_repeated_matches_shared_page_image_context_and_reuse")
        fixture.setUp()
        out = fixture.tmp / "execution"
        calls = []
        def fake(prompt, response_schema, model, **kwargs):
            calls.append(model)
            return ({"decisions":[{"omission_id":"o-repeat","status":"unresolved","reason":"Evidence needs contextual review.","claim_keys":[]}],
                     "evidence":[],"mentions":[],"claims":[]}, {"simulation":True})
        try:
            fixture.prepare()
            first = execute(fixture.job, out, transport=fake)
            second = execute(fixture.job, out, transport=fake)
            self.assertEqual(first["status"], "simulation")
            self.assertEqual(first["model_calls"], 0)
            self.assertTrue(second["reused"])
            self.assertEqual(calls, ["gpt-6-luna"])
            with self.assertRaisesRegex(ValueError, "changed inputs/options/code"):
                execute(fixture.job, out, transport=None)
        finally:
            fixture.tearDown()

    def test_two_omission_extract_and_review_use_real_delta_mapping(self):
        fixture = OmissionWorklistTest("test_repeated_matches_shared_page_image_context_and_reuse")
        fixture.setUp()
        out = fixture.tmp / "two-stage"
        try:
            fixture.prepare()
            packet = fixture.job / "tasks.json"
            task_doc = json.loads(packet.read_text(encoding="utf-8"))
            second = dict(task_doc["tasks"][0]); second["omission_id"] = "o-second"
            second["task_id"] = "omit-second"
            task_doc["tasks"].append(second)
            packet.write_text(json.dumps(task_doc, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            manifest_path = fixture.job / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["artifacts"]["tasks.json"] = hashlib.sha256(packet.read_bytes()).hexdigest()
            manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
            (fixture.job / "manifest.sha256").write_text(hashlib.sha256(manifest_path.read_bytes()).hexdigest() + "\n", encoding="ascii")

            calls = []
            def fake(prompt, response_schema, model, **kwargs):
                calls.append(prompt)
                if len(calls) == 1:
                    return ({"decisions":[
                        {"omission_id":"o-repeat","status":"proposed","reason":"A qualitative condition is stated.","claim_keys":["c1"]},
                        {"omission_id":"o-second","status":"unresolved","reason":"This packet needs separate context.","claim_keys":[]}],
                        "evidence":[{"key":"ev1","page_number":1,"quote":"Repeated unresolved context: Price may fall if inventories rise."}],
                        "mentions":[],
                        "claims":[{"key":"c1","kind":"viewpoint","statement":"Price may fall if inventories rise.",
                            "subject_mention_ids":[],"metric_mention_ids":[],"source_ids":[],"attribution_mention_ids":[],
                            "evidence_ids":["ev1"],"field_proofs":[{"name":"statement","evidence_ids":["ev1"]}],"fields":[]}]}, {"simulation":True})
                self.assertIn("claim_ids_by_omission", prompt)
                payload = json.loads(prompt.split("\n", 1)[1])
                mapping = payload["claim_ids_by_omission"]
                return ({"decisions":[{"omission_id":oid,"completeness":"partial","reason":"Only bounded local context was reviewed.",
                    "claims":[{"claim_key":cid,"decision":"supported"} for cid in mapping[oid]]} for oid in mapping]}, {"simulation":True})

            result = execute(fixture.job, out, omission_ids=["o-repeat","o-second"], transport=fake)
            self.assertEqual(result["status"], "simulation")
            self.assertEqual(result["model_calls"], 0)
            self.assertEqual(result["transport_invocations"], 2)
            self.assertEqual(len(calls), 2)
            proposal = json.loads((out / "proposal.json").read_text(encoding="utf-8"))
            self.assertEqual(len(proposal["additions"]["claims"]), 1)
            self.assertFalse(result["admission_allowed"])
        finally:
            fixture.tearDown()

    def test_recover_saved_actual_extraction_without_second_extract_call(self):
        fixture = OmissionWorklistTest("test_repeated_matches_shared_page_image_context_and_reuse")
        fixture.setUp()
        old = fixture.tmp / "old-failed"
        new = fixture.tmp / "recovered"
        try:
            fixture.prepare()
            task = json.loads((fixture.job / "tasks.json").read_text(encoding="utf-8"))["tasks"][0]
            opts = {"ids":["o-repeat"],"max_tasks":2,"review":True,"transport":"structured_cli"}
            old_identity = {"version":"luna-digest-omission-execute-v1","worklist_manifest_sha256":_sha(fixture.job/"manifest.json"),"dependencies":{},"options":opts}
            request = {"identity":old_identity,"stage":"extract","model":"gpt-6-luna","reasoning_effort":"medium","timeout":300,
                       "images":[{"path":str(fixture.job/task["page_image"]["path"]),"sha256":_sha(fixture.job/task["page_image"]["path"])}]}
            request["request_sha256"] = _hash(request)
            raw = {"decisions":[{"omission_id":"o-repeat","status":"unresolved","reason":"Context insufficient.","claim_keys":[]}],"evidence":[],"mentions":[],"claims":[]}
            meta = {"requested_model":"gpt-6-luna","usage":{"input_tokens":10,"output_tokens":5},"transport_diagnostic":{"tool_call_count":0,"tool_call_count_exact":True,"tool_audit_complete":True,"tool_policy":"forbid","tool_policy_violation":False,"turn_completed":True}}
            response_record = {"response":raw,"meta":meta,"transport_mode":"structured_cli","request_sha256":request["request_sha256"],"response_sha256":_hash(raw)}
            for rel, value in (("extract/request.json",request),("extract/response.json",response_record),
                               ("extract/reservation.json",{"status":"awaiting_model","reserved_calls":1,"request_sha256":request["request_sha256"]}),
                               ("extract/diagnostics.json",{"type":"ValueError","message":"merge failed","review_call":0})):
                path = old / rel; path.parent.mkdir(parents=True,exist_ok=True); path.write_text(json.dumps(value,ensure_ascii=False,sort_keys=True,indent=2)+"\n",encoding="utf-8")
            before = {str(p):_sha(p) for p in old.rglob("*") if p.is_file()}
            result = execute(fixture.job,new,omission_ids=["o-repeat"],recover_extract_from=old)
            self.assertEqual(result["status"],"needs_semantic_work")
            self.assertEqual(result["model_calls"],0)
            self.assertEqual(result["prior_extraction_calls"],1)
            self.assertEqual(result["new_extraction_calls"],0)
            self.assertEqual(before,{str(p):_sha(p) for p in old.rglob("*") if p.is_file()})
            response_path = new / "extract/response.json"
            old_response_path = old / "extract/response.json"
            self.assertEqual(response_path.read_bytes(),old_response_path.read_bytes())
            response_bytes = old_response_path.read_bytes()
            broken = json.loads(response_bytes); broken["response_sha256"] = "0" * 64
            old_response_path.write_text(json.dumps(broken),encoding="utf-8")
            with self.assertRaisesRegex(ValueError,"response/reservation binding"):
                execute(fixture.job,fixture.tmp/"bad-recovery",omission_ids=["o-repeat"],recover_extract_from=old)
            old_response_path.write_bytes(response_bytes)
        finally:
            fixture.tearDown()


if __name__ == "__main__": unittest.main()
