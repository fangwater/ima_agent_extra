import copy
import unittest
from unittest.mock import patch

from .ocr_single_credential_byline import CACHE_EVIDENCE_KEY, _report_has_one_credential, cache_is_current, cover_candidate


class CoverOcrBylineTest(unittest.TestCase):
    def setUp(self):
        self.page = {
            "page_number": 1, "rotation": 0, "ocr_status": "complete",
            "ocr": {"lines": [
                {"id": "header", "text": "团队成员", "confidence": .995, "roi_id": "sidebar", "bbox": [.70,.245,.77,.259]},
                {"id": "role", "text": "分析师：", "confidence": .997, "roi_id": "sidebar", "bbox": [.70,.263,.75,.275]},
                {"id": "signature", "text": "陈佳宁（S1234567890123)", "confidence": .983,
                 "roi_id": "sidebar", "bbox": [.796,.263,.956,.275]},
            ]},
        }

    def test_covered_signature_and_exact_role(self):
        actual = cover_candidate(self.page, lambda x: x)
        self.assertEqual(actual[:2], ("陈佳宁", "S1234567890123"))

    def test_rejects_unlinked_role_and_different_geometry(self):
        for field, value in (("text","研究助理："), ("roi_id","different"), ("bbox",[.1,.263,.2,.275])):
            with self.subTest(field=field):
                changed=copy.deepcopy(self.page)
                changed["ocr"]["lines"][1][field]=value
                self.assertIsNone(cover_candidate(changed,lambda x:x))

    def test_rejects_same_panel_with_second_role_or_same_credential_for_second_name(self):
        self.page["ocr"]["lines"].append({"id":"second","text":"研究员：林舒宁","confidence":.992,
                                        "roi_id":"sidebar","bbox":[.70,.285,.95,.295]})
        self.assertIsNone(cover_candidate(self.page,lambda x:x))
        first = {"text": "陈佳宁(S1234567890123)"}
        self.assertTrue(_report_has_one_credential([first], "S1234567890123", "陈佳宁"))
        second={"text": "林舒宁(S1234567890123)"}
        self.assertFalse(_report_has_one_credential([first,second], "S1234567890123", "陈佳宁"))

    def test_rejects_bad_credential_or_ocr_confidence(self):
        for text in ("陈佳宁（S123456789012)", "陈佳宁（F1234567)", "陈佳宁（S1234567890128)与林舒宁"):
            changed=copy.deepcopy(self.page)
            changed["ocr"]["lines"][2]["text"]=text
            self.assertIsNone(cover_candidate(changed,lambda x:x))
        self.page["ocr"]["lines"][2]["confidence"]=.979
        self.assertIsNone(cover_candidate(self.page,lambda x:x))

    def test_empty_cached_identity_rechecks_only_changed_ocr_evidence(self):
        blank = {"identity_version": "native", "byline_evidence": {"status": "unresolved", "signatures": []}}
        empty = {"version": "rule", "artifacts": 0, "state_sha256": "empty"}
        ready = {"version": "rule", "artifacts": 1, "state_sha256": "arrival"}
        qualified = {**blank, "analyst_name": "陈佳宁", "analyst_cert": "S1234567890123"}
        with patch("agent.ocr_single_credential_byline.cache_evidence", return_value=empty):
            self.assertTrue(cache_is_current(blank, ("native",), "source.pdf", "source"))
        with patch("agent.ocr_single_credential_byline.cache_evidence", return_value=ready):
            self.assertFalse(cache_is_current(blank, ("native",), "source.pdf", "source"))
            self.assertTrue(cache_is_current(qualified, ("native",), "source.pdf", "source"))
            blank["byline_evidence"][CACHE_EVIDENCE_KEY] = ready
            self.assertTrue(cache_is_current(blank, ("native",), "source.pdf", "source"))
        with patch("agent.ocr_single_credential_byline.cache_evidence", return_value={**ready, "version": "rule-v2"}):
            self.assertFalse(cache_is_current(blank, ("native",), "source.pdf", "source"))
