import json
import copy
import unittest

from agent.luna_digest_omission_evidence import bind_evidence
from agent.luna_digest_omission_evidence import _exact_task_evidence, _occurrences, _materialize_declared_basis
from agent.luna_digest_omission_delta import merge
from agent.storage import ROOT


class OmissionEvidenceBindingTest(unittest.TestCase):
    @staticmethod
    def _without_evidence_refs(value):
        if isinstance(value, dict): return {k:OmissionEvidenceBindingTest._without_evidence_refs(v) for k,v in value.items() if k != "evidence_ids"}
        if isinstance(value, list): return [OmissionEvidenceBindingTest._without_evidence_refs(v) for v in value]
        return value

    def test_lithium_joined_native_quote_maps_back_to_original_evidence(self):
        base = ROOT / "data/agent_improvements/20261113-omission-execution"
        worklist = base / "worklists/lithium"
        failed = base / "runs/lithium"
        candidate = json.loads((worklist / "inputs/candidate.json").read_text(encoding="utf-8"))
        document = json.loads((worklist / "inputs/document.json").read_text(encoding="utf-8"))
        tasks = [t for t in json.loads((worklist / "tasks.json").read_text(encoding="utf-8"))["tasks"]
                 if t["omission_id"] in {"o9", "o10"}]
        response = json.loads((failed / "extract/response.json").read_text(encoding="utf-8"))["response"]
        bound = bind_evidence(candidate, document, tasks, response)
        adapted = bound["response"]
        self.assertEqual(len(bound["bindings"]), 1)
        self.assertEqual(bound["bindings"][0]["original_evidence_row"]["key"], "e_o9")
        self.assertEqual(bound["bindings"][0]["mapped_original_evidence_ids"], ["e5", "e6"])
        self.assertNotIn("e_o9", {row["key"] for row in adapted["evidence"]})
        self.assertIn("e_o10", {row["key"] for row in adapted["evidence"]})
        original_claims = {c["key"]: c for c in response["claims"]}
        adapted_claims = {c["key"]: c for c in adapted["claims"]}
        for key, claim in original_claims.items():
            self.assertEqual(self._without_evidence_refs(claim),self._without_evidence_refs(adapted_claims[key]))

    def test_dropped_numeric_sign_is_rejected(self):
        # The reusable helper is exercised against the actual PDF/source packet above;
        # this unit guard ensures sign loss remains explicitly rejected by source code.
        from agent.luna_digest_omission_evidence import _reject_dropped_sign
        with self.assertRaisesRegex(ValueError, "numeric sign"):
            _reject_dropped_sign("283", "+283")

    def test_whitespace_duplicate_reuses_existing_reference_without_unique_location_claim(self):
        candidate = {"evidence":[{"id":"e1","page_number":1,"quote":"列名 日变化 周变化"}]}
        task = {"bound_evidence":[{"id":"e1","page_number":1,"quote":"列名 日变化 周变化"}]}
        found = _exact_task_evidence("列名   日变化 周变化",1,[task],{ "e1":candidate["evidence"][0]},"列名 日变化 周变化；列名 日变化 周变化")
        self.assertEqual(list(found),["e1"])
        self.assertEqual(_occurrences("列名 日变化 周变化；列名 日变化 周变化","列名 日变化 周变化"),2)

    def test_platinum_declared_day_week_basis_materializes_and_validates(self):
        base = ROOT / "data/agent_improvements/20261113-omission-execution"
        worklist, failed = base/"worklists/platinum_palladium", base/"runs/platinum_palladium"
        candidate = json.loads((worklist/"inputs/candidate.json").read_text(encoding="utf-8"))
        document = json.loads((worklist/"inputs/document.json").read_text(encoding="utf-8"))
        tasks = [t for t in json.loads((worklist/"tasks.json").read_text(encoding="utf-8"))["tasks"] if t["omission_id"] in {"o1","o2"}]
        raw = json.loads((failed/"extract/response.json").read_text(encoding="utf-8"))["response"]
        bound = bind_evidence(candidate,document,tasks,raw)
        self.assertEqual(len(bound["control_field_copies"]),8)
        self.assertEqual({x["value"] for x in bound["control_field_copies"]},{"日变化","周变化"})
        self.assertTrue(any(x["original_evidence_row"]["key"]=="e_header" and x["method"]=="existing_task_evidence_reuse" for x in bound["bindings"]))
        result = merge(candidate,document,tasks,bound["response"],namespace="offline-platinum-v3")
        self.assertEqual(len(result["additions"]["claims"]),8)
        self.assertFalse(result["admission_allowed"])

        variants = []
        no_metric = copy.deepcopy(raw)
        next(c for c in no_metric["claims"] if c["key"]=="c1_day")["metric_mention_ids"] = []
        variants.append((no_metric,"matching day/week metric mention"))
        mixed = copy.deepcopy(raw)
        next(f for f in next(c for c in mixed["claims"] if c["key"]=="c1_day")["fields"] if f["name"]=="comparison_kind")["value"] = "wow"
        variants.append((mixed,"matching day/week metric mention"))
        missing = copy.deepcopy(raw)
        claim = next(c for c in missing["claims"] if c["key"]=="c1_day")
        claim["fields"] = [f for f in claim["fields"] if f["name"]!="comparison_kind"]
        variants.append((missing,"lacks a declared dod/wow"))
        wrong_basis = copy.deepcopy(raw)
        claim = next(c for c in wrong_basis["claims"] if c["key"]=="c1_day")
        claim["fields"].append({"name":"comparison_basis_text","value":"周变化","evidence_ids":["e_header"]})
        variants.append((wrong_basis,"Existing comparison basis does not match"))
        for response, message in variants:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError,message):
                bind_evidence(candidate,document,tasks,response)

    def test_basis_materializer_leaves_ordinary_and_unknown_comparisons_unchanged(self):
        base = ROOT / "data/agent_improvements/20261113-omission-execution"
        raw = json.loads((base/"runs/platinum_palladium/extract/response.json").read_text(encoding="utf-8"))["response"]
        ordinary = copy.deepcopy(raw)
        ordinary["mentions"].append({"key":"metric_yoy","literal":"同比","entity_kind":"metric","role":"metric","evidence_ids":["e_header"]})
        claim = next(c for c in ordinary["claims"] if c["key"]=="c1_day")
        claim["metric_mention_ids"]=["metric_yoy"]
        next(f for f in claim["fields"] if f["name"]=="comparison_kind")["value"]="yoy"
        claim["fields"].append({"name":"comparison_basis_text","value":"同比","evidence_ids":["e_header"]})
        ordinary["claims"] = [claim]
        ordinary_before = copy.deepcopy(ordinary)
        self.assertEqual(_materialize_declared_basis(ordinary,[],"sha","raw"),[])
        self.assertEqual(ordinary,ordinary_before)

        unknown = copy.deepcopy(raw)
        unknown["mentions"].append({"key":"metric_unknown","literal":"现货价格","entity_kind":"metric","role":"metric","evidence_ids":["e_header"]})
        claim = next(c for c in unknown["claims"] if c["key"]=="c1_day")
        claim["metric_mention_ids"]=["metric_unknown"]
        next(f for f in claim["fields"] if f["name"]=="comparison_kind")["value"]="unknown"
        unknown["claims"] = [claim]
        unknown_before = copy.deepcopy(unknown)
        self.assertEqual(_materialize_declared_basis(unknown,[],"sha","raw"),[])
        self.assertEqual(unknown,unknown_before)


if __name__ == "__main__": unittest.main()
