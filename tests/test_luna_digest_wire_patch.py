import copy
import json
import unittest
from pathlib import Path

from agent.luna_digest_wire_patch import make_scope, apply_wire_patch, patch_schema
from agent.models import _strict_schema
from agent.luna_digest_initial_projection import project

ROOT = Path(__file__).resolve().parents[1]
RUN = ROOT / "data/agent_improvements/20261114-initial-batch/runs/alumina/pages/0001"


class WirePatchTests(unittest.TestCase):
    def test_returned_oil_patch_preserves_identical_statements_but_rejects_changed_unproven_text(self):
        base=ROOT/'data/agent_improvements/20261116-new-reports/oil-repair'
        read=lambda p:json.loads(p.read_text())
        wire=read(base/'wire-mechanical.json');scope=read(base/'scope.json')
        patch=read(base/'canonical-patch.json')['response']
        source=ROOT/'data/agent_improvements/20261116-new-reports/batch/oil/initial/pages/0001'
        result=apply_wire_patch(wire,read(source/'document.json'),read(source/'task.json'),scope['selected_claim_keys'],scope,patch)
        self.assertEqual(len(result['field_changes']),8)
        self.assertEqual([c['statement'] for c in result['response']['claims']],[c['statement'] for c in wire['claims']])
        bad=copy.deepcopy(patch)
        row=next(p for p in bad['patches'] if p['statement'] is not None and not any(f['name']=='statement' for f in p['proof_updates']))
        row['statement']+=' fabricated new fact'
        with self.assertRaisesRegex(ValueError,'statement patch requires'):
            apply_wire_patch(wire,read(source/'document.json'),read(source/'task.json'),scope['selected_claim_keys'],scope,bad)

    @classmethod
    def setUpClass(cls):
        cls.payload = json.loads((RUN / "extract/response.json").read_text())["response"]
        cls.candidate = json.loads((RUN / "candidate.json").read_text())
        cls.document = json.loads((RUN / "document.json").read_text())
        cls.task = json.loads((RUN / "task.json").read_text())

    def test_actual_alumina_wire_patch_projects_expected_statement(self):
        payload = copy.deepcopy(self.payload)
        scope = make_scope(payload, self.document, self.task, ["c1"])
        schema = patch_schema(scope)
        _strict_schema(schema)
        scalar_item=schema["properties"]["patches"]["items"]["properties"]["scalars"]["items"]
        self.assertEqual(set(scalar_item["properties"]), {"name", "value", "evidence_ids"})
        self.assertNotIn("type", scalar_item["properties"])
        patched = apply_wire_patch(payload, self.document, self.task, ["c1"], scope, {
            "decisions": [{"claim_key": "c1", "action": "replace", "reason": "Bind wording to the supplied source phrase", "successor_keys": []}],
            "patches": [{"claim_key": "c1", "scalars": [{"name":"period_text","value":"中国8 月","evidence_ids":["e-new"]}], "kind": None,
                "statement": "中国8 月进口铝土矿消费量1536 万吨",
                "ref_updates": [{"name":"evidence_ids","ids":["e-new"]},{"name":"metric_mention_ids","ids":["m2x"]}], "proof_updates": [
                    {"name": "statement", "evidence_ids": ["e-new"]},
                    {"name": "metric_mention_ids", "evidence_ids": ["e-new"]}]}],
            "mentions": [{"key":"m2x","literal":"中国8 月进口铝土矿消费量","entity_kind":"metric","role":"metric","evidence_ids":["e-new"]}],
            "evidence": [{"key":"e-new","page_number":1,"quote":"据数据显示，中国8 月进口铝土矿消费量1536 万吨；中国8 月国产铝土矿消费量541 万吨。"}], "replacements": []})
        self.assertEqual(patched["response"]["claims"][0]["statement"], "中国8 月进口铝土矿消费量1536 万吨")
        isolated = copy.deepcopy(patched["response"])
        isolated["claims"] = [next(c for c in isolated["claims"] if c["key"] == "c1")]
        projected = project(self.candidate, self.document, self.task, isolated)
        normalized = next(c for c in projected["proposal"]["candidate"]["claims"] if c.get("statement") == "中国8 月进口铝土矿消费量1536 万吨")
        self.assertEqual(normalized["statement"], "中国8 月进口铝土矿消费量1536 万吨")
        self.assertEqual(normalized["period_text"], "中国8 月")
        self.assertEqual(patched["response"]["mentions"][:len(payload["mentions"])], payload["mentions"])

    def test_unselected_claims_and_old_entities_are_unchanged(self):
        payload = copy.deepcopy(self.payload)
        scope = make_scope(payload, self.document, self.task, ["c1"])
        result = apply_wire_patch(payload, self.document, self.task, ["c1"], scope, {
            "decisions": [{"claim_key": "c1", "action": "pending", "reason": "Need more evidence", "successor_keys": []}],
            "patches": [], "mentions": [], "evidence": [], "replacements": []})
        self.assertEqual(result["response"]["claims"][1:], payload["claims"][1:])
        self.assertEqual(result["response"]["mentions"], payload["mentions"])
        self.assertEqual(result["response"]["evidence"], payload["evidence"])
        self.assertEqual(result["pending_claim_keys"], ["c1"])

    def test_cross_scope_rejected(self):
        scope = make_scope(self.payload, self.document, self.task, ["c1"])
        with self.assertRaises(ValueError):
            apply_wire_patch(self.payload, self.document, self.task, ["c2"], scope, {})

    def test_scalar_float_rejected(self):
        payload=copy.deepcopy(self.payload); scope=make_scope(payload,self.document,self.task,["c1"])
        patch={"decisions":[{"claim_key":"c1","action":"replace","reason":"invalid numeric wire","successor_keys":[]}],
            "patches":[{"claim_key":"c1","scalars":[{"name":"value","value":1536.0,"evidence_ids":["e4"]}],"kind":None,"statement":None,"ref_updates":[],"proof_updates":[]}],
            "mentions":[],"evidence":[],"replacements":[]}
        with self.assertRaisesRegex(ValueError,"string or null"):
            apply_wire_patch(payload,self.document,self.task,["c1"],scope,patch)

    def test_atomic_split_requires_exact_lineage_and_retains_predecessor(self):
        payload = copy.deepcopy(self.payload)
        scope = make_scope(payload, self.document, self.task, ["c1"], atomicity_claim_keys=["c1"])
        old = copy.deepcopy(payload["claims"][0])
        succ = []
        for key, statement, value, metric in (("c1a", "进口铝土矿消费量1536万吨", "1536", "m2"),
                                               ("c1b", "国产铝土矿消费量541万吨", "541", "m3")):
            c = copy.deepcopy(old)
            c["key"] = key
            c["statement"] = statement
            c["metric_mention_ids"] = [metric]
            c["fields"] = [dict(f, value=value) if f["name"] == "value" else f for f in c["fields"]]
            succ.append(c)
        result = apply_wire_patch(payload, self.document, self.task, ["c1"], scope, {
            "decisions": [{"claim_key": "c1", "action": "split", "reason": "Separate two measured series", "successor_keys": ["c1a", "c1b"]}],
            "patches": [], "mentions": [], "evidence": [],
            "replacements": [{"predecessor_key": "c1", "successors": succ}]})
        self.assertEqual(result["retained_predecessors"], [old])
        self.assertNotIn("c1", [x["key"] for x in result["response"]["claims"]])
        self.assertEqual([x["key"] for x in result["response"]["claims"][-2:]], ["c1a", "c1b"])

    def test_repeated_split_predecessor_is_a_value_error(self):
        payload=copy.deepcopy(self.payload); scope=make_scope(payload,self.document,self.task,["c1"],atomicity_claim_keys=["c1"])
        old=copy.deepcopy(payload["claims"][0]); successors=[]
        for key in ("c1a","c1b"):
            c=copy.deepcopy(old);c["key"]=key;successors.append(c)
        replacement={"predecessor_key":"c1","successors":successors}
        patch={"decisions":[{"claim_key":"c1","action":"split","reason":"split","successor_keys":["c1a","c1b"]}],
            "patches":[],"mentions":[],"evidence":[],"replacements":[replacement,copy.deepcopy(replacement)]}
        with self.assertRaisesRegex(ValueError,"repeated split predecessor"):
            apply_wire_patch(payload,self.document,self.task,["c1"],scope,patch)


if __name__ == "__main__":
    unittest.main()
