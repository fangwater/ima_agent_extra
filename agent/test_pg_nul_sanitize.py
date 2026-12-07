"""Regression tests for NUL-byte and UTF-16 surrogate sanitization before PostgreSQL writes."""
import unittest

from agent.paths import sanitize_pg_value, sanitize_utf8_text


class TestPgNulSanitize(unittest.TestCase):
    def test_strips_nul_bytes_from_pdf_quotes(self) -> None:
        raw = "国内部分主\x00营炼厂有降负预期 • 价格： \x00 本周甲醇3364元/吨"
        clean = sanitize_utf8_text(raw)
        self.assertNotIn("\x00", clean)
        self.assertEqual(clean, "国内部分主营炼厂有降负预期 • 价格：  本周甲醇3364元/吨")

    def test_replaces_lone_surrogates_and_strips_nul(self) -> None:
        raw = "黄金\ud83d周报\x00测试"
        clean = sanitize_utf8_text(raw)
        self.assertNotIn("\x00", clean)
        clean.encode("utf-8")
        self.assertIn("黄金", clean)
        self.assertIn("周报测试", clean)

    def test_recursive_bundle_sanitization_preserves_types(self) -> None:
        bundle = {
            "pdf_sha256": "a" * 64,
            "page_count": 35,
            "score": -0.75,
            "flag": True,
            "none_val": None,
            "views": [
                {
                    "quote": "主\x00营炼厂",
                    "evidence": {"bboxes": [[0.1, 0.2, 0.3, 0.4]], "snippet": "A\x00B"},
                }
            ],
        }
        cleaned = sanitize_pg_value(bundle)
        self.assertEqual(cleaned["page_count"], 35)
        self.assertEqual(cleaned["score"], -0.75)
        self.assertIs(cleaned["flag"], True)
        self.assertIsNone(cleaned["none_val"])
        self.assertEqual(cleaned["views"][0]["quote"], "主营炼厂")
        self.assertEqual(cleaned["views"][0]["evidence"]["snippet"], "AB")
        self.assertEqual(cleaned["views"][0]["evidence"]["bboxes"], [[0.1, 0.2, 0.3, 0.4]])


if __name__ == "__main__":
    unittest.main()
