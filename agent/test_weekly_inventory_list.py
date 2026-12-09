from copy import deepcopy
import unittest

from . import weekly_inventory_list as inventory
from .historical_native_fact_revision import screen_and_project
from .historical_revision_projection import replay_projection
from .paths import ROOT, local_path, read_json

SOURCE = (
    "最新一周原油库存为44024万吨，较上周下降896万吨；螺纹钢库存为320万吨，"
    "较上周下降14万吨；阴极铜库存为27642吨，较上周下降6206吨；电解铝库存为39万吨，较上周下降2万吨"
)


def fact(**fields):
    return {
        "item_id": "copper",
        "page_number": 6,
        "kind": "observed",
        "measure_type": "absolute_change",
        "metric_category": "inventory",
        "review_status": "needs_code_repair",
        "diagnostics": [inventory.DIAGNOSTIC],
        "subject": "阴极铜",
        "metric": "库存变化",
        "canonical_product": "铜",
        "comparison_kind": "wow",
        "comparison_basis_text": "较上周",
        "period_text": "最新一周",
        "unit": "吨",
        "value": "-6206",
        "raw_value_text": "6206",
        "quote": "较上周下降6206吨",
        "statement": "最新一周阴极铜库存较上周下降6206吨。",
        "source_role": "unknown",
        "evidence": {"source_kind":"native_block","matched_text": SOURCE+"。"},
        **fields,
    }


class WeeklyInventoryListTest(unittest.TestCase):
    def test_exact_commodity_current_level_and_weekly_change(self):
        row = fact()
        proof = inventory._listed_change(SOURCE, row)
        self.assertEqual(proof["commodity"], "阴极铜")
        self.assertEqual(proof["printed_level"], "27642吨")
        self.assertEqual(proof["printed_change"], "较上周下降6206吨")
        self.assertEqual(proof["period"], "最新一周")
        summary_form = fact(subject="周度库存",metric="阴极铜库存变化",
                            quote="阴极铜库存为27642吨，较上周下降6206吨")
        self.assertEqual(inventory._listed_change(SOURCE,summary_form),proof)

    def test_no_reassignment_across_commodity_week_unit_or_unfinished_clause(self):
        cases = (
            (SOURCE, fact(canonical_product="铝")),
            (SOURCE, fact(quote="较上周下降2万吨")),
            (SOURCE, fact(statement="最新一周电解铝库存较上周下降6206吨。")),
            (SOURCE, fact(period_text="本周")),
            (SOURCE, fact(value="6206")),
            (SOURCE.replace("27642吨","27642万吨"), fact()),
            (SOURCE.replace("较上周下降6206吨","较上周约下降6206吨"),fact()),
            (SOURCE.replace("最新一周","预计最新一周"),fact()),
            (SOURCE.replace("阴极铜库存为27642吨，较上周下降6206吨；",""),fact()),
            (SOURCE.replace("电解铝库存为39万吨，较上周下降2万吨",
                            "电解铝库存为6万吨，较上周增加7万吨"),fact()),
        )
        for sentence,row in cases:
            with self.subTest(sentence=sentence,row=row.get("subject")):
                self.assertIsNone(inventory._listed_change(sentence,row))
        # A bare scalar cannot choose its owner if two list entries print it.
        same_amount = SOURCE.replace("电解铝库存为39万吨，较上周下降2万吨","电解铝库存为6207吨，较上周下降6206吨")
        self.assertIsNone(inventory._listed_change(same_amount, fact()))
        self.assertIsNotNone(inventory._listed_change(
            same_amount,fact(quote="阴极铜库存为27642吨，较上周下降6206吨"),
        ))

    def test_overlap_is_not_just_an_equal_scalar_and_holds_same_page_also(self):
        primary = fact(review_status="ready_for_review",diagnostics=[])
        summary = fact(item_id="summary",page_number=1,subject="周度库存",metric="阴极铜库存变化")
        other = fact(item_id="different",subject="电解铝",canonical_product="铝")
        same_page = fact(item_id="second-return",page_number=6,canonical_product=None)
        marks = inventory.overlaps([primary,summary,other,same_page])
        self.assertEqual(marks,{"copper":["second-return","summary"],
                                "summary":["copper","second-return"],"second-return":["copper","summary"]})
        before = deepcopy(primary)
        revised = inventory.hold_overlap(primary,marks["copper"])
        self.assertEqual(primary,before)
        self.assertEqual(revised["review_status"],"needs_code_repair")
        self.assertEqual(revised["diagnostics"],[inventory.OVERLAP])
        self.assertFalse(revised[inventory.PROOF_KEY]["admission"])
        self.assertEqual(inventory.hold_overlap(summary,marks["summary"]),summary)

    def test_actual_raw_receipts_and_cross_page_repeated_inventory(self):
        directory = ROOT/"data/agent_improvements/weekly-inventory-list-20261209"
        if not (directory/"manifest.json").is_file():
            self.skipTest("Frozen source archive unavailable")
        manifest = read_json(directory/"manifest.json")
        for entry in manifest["runs"]:
            child = read_json(local_path(entry["bundle_path"]))
            self.assertEqual(replay_projection(child),child)
            metadata = child["revision_projection"]
            archive = read_json(local_path(metadata["parent_bundle"]))
            prior = {r["item_id"]:r for r in archive["facts"]}
            for row in child["facts"]:
                iid = row["item_id"]
                if iid not in entry["fact_ids"]:
                    self.assertEqual(row,prior[iid])
                    continue
                receipt = metadata["proofs"][iid]
                self.assertTrue(receipt["original_extraction"]["receipt_file_sha256"])
                self.assertFalse(receipt["admission"])
                self.assertEqual(row["review_status"],"review_required")
                self.assertIsNone(row["asof"])
                self.assertEqual(set(k for k,v in row.items() if prior[iid].get(k)!=v),
                                 {"review_status","review_reason","diagnostics"})
        frozen = ROOT/"tmp/v13-current-matches.json"
        if not frozen.is_file():
            self.skipTest("Duplicate-screen diagnostic sample unavailable")
        trial = [x for x in read_json(frozen)["candidates"] if inventory.plausible(x["fact"])]
        sample = next(x for x in trial if read_json(x["path"])["pdf_sha256"].startswith("d5fb4c23"))
        from .luna_digest_v2_store import compute_run_id
        original = read_json(sample["path"])
        picks = [x["fact"]["item_id"] for x in trial if x["path"] == sample["path"]]
        child,rejected = screen_and_project(
            inventory,sample["path"],compute_run_id(original),sample["products"],picks,
        )
        self.assertIsNone(child)
        self.assertEqual(len(rejected),7)
        self.assertEqual(set(rejected.values()),{inventory.OVERLAP})
