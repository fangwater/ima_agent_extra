import hashlib
import unittest
from pathlib import Path

import pymupdf

from agent.legacy_byline_roles import non_author_source_role


class LegacyRoleTests(unittest.TestCase):
    def test_normal_identity_refresh_uses_source_role(self):
        import json
        import tempfile
        from agent.luna_digest_v2_labels import extract_report_identity
        from agent.paths import ROOT

        path = "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-11/2025-11-24/201a9070a997d3f206acf6175ecda7a0.pdf"
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp:
            cache = Path(temp) / "identities.json"
            cache.write_text(json.dumps({sha: {
                "identity_version": None, "institution": "新世纪期货",
                "analyst_name": "交易提示", "analyst_cert": None,
                "author_display": "新世纪期货 · 交易提示", "byline_evidence": None,
            }}, ensure_ascii=False))
            result = extract_report_identity(
                path, sha, title="20251124_新世纪期货_交易提示.pdf",
                cache_path=cache, persist_file_cache=False)
        self.assertIsNone(result["analyst_name"])
        self.assertEqual(result["byline_evidence"]["legacy_source_role"]["role"], "report_title")

        closing_path = "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-10/2026-10-12/a94f435d1f5e0457554e6aeb97f2b0b2.pdf"
        closing_sha = hashlib.sha256(Path(closing_path).read_bytes()).hexdigest()
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp:
            cache = Path(temp) / "identities.json"
            cache.write_text(json.dumps({closing_sha: {
                "identity_version": None, "institution": "国贸期货",
                "analyst_name": "感谢观看", "analyst_cert": "F03131200/Z0024180",
                "author_display": "国贸期货 · 感谢观看", "byline_evidence": None,
            }}, ensure_ascii=False))
            result = extract_report_identity(
                closing_path, closing_sha, title="20261012_国贸期货_铅周度数据点评.pdf",
                cache_path=cache, persist_file_cache=False)
        self.assertIsNone(result["analyst_name"])
        self.assertIsNone(result["analyst_cert"])
        self.assertEqual(result["byline_evidence"]["unlinked_legacy_credential"],
                         "F03131200/Z0024180")

    def test_source_roles_from_actual_legacy_failures(self):
        cases = (
            ("交易提示", "report_title", "76b1c42d47d1", "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-11/2025-11-24/201a9070a997d3f206acf6175ecda7a0.pdf", "20251124_新世纪期货_交易提示.pdf"),
            ("合成胶", "product_heading", "2c524210b7fb", "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-09/2026-09-29/0ca62e5c1bcf2f555d399d2fe1236952.pdf", "20260929_宝城期货_橡胶早报.pdf"),
            ("复核确认", "review_heading", "9f911cfd5dbc", "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-11/2026-11-26/634c3516135905cb56891894ed81a427.pdf", "20261126_上海东亚期货_驭龙量化评估报告.pdf"),
            ("免责条款", "disclosure_heading", "96380977dd27", "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-05/2026-05-25/b5ff16d122056bc76841341489a03025.pdf", "20260525_安粮期货_安粮观市.pdf"),
            ("感谢观看", "closing_page", "907a02975d93", "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-11/2026-11-24/a9670ab653cfd04e4a58aa65092dec52.pdf", "20261124_国贸期货_地缘政治新阶段与全球能化行业变局.pdf"),
        )
        for value, expected, prefix, path, title in cases:
            with self.subTest(value=value):
                raw = Path(path).read_bytes()
                self.assertTrue(hashlib.sha256(raw).hexdigest().startswith(prefix))
                with pymupdf.open(stream=raw, filetype="pdf") as doc:
                    numbers = list(dict.fromkeys([0, min(1, len(doc)-1), len(doc)-1]))
                    pages = [doc[i].get_text("text") for i in numbers]
                proof = non_author_source_role(value, title, pages, [i+1 for i in numbers])
                self.assertIsNotNone(proof)
                self.assertEqual(proof["role"], expected)

    def test_person_and_ambiguous_standalone_word_remain(self):
        self.assertIsNone(non_author_source_role(
            "张三", "2026_张三专题报告.pdf", ["作者：张三\n从业编号：F1234567"], [1]))
        self.assertIsNone(non_author_source_role(
            "达于行", "2026_沪锌周报.pdf", ["始于信\n达于行\n研究所：楼家豪"], [1]))
        self.assertIsNone(non_author_source_role(
            "合成胶", "橡胶周报.pdf", ["作者：合成胶\n从业编号：F1234567"], [1]))


if __name__ == "__main__":
    unittest.main()
