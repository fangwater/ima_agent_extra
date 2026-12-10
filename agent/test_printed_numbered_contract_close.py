import unittest

from agent import printed_numbered_contract_close as rule
from agent.historical_revision_projection import replay_projection
from agent.paths import ROOT, local_path, read_json


class PrintedNumberedContractCloseTest(unittest.TestCase):
    def test_matches_signed_move_and_exact_contract(self):
        clause = "期货方面,昨日收盘棉花2701合约15270元/吨,较前一日变动-25元/吨,幅度-0.16%。"
        row = {
            "quote": "幅度-0.16%", "statement": "棉花2701合约收盘价较前一日下跌0.16%。",
            "subject": "棉花2701合约", "metric": "收盘价变幅", "value": -0.16, "raw_value_text": "-0.16%",
        }
        self.assertTrue(rule._values_agree(row, rule._SOURCE.match(clause)))
        for bad in (
            clause.replace("棉花2701", "棉花2705"),
            clause.replace("-25", "-250"),
            clause.replace("-0.16%", "+0.16%"),
        ):
            self.assertFalse(rule._values_agree(row, rule._SOURCE.match(bad)))
        for period in ("环比", "较前一周", "较去年同日"):
            self.assertIsNone(rule._SOURCE.match(clause.replace("较前一日", period)))
        self.assertFalse(rule._values_agree({**row, "statement": row["statement"].replace("下跌", "上涨-")},
                                            rule._SOURCE.match(clause)))

    def test_real_report_bundle_replay(self):
        manifest = ROOT / "data/agent_improvements/historical-printed-numbered-contract-close-v1-20261210/manifest.json"
        if not manifest.exists():
            self.skipTest("Frozen original-source cohort is project-local")
        runs = read_json(manifest)["runs"]
        self.assertEqual((len(runs), sum(len(run["fact_ids"]) for run in runs)), (3, 4))
        for entry in runs:
            child = read_json(local_path(entry["bundle_path"]))
            self.assertEqual(replay_projection(child), child)
            rows = [row for row in child["facts"] if row["item_id"] in entry["fact_ids"]]
            for row in rows:
                self.assertIsNone(row["asof"])
                self.assertEqual(row["review_status"], "review_required")
                source = row[rule.PROOF_KEY]["source_proof"]
                self.assertEqual(row["period_text"], source["printed_observation_window"])
                self.assertEqual(row["quote"], source["fields"]["quote"])
                self.assertFalse(row[rule.PROOF_KEY]["admission"])
