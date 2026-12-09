from __future__ import annotations

import unittest

from agent.luna_digest_v2_hibor import _classify_error


class StageErrorClassificationTest(unittest.TestCase):
    def test_explicit_provider_status_wins_over_diagnostic_path(self):
        suffix = "a" * 20 + "429" + "b" * 41
        path = f"diagnostic=data/digest_v2/{suffix}/transport/2025-08-04T12:34:29.json"
        self.assertEqual(_classify_error(f"provider failed [provider_http_error; http=503]; {path}"), "transport")
        self.assertEqual(_classify_error(f"provider failed [provider_http_error; http=502]; {path}"), "transport")
        self.assertEqual(_classify_error(f"provider failed [provider_http_error; http=429]; {path}"), "rate_limit")

    def test_path_digits_alone_are_not_http_status(self):
        self.assertEqual(_classify_error("diagnostic=data/429/sample.json"), "other")
        self.assertEqual(_classify_error("diagnostic=data/503/sample.json"), "other")
        self.assertEqual(_classify_error("HTTP 429 Too Many Requests"), "rate_limit")


if __name__ == "__main__":
    unittest.main()
