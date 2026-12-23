from pathlib import Path
import json
import tempfile
from types import SimpleNamespace as NS
import unittest

from agent.claude_transport import structured_claude
from agent.models import ModelOutputError
from agent.paths import ROOT

SCHEMA = {"type": "object", "properties": {"name": {"type": "string", "minLength": 1}},
          "required": ["name"], "additionalProperties": False}


class FakeClient:
    def __init__(self, text, stop_reason="end_turn"):
        self.message = NS(
            model="claude-haiku-5-5", stop_reason=stop_reason, content=[NS(type="text", text=text)],
            usage=NS(input_tokens=10, cache_read_input_tokens=5, cache_creation_input_tokens=2,
                     output_tokens=7, output_tokens_details=NS(thinking_tokens=3)))
        self.messages = self

    def with_options(self, **_):
        return self

    def stream(self, **request):
        self.request = request
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def __iter__(self):
        return iter(())

    def get_final_message(self):
        return self.message


class ClaudeTransportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def call(self, client):
        return structured_claude("固定说明\nInput JSON follows:\n{\"a\":1}", SCHEMA, "claude-haiku-5-5",
                                 reasoning_effort="high", diagnostic_dir=self.dir, client=client)

    def test_success_splits_static_prompt_and_counts_all_input(self):
        client = FakeClient('{"name": "铜"}')
        payload, meta = self.call(client)
        self.assertEqual(payload, {"name": "铜"})
        self.assertEqual(meta["usage"], {"input_tokens": 17, "cached_input_tokens": 5, "cache_write_input_tokens": 2,
                                         "output_tokens": 7, "reasoning_output_tokens": 3})
        self.assertEqual(client.request["system"][0]["text"], "固定说明")
        self.assertEqual(client.request["messages"][0]["content"][0]["text"], '{"a":1}')
        self.assertNotIn("minLength\":", json.dumps(client.request["output_config"]))

    def test_original_schema_limits_and_incomplete_output_are_rejected(self):
        for client, category in (
            (FakeClient('{"name": ""}'), "invalid_json_output"),
            (FakeClient("not json"), "invalid_json_output"),
            (FakeClient('{"name": "铜"}', "max_tokens"), "incomplete_turn"),
            (FakeClient('{"name": "铜"}', "refusal"), "incomplete_turn"),
        ):
            with self.subTest(category=category), self.assertRaises(ModelOutputError) as caught:
                self.call(client)
            self.assertEqual(caught.exception.diagnostic["category"], category)


if __name__ == "__main__":
    unittest.main()
