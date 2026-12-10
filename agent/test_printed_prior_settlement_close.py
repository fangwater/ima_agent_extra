import unittest

from agent import printed_prior_settlement_close as rule
from agent.historical_revision_projection import replay_projection
from agent.paths import ROOT, local_path, read_json


class PrintedPriorSettlementCloseTest(unittest.TestCase):
    def test_original_settlement_basis_and_signed_return(self):
        clause = "1.期货价格:棕榈油期货主力合约日内震荡,收于8859元/吨,较前一个交易日结算价跌148元/吨,跌幅1.64%"
        row = {
            "quote": "跌幅1.64%", "statement": "棕榈油期货主力合约跌幅1.64%", "metric": "涨跌幅",
            "subject": "棕榈油期货主力合约", "value": "-1.64", "raw_value_text": "1.64%",
        }
        self.assertTrue(rule._matches(row, rule._SOURCE.match(clause)))
        for basis in ("较前一个交易日收盘价", "环比", "较前一个交易日"):
            self.assertIsNone(rule._SOURCE.match(clause.replace(rule._BASIS, basis)))
        for fields in ({"value": "1.64"}, {"subject": "豆油主力合约"}, {"metric": "涨幅"}):
            self.assertFalse(rule._matches({**row, **fields}, rule._SOURCE.match(clause)))
        self.assertFalse(rule._matches(row, rule._SOURCE.match(clause.replace("148元/吨", "248元/吨"))))

    def test_real_report_bundle_replay(self):
        manifest = ROOT / "data/agent_improvements/historical-printed-prior-settlement-close-v1-20261210/manifest.json"
        if not manifest.exists():
            self.skipTest("Frozen original-source cohort is project-local")
        runs = read_json(manifest)["runs"]
        self.assertEqual((len(runs), sum(len(run["fact_ids"]) for run in runs)), (5, 5))
        for entry in runs:
            child = read_json(local_path(entry["bundle_path"]))
            self.assertEqual(replay_projection(child), child)
            row, = [row for row in child["facts"] if row["item_id"] in entry["fact_ids"]]
            self.assertIsNone(row["asof"])
            self.assertEqual(row["review_status"], "review_required")
            self.assertEqual(row["comparison_kind"], "explicit_reference")
            self.assertEqual(row["comparison_basis_text"], rule._BASIS)
            self.assertFalse(row[rule.PROOF_KEY]["admission"])
