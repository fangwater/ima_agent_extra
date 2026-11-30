import json
import tempfile
from pathlib import Path
import unittest

from agent.luna_digest_flag_review import ROOT, review_flags, _sha


class FlagReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="field-review-")
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "review"
        base = ROOT / "data/agent_improvements/20261114-initial-batch"
        self.projection = base / "recovered/oil/pages/0001/projection.json"
        self.document = base / "runs/oil/pages/0001/document.json"
        self.image = base / "runs/oil/pages/0001/page.png"

    @staticmethod
    def response(prompt, schema, model, **kwargs):
        context = json.loads(prompt.split("\n", 1)[1])
        return {"decisions": [{"question_id": r["question_id"], "decision": "uncertain", "reason": "Simulation only"} for r in context]}, {}

    def test_field_review_reuses_without_rewriting_original_projection(self):
        before = _sha(self.projection)
        result = review_flags(self.projection, self.document, self.image, self.out, transport=self.response)
        self.assertEqual(result["simulated_calls"], 1)
        self.assertFalse(result["candidate_modified"])
        again = review_flags(self.projection, self.document, self.image, self.out,
            transport=lambda *a, **k: self.fail("duplicate call"))
        self.assertEqual(again["new_model_calls"], 0)
        self.assertEqual(before, _sha(self.projection))
        (self.out / "response.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "artifact changed"):
            review_flags(self.projection, self.document, self.image, self.out, transport=self.response)

    def test_invalid_question_map_consumes_reservation_and_never_retries(self):
        with self.assertRaisesRegex(ValueError, "each exact question"):
            review_flags(self.projection, self.document, self.image, self.out,
                transport=lambda *a, **k: ({"decisions": []}, {}))
        with self.assertRaises(FileExistsError):
            review_flags(self.projection, self.document, self.image, self.out, transport=self.response)


if __name__ == "__main__":
    unittest.main()
