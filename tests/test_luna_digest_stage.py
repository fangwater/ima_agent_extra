import tempfile
from pathlib import Path
import unittest

from agent.luna_digest_stage import ROOT, run_stage


class DigestStageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="luna-stage-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.image = self.root / "page.png"; self.image.write_bytes(b"fake")
        self.input = self.root / "input.json"; self.input.write_text("{}")
        self.kw = dict(stage="test", prompt="Bounded question", schema={"type": "object", "additionalProperties": False,
            "properties": {"answer": {"type": "string"}}, "required": ["answer"]}, images=[self.image], inputs=[self.input])

    def test_return_and_zero_call_reuse_and_tamper(self):
        out = self.root / "run"
        result = run_stage(out, **self.kw, transport=lambda *a, **k: ({"answer": "x"}, {}))
        self.assertEqual(result["simulated_calls"], 1)
        self.assertFalse(result["semantic_validated"])
        again = run_stage(out, **self.kw, transport=lambda *a, **k: self.fail("retry"))
        self.assertEqual(again["new_model_calls"], 0)
        (out / "response.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            run_stage(out, **self.kw, transport=lambda *a, **k: self.fail("retry"))

    def test_failure_and_crash_do_not_retry(self):
        def failure(*a, **k):
            raise TimeoutError("simulated")
        out = self.root / "failed"
        value = run_stage(out, **self.kw, transport=failure)
        self.assertEqual(value["status"], "failed")
        self.assertTrue(run_stage(out, **self.kw, transport=lambda *a, **k: self.fail("retry"))["reused"])
        def crash(*a, **k):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            run_stage(self.root / "crash", **self.kw, transport=crash)
        with self.assertRaisesRegex(RuntimeError, "no retry"):
            run_stage(self.root / "crash", **self.kw, transport=failure)

    def test_changed_input_rejected_before_retry(self):
        out = self.root / "changed"
        run_stage(out, **self.kw, transport=lambda *a, **k: ({"answer": "x"}, {}))
        self.input.write_text('{"changed":true}')
        with self.assertRaisesRegex(ValueError, "identity"):
            run_stage(out, **self.kw, transport=lambda *a, **k: self.fail("retry"))


if __name__ == "__main__":
    unittest.main()
