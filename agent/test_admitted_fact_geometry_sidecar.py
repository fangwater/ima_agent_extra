from collections import Counter
from copy import deepcopy
from decimal import Decimal
import tempfile
import unittest

from agent.admitted_fact_geometry_sidecar import (
    GeometrySupplements, _ORIGINAL, _bytes, _dependencies, _same_claim, build_collection,
)
from agent.luna_digest_v2_store import DigestV2Store
from agent.paths import ROOT, read_json, sha256

_AUDIT = ROOT / "data/agent_improvements/historical-admitted-fact-geometry-v1/audit.json"
_INDEX = _AUDIT.with_name("sidecars") / "index.json"


class GeometrySidecarTest(unittest.TestCase):
    def test_query_requires_same_review_status_reason_evidence_and_extraction(self):
        original = dict.fromkeys(_ORIGINAL)
        original.update(value="18.7", review_status="verified", review_reason="原审核保留",
                        evidence={"source_kind": "page_text_match", "bboxes": []})
        self.assertTrue(_same_claim({**original, "value": Decimal("18.70")}, original))
        for replacement in ({"quote": "不同引文"}, {"review_status": "code_validated"},
                            {"review_reason": "新原因"}, {"evidence": {"bboxes": [[0, 0, 1, 1]]}}):
            with self.subTest(replacement=replacement):
                self.assertFalse(_same_claim({**original, **replacement}, original))


@unittest.skipUnless(_INDEX.is_file(), "archived geometry sidecars not present")
class GeometrySidecarArchiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        directory = tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="geometry-live-rules-")
        cls.addClassCleanup(directory.cleanup)
        cls.index, cls.digest = build_collection(_AUDIT, directory.name)

    def test_frozen_index_checks_original_code_dependencies(self):
        if read_json(_INDEX)["dependencies"] == _dependencies():
            self.assertEqual(sha256(_INDEX), self.digest)
        else:
            with self.assertRaisesRegex(ValueError, "dependencies differ"):
                GeometrySupplements(_INDEX, expected_sha256=sha256(_INDEX))

    def test_replay_checks_all_source_files_and_preserves_original_review_layer(self):
        catalog = GeometrySupplements(self.index, expected_sha256=self.digest)
        self.assertEqual(len(catalog), 15)
        self.assertEqual(Counter(result["original_review"]["review_status"] for _, result in catalog.items()),
                         {"code_validated": 12, "verified": 3})
        for _, result in catalog.items():
            self.assertFalse(result["supplement"]["inherits_original_review"])
            self.assertEqual(result["supplement"]["review_status"], "not_independently_reviewed")
            self.assertTrue(result["supplement"]["proof"]["evidence"]["bboxes"])
        audited = next(row["original"] for row in read_json(_AUDIT) if row["decision"]["outcome"] == "geometry_reproducible")
        self.assertIsNotNone(catalog.for_fact(audited))
        self.assertIsNone(catalog.for_fact({**audited, "run_id": "v2-other"}))
        with self.assertRaisesRegex(ValueError, "differs"):
            catalog.for_fact({**audited, "review_reason": "篡改审核记录"})

    def test_index_and_child_hashes_and_replay_reject_tampering(self):
        with self.assertRaisesRegex(ValueError, "index checksum"):
            GeometrySupplements(self.index, expected_sha256="0" * 64)
        index = read_json(self.index)
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="fact-sidecar-") as directory:
            from pathlib import Path

            target = Path(directory)
            index_copy = target / "index.json"
            for child in index["children"]:
                (target / child["path"]).write_bytes((self.index.parent / child["path"]).read_bytes())
            index_copy.write_bytes(_bytes(index))
            first = index["children"][0]
            child_path = target / first["path"]
            changed = read_json(child_path)
            changed["corrections"][0]["supplement"]["proof"]["evidence"]["bboxes"][0] = [0.1, 0.1, 0.2, 0.2]
            child_path.write_bytes(_bytes(changed))
            with self.assertRaisesRegex(ValueError, "child checksum"):
                GeometrySupplements(index_copy, expected_sha256=sha256(index_copy))
            repinned = deepcopy(index)
            repinned["children"][0]["sha256"] = sha256(child_path)
            index_copy.write_bytes(_bytes(repinned))
            with self.assertRaisesRegex(ValueError, "reproducible original-page proof"):
                GeometrySupplements(index_copy, expected_sha256=sha256(index_copy))
            index["children"] = index["children"][1:]
            index_copy.write_bytes(_bytes(index))
            with self.assertRaisesRegex(ValueError, "omits audited"):
                GeometrySupplements(index_copy, expected_sha256=sha256(index_copy))

    def test_regeneration_is_identical_and_production_import_is_unavailable(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="fact-sidecar-") as directory:
            index, digest = build_collection(_AUDIT, directory)
            self.assertEqual(digest, self.digest)
            self.assertEqual(build_collection(_AUDIT, directory), (index, digest))
            child = index.with_name(read_json(index)["children"][0]["path"])

            def database_session():
                self.fail("a supplemental file must not enter the production importer")

            with self.assertRaises(KeyError):
                DigestV2Store(session_factory=database_session).import_bundle(child, dry_run=True)


if __name__ == "__main__":
    unittest.main()
