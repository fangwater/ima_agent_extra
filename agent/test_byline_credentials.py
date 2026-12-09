import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from agent.byline_credentials import assess, build_index, cache_suffix, checked_certificate, load_index
from agent.ocr_byline import OCR_VERSION
from agent.paths import ROOT, write_json
from agent.report_byline import BYLINE_VERSION


class CredentialIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.line = "研究分析师：安致远（期货从业资格证号：F03143832；投资咨询证书号：Z0022799)"

    def source(self, sha, name="安致远", codes=None, status="ready", text=None):
        return {
            "sha": sha,
            "version": BYLINE_VERSION,
            "status": status,
            "old": ["别的人", "F03143832", "旧值不能成为证据"],
            "signatures": [{
                "page": 1, "name": name, "codes": codes or ["F03143832", "Z0022799"],
                "signature_text": text or self.line, "rule": "explicit_dual_credentials",
            }],
        }

    def jsonl(self, name, rows):
        path = self.base / name
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
        return path

    def ocr_source(self, sha, name, text, codes, *, status="ready"):
        bbox = [0.1, 0.1, 0.8, 0.12]
        line = "p1-ocr5"
        proof = {code: {"line": line, "bbox": bbox, "confidence": 0.998} for code in codes}
        return {
            "sha": sha, "version": BYLINE_VERSION, "source_version": OCR_VERSION,
            "status": status, "old": ["旧姓名", "F0000000/Z0000000"],
            "signatures": [], "new": ["不可信", "F0000000/Z0000000"],
            "ocr_evidence": {"pages": [{
                "page": 1, "image_sha256": "d" * 64, "line": line, "bbox": bbox,
                "confidence": 0.998, "codes": proof, "labeled": True,
                "signature_text": text, "rule": "explicit_dual_credentials",
            }]},
        }

    def test_two_distinct_pdfs_and_outside_scope_are_sources(self):
        a, b = "a" * 64, "b" * 64
        preview = self.jsonl("preview.jsonl", [
            self.source(a), self.source(a),
            self.source(b, status="outside_dual_credential_scope"),
            {"sha": "c" * 64, "version": BYLINE_VERSION, "old": ["坏姓名", "F03143832/Z0022799"], "signatures": []},
        ])
        one = build_index([preview])
        decision = assess("安致远", "F03143832/Z0022799", one)
        self.assertEqual(decision["status"], "corroborated")
        self.assertEqual(decision["shas"], [a, b])
        self.assertEqual(one["codes"]["F03143832"]["安致远"]["shas"], [a, b])
        self.assertEqual(assess("坏姓名", "F03143832/Z0022799", one)["status"], "veto")
        self.assertEqual(one, build_index([preview]))

    def test_quant_cover_credential_stays_bound_to_printed_owner(self):
        preview = self.jsonl("quant-owner-index.jsonl", [self.source("a" * 64)])
        index = build_index([preview])
        code = "Z0022799"
        for name, selected in (("安致远", code), ("其他人", None)):
            with self.subTest(name=name):
                proof = {"signatures": [{"name": name, "codes": [code], "rule": "quant_research_cover"}]}
                self.assertEqual(checked_certificate(name, code, proof, index), selected)
                self.assertEqual(proof["credential_check"]["shown_cert"], selected)

    def test_single_seed_code_vetoes_pair_without_inventing_combo(self):
        a, b = "a" * 64, "b" * 64
        preview = self.jsonl("preview.jsonl", [self.source(a)])
        seed = self.jsonl("seed.jsonl", [{"sha": b, "name": "曹柏泉", "codes": ["F03143832"]}])
        index = build_index([preview], [seed])
        decision = assess("安致远", "F03143832/Z0022799", index)
        self.assertEqual(decision["status"], "partial")
        self.assertEqual(decision["shown_cert"], "Z0022799")
        self.assertEqual(decision["conflicts"], [{"kind": "cross_name", "code": "F03143832", "name": "曹柏泉", "shas": [b]}])
        self.assertEqual(index["combinations"]["F03143832/Z0022799|安致远"]["source_count"], 1)
        self.assertEqual(len(index["combinations"]), 1)

    def test_ocr_only_cross_name_conflict_vetoes_both(self):
        codes = ["F03099134", "Z0017731"]
        first = self.ocr_source(
            "a" * 64, "漆建华",
            "研究员：漆建华（从业资格号：F03099134；投资咨询从业证书号：Z0017731)", codes,
        )
        second = self.ocr_source(
            "b" * 64, "曹柏泉",
            "研究员：曹柏泉（从业资格号：F03099134；投资咨询从业证书号：Z0017731)", codes,
            status="outside_dual_credential_scope",
        )
        index = build_index([self.jsonl("ocr.jsonl", [first, second])])
        self.assertEqual(assess("漆建华", "F03099134/Z0017731", index)["status"], "veto")
        self.assertEqual(assess("曹柏泉", "F03099134/Z0017731", index)["status"], "veto")
        self.assertIsNone(assess("漆建华", "F03099134/Z0017731", index)["shown_cert"])
        self.assertEqual(index["codes"]["F03099134"]["漆建华"]["shas"], ["a" * 64])
        self.assertEqual(index["codes"]["Z0017731"]["曹柏泉"]["shas"], ["b" * 64])
        # A changed credential box or low-confidence line cannot contribute.
        bad = self.ocr_source("c" * 64, "别的人", "研究员：别的人（从业资格号：F03099134；投资咨询从业证书号：Z0017731)", codes)
        bad["ocr_evidence"]["pages"][0]["codes"]["F03099134"]["line"] = "p1-ocr6"
        low = self.ocr_source("e" * 64, "别的人", "研究员：别的人（从业资格号：F03099134；投资咨询从业证书号：Z0017731)", codes)
        low["ocr_evidence"]["pages"][0]["confidence"] = 0.7
        rejected = build_index([self.jsonl("ocr-reject.jsonl", [bad, low])])
        self.assertEqual(rejected["codes"], {})

    def test_same_name_shared_z_with_three_f_keeps_z_only(self):
        name, z = "陈博", "Z0022938"
        seed = self.jsonl("chen.jsonl", [
            {"sha": "a" * 64, "name": name, "codes": ["F03138462", z]},
            {"sha": "b" * 64, "name": name, "codes": ["F03208462", z]},
            {"sha": "c" * 64, "name": name, "codes": ["F03278462", z]},
        ])
        preview = self.jsonl("empty.jsonl", [])
        index = build_index([preview], [seed])
        for f in ("F03138462", "F03208462", "F03278462"):
            result = assess(name, f + "/" + z, index)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["shown_cert"], z)
            self.assertEqual({c["alternate_code"] for c in result["conflicts"]},
                             {x for x in ("F03138462", "F03208462", "F03278462") if x != f})
            proof = {"signatures": [{"rule": "explicit_dual_credentials"}]}
            self.assertEqual(checked_certificate(name, f + "/" + z, proof, index), z)
            self.assertEqual(proof["credential_check"]["printed_cert"], f + "/" + z)

    def test_one_side_cross_name_and_same_name_alternate_vetoes_both(self):
        preview = self.jsonl("empty.jsonl", [])
        seeds = self.jsonl("mixed.jsonl", [
            {"sha": "a" * 64, "name": "甲乙", "codes": ["F0123456", "Z0123456"]},
            {"sha": "b" * 64, "name": "甲乙", "codes": ["F0123456", "Z0999999"]},
            {"sha": "c" * 64, "name": "丙丁", "codes": ["F0123456"]},
        ])
        index = build_index([preview], [seeds])
        result = assess("甲乙", "F0123456/Z0123456", index)
        self.assertEqual(result["status"], "veto")
        self.assertIsNone(result["shown_cert"])
        self.assertEqual({c["kind"] for c in result["conflicts"]}, {"cross_name", "same_name_alternate"})
        self.assertIn("credential-gate-v2", cache_suffix(index))

    def test_single_source_unseen_and_invalid_are_distinct(self):
        preview = self.jsonl("preview.jsonl", [self.source("a" * 64)])
        index = build_index([preview])
        self.assertEqual(assess("安致远", "F03143832/Z0022799", index)["status"], "single_source")
        self.assertEqual(assess("李四", "F0123456/Z0123456", index)["status"], "unseen")
        self.assertEqual(assess("李四", "F0123456", index)["status"], "invalid")

    def test_replacing_a_legacy_name_requires_corroboration_and_the_same_printed_codes(self):
        from agent.repair_report_bylines import _explicit_dual_credentials

        row = self.source("a" * 64)
        cert = "F03143832/Z0022799"
        row.update(new=["安致远", cert, "国金期货 · 安致远"], old=["偏弱", cert, "国金期货 · 偏弱"],
                   old_version=None, credential_check={"status": "corroborated", "printed_cert": cert})
        self.assertTrue(_explicit_dual_credentials(row))
        for changes in (
            {"old_version": "byline-v2.2"},
            {"old": ["偏弱", None, "国金期货 · 偏弱"]},
            {"credential_check": {"status": "single_source", "printed_cert": cert}},
        ):
            self.assertFalse(_explicit_dual_credentials({**row, **changes}))

    def test_malformed_explicit_line_and_old_values_are_not_sources(self):
        row = self.source("a" * 64, text=self.line + " 联系人：李四")
        preview = self.jsonl("preview.jsonl", [row])
        index = build_index([preview])
        self.assertEqual(index["combinations"], {})
        self.assertEqual(index["codes"], {})

    def test_load_version_and_content_hash(self):
        preview = self.jsonl("preview.jsonl", [self.source("a" * 64)])
        index = build_index([preview])
        path = self.base / "index.json"
        write_json(path, index, temp_dir=ROOT / "tmp")
        self.assertEqual(load_index(path), index)
        self.assertEqual(assess("安致远", "F03143832/Z0022799", load_index(self.base / "missing.json"))["status"], "index_unavailable")
        broken = dict(index, version="other")
        write_json(path, broken, temp_dir=ROOT / "tmp")
        self.assertEqual(load_index(path)["load_status"], "incompatible_version")
        broken = dict(index, codes={})
        write_json(path, broken, temp_dir=ROOT / "tmp")
        self.assertEqual(load_index(path)["load_status"], "hash_mismatch")


if __name__ == "__main__":
    unittest.main()
