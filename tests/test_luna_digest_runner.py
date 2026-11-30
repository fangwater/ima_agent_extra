import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pymupdf

from agent import luna_digest_runner as runner
from agent.luna_digest_tools import PdfEvidenceTools


class FakeTools:
    def __init__(self, digest, output_dir):
        self.calls = []; self.source_sha256 = digest; self.output_dir = output_dir
    def dispatch(self, name, args):
        self.calls.append((name, args))
        result = {"source_sha256": self.source_sha256, "quote": "上周开工率54.51%（+2.7）"}
        if name == "get_region":
            image = Path(self.output_dir) / "fake-review-page.png"
            image.write_bytes(b"fake png bytes")
            result["image"] = {"path": image.name}
        return result


class LunaDigestRunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=runner.ROOT / "tmp")
        self.base = Path(self.tmp.name)
        self.pdf = self.base / "source.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((72, 72), "Weekly operating rate 54.51 percent plus 2.7")
        doc.save(self.pdf)
        doc.close()
        self.digest = hashlib.sha256(self.pdf.read_bytes()).hexdigest()
        self.candidate = {"schema_version": "1.0", "run_id": "fixture", "pdf_sha256": self.digest,
            "evidence": [{"id": "e1", "page_number": 1, "quote": "上周开工率54.51%（+2.7）"}],
            "mentions": [], "sources": [], "claims": [{"id": "c1", "kind": "observed",
            "statement": "上周开工率变化", "evidence_ids": ["e1"],
            "field_evidence": {"measure_type": ["e1"], "value": ["e1"], "unit": ["e1"], "raw_value_text": ["e1"]},
            "measure_type": "rate_change", "value": "2.7", "unit": "个百分点",
            "raw_value_text": "54.51%（+2.7）", "comparison_kind": "unknown",
            "comparison_basis_text": None, "period_text": "上周", "direction": "up"}]}
        self.document = {"sha256": self.digest, "page_count": 1, "run_id": "fixture"}
        self._write("candidate.json", self.candidate)
        self._write("document.json", self.document)
        self.job = runner.LunaDigestJob.create(self.base / "candidate.json", self.base / "document.json",
            self.pdf, self.base / "job")
        self.tools = FakeTools(self.digest, self.base)

    def tearDown(self): self.tmp.cleanup()

    def _write(self, name, data):
        (self.base / name).write_text(json.dumps(data))

    @staticmethod
    def patch_answer():
        return {"action": "final", "tool": None,
            "arguments": {"page": None, "query": None, "page_start": None, "page_end": None, "bbox": None, "context_blocks": None},
            "patches": [{"claim_id": "c1", "field": "raw_value_text", "value": "2.7", "evidence_ids": ["e1"]}],
            "verdict": "needs_review", "issues": [], "reason": ""}

    @staticmethod
    def review_answer(verdict="accept"):
        return {"action": "final", "tool": None,
            "arguments": {"page": None, "query": None, "page_start": None, "page_end": None, "bbox": None, "context_blocks": None},
            "patches": [], "verdict": verdict, "issues": [], "reason": "scoped review"}

    def transport_from(self, responses, seen=None):
        def fake(prompt, schema, model, **kwargs):
            if seen is not None: seen.append((model, kwargs))
            return responses.pop(0), {"usage": {"input_tokens": 10, "output_tokens": 4}}
        return fake

    def test_budget_blocks_new_model_call(self):
        checkpoint = json.loads(self.job.checkpoint_path.read_text())
        checkpoint["budgets"]["max_model_calls"] = 1
        runner.write_json(self.job.checkpoint_path, checkpoint)
        with patch.object(runner, "validate_patched", side_effect=lambda p, d: p):
            with self.assertRaisesRegex(RuntimeError, "model_calls budget exhausted"):
                self.job.run(transport=self.transport_from([self.patch_answer()]), evidence_tools=self.tools)
        state = self.job.inspect()
        self.assertEqual(state["usage"]["model_calls"], 1)
        self.assertEqual(state["status"], "tool_result_saved")

    def test_prompt_requires_source_image_and_exact_scalar_carrier(self):
        context = {"scope": {"claims": {"c1": {"fields": ["raw_value_text"]}}}}
        no_image = runner._prompt("patch", context, self.document, [])
        self.assertIn("第一步必须返回get_region工具action", no_image)
        self.assertIn("bbox=[0,0,1,1]", no_image)
        self.assertIn("未使用的arguments字段必须为null", no_image)
        self.assertIn("单个原候选evidence.quote内的原始连续子串", no_image)
        self.assertIn("Decimal数值必须等于claim现有scalar value", no_image)
        self.assertIn("不可加括号", no_image)
        self.assertIn("raw_value_text=null", no_image)
        with_image = runner._prompt("patch", context, self.document,
            [{"image": {"path": "page-0001.png"}}])
        self.assertIn("宿主已提供原页image", with_image)
        self.assertNotIn("第一步必须返回get_region工具action", with_image)

    def test_pause_after_tool_result_resumes_without_repeating_call(self):
        tool_action = {"action": "tool", "tool": "find_text", "arguments": {
            "page": None, "query": "价格", "page_start": 1, "page_end": 1, "bbox": None, "context_blocks": None},
            "patches": [], "verdict": "needs_review", "issues": [], "reason": ""}
        tools = self.tools
        with patch.object(runner, "validate_patched", side_effect=lambda p, d: p):
            paused = self.job.run(transport=self.transport_from([tool_action]), evidence_tools=tools,
                                  stop_after="tool_result_saved")
            self.assertEqual(paused["status"], "tool_result_saved")
            final = self.job.run(transport=self.transport_from([self.patch_answer(), self.review_answer()]), evidence_tools=tools, resume=True)
        self.assertEqual(len(tools.calls), 2)
        self.assertEqual([name for name, _ in tools.calls], ["find_text", "get_region"])
        self.assertEqual(final["status"], "reviewed")
        self.assertFalse(final.get("admission", True))
        checkpoint = json.loads(self.job.checkpoint_path.read_text())
        self.assertEqual(checkpoint["usage"]["model_calls"], 3)
        self.assertEqual(checkpoint["usage"]["tokens"]["calls"][0]["input_tokens"], 10)

    def test_checkpoint_tampering_rejected(self):
        checkpoint = json.loads(self.job.checkpoint_path.read_text())
        checkpoint["candidate"]["claims"][0]["unit"] = "USD"
        runner.write_json(self.job.checkpoint_path, checkpoint)
        with self.assertRaisesRegex(ValueError, "tampering"):
            self.job.run(transport=self.transport_from([]))

    def test_unknown_tool_rejected_and_job_terminal(self):
        unknown = {"action": "tool", "tool": "shell", "arguments": {
            "page": None, "query": None, "page_start": None, "page_end": None, "bbox": None, "context_blocks": None},
            "patches": [], "verdict": "needs_review", "issues": [], "reason": ""}
        with self.assertRaisesRegex(ValueError, "unknown or malformed"):
            self.job.run(transport=self.transport_from([unknown]), evidence_tools=self.tools)
        self.assertEqual(self.job.inspect()["status"], "failed")

    def test_out_of_scope_patch_is_rejected_by_wire(self):
        invalid = self.patch_answer()
        invalid["patches"][0]["field"] = "unit"
        with self.assertRaisesRegex(ValueError, "not authorized"):
            self.job.run(transport=self.transport_from([invalid]), evidence_tools=self.tools)

    def test_provider_failure_is_not_retried_and_model_is_luna(self):
        seen = []
        def fail(prompt, schema, model, **kwargs):
            seen.append((model, kwargs)); raise TimeoutError("offline fake")
        with self.assertRaises(TimeoutError): self.job.run(transport=fail)
        with self.assertRaisesRegex(RuntimeError, "terminal"):
            self.job.run(transport=self.transport_from([]))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], "gpt-6-luna")
        self.assertTrue(seen[0][1]["forbid_tools"])

    def test_review_rejection_never_passes_scoped_review(self):
        with patch.object(runner, "validate_patched", side_effect=lambda p, d: p):
            result = self.job.run(transport=self.transport_from([self.patch_answer(), self.review_answer("reject")]), evidence_tools=self.tools)
        self.assertEqual(result["status"], "needs_review")
        self.assertFalse(result["admission"])
        self.assertEqual(result["scope_kind"], "patch_only")

    def test_reviewed_replay_is_read_only_with_real_pdf_tools(self):
        real_tools = PdfEvidenceTools(self.pdf, self.digest, output_dir=self.base / "real-tools")
        seen = []
        transport = self.transport_from([self.patch_answer(), self.review_answer()], seen)
        with patch.object(runner, "validate_patched", side_effect=lambda p, d: p):
            result = self.job.run(transport=transport, evidence_tools=real_tools)
            calls_before = result["usage"]["model_calls"]
            event_count = len(json.loads(self.job.checkpoint_path.read_text())["events"])
            replayed = self.job.run(replay=True, resume=True)
        self.assertEqual(result["status"], "reviewed")
        self.assertEqual(replayed["status"], "reviewed")
        self.assertEqual(replayed["usage"]["model_calls"], calls_before)
        self.assertEqual(len(json.loads(self.job.checkpoint_path.read_text())["events"]), event_count)
        self.assertTrue(seen[-1][1]["image_paths"])
        self.assertFalse(replayed["admission"])

    def test_fabricated_reviewed_status_rejected(self):
        checkpoint = json.loads(self.job.checkpoint_path.read_text())
        checkpoint.update({"status": "reviewed", "scope_kind": "patch_only", "admission": False,
                           "review": {"verdict": "accept", "issues": [], "reason": ""}})
        runner.write_json(self.job.checkpoint_path, checkpoint)
        with self.assertRaisesRegex(ValueError, "journal"):
            self.job.run(transport=self.transport_from([]), resume=True)

    def test_orphan_response_cannot_be_consumed(self):
        response = self.patch_answer()
        runner._atomic_event(json.loads(self.job.checkpoint_path.read_text()), "patch_response_saved",
            {"response": response, "response_sha256": runner._hash(response), "meta": {}})
        with self.assertRaisesRegex(ValueError, "unbound model response"):
            self.job.run(transport=self.transport_from([]), resume=True)

    def test_changed_pdf_source_is_rejected(self):
        self.pdf.write_bytes(self.pdf.read_bytes() + b"changed")
        with self.assertRaisesRegex(ValueError, "pinned source file changed: pdf_path"):
            self.job.run(transport=self.transport_from([]))

    def test_changed_runner_code_signature_is_rejected(self):
        checkpoint = json.loads(self.job.checkpoint_path.read_text())
        checkpoint["code_sha256"]["runner"] = "0" * 64
        runner.write_json(self.job.checkpoint_path, checkpoint)
        with self.assertRaisesRegex(ValueError, "source version changed"):
            self.job.run(transport=self.transport_from([]))


if __name__ == "__main__": unittest.main()
