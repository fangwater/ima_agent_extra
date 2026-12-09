from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from agent.historical_continuous_issue import ADAPTER, prove_continuous_pages, restore_continuous_issue
from agent.history_claim_projection import EDITION_ADAPTER, project_parent, replay_projection
from agent.luna_digest_v2_store import compute_run_id
from agent.paths import ROOT, read_json, relative, sha256, write_json

_TARGET = ROOT / ("data/digest_v2/luna-digest-v2.6-text-views-runner--rust_http-gpt-6-luna/"
                  "2bdd854dd230775deb153cf2f90c88a2240db700c9fd7066122726205530104a/bundle.json")
_RUN = "v2-ba40b04bf1bce2443d5b320c828270eb"
_STOCK = "v2-view-2-5ae1eee618a48a37"


def _line(text, box):
    return {"text": text, "box": box}


def _sequence():
    pages = []
    for number in range(1, 6):
        pages.append([
            _line("研究所", [.242727, .01971, .331345, .044562]),
            _line("农产品研发报告", [.767503, .031815, .939266, .053677]),
            _line(f"{number} / 5", [.465716, .920416, .526792, .938006]),
        ])
    pages[0].append(_line("玉米淀粉日报   2026 年3 月19 日", [.113122, .10613, .928408, .126495]))
    pages[1].append(_line("本周玉米淀粉库存下降。", [.273769, .093985, .926997, .108861]))
    pages[2].append(_line("2026/3/18", [.325661, .152775, .358267, .170318]))  # Table observation date.
    return pages


class ContinuousIssueProofTest(unittest.TestCase):
    def test_full_native_sequence_and_realistic_table_date(self):
        proof = prove_continuous_pages(_sequence(), issue_hint="2026-03-19")
        self.assertEqual(proof["title"], "玉米淀粉日报")
        self.assertEqual(proof["issue"], "2026-03-19")
        self.assertEqual([p["folio"]["text"] for p in proof["pages"]], [f"{i} / 5" for i in range(1, 6)])
        self.assertIsNone(prove_continuous_pages(_sequence(), issue_hint="2026-03-20"))

    def test_rejects_compilations_changed_heading_dates_repagination_and_weak_mastheads(self):
        cases = (
            (0, _line("多期日报汇编", [.2, .2, .6, .22])),
            (2, _line("另一品种日报", [.1, .14, .5, .16])),
            (2, _line("玉米淀粉日报 2026年3月18日", [.11, .10, .93, .13])),
            (2, _line("报告日期：2026年3月18日", [.65, .2, .93, .22])),
            (2, _line("1 / 5", [.465716, .920416, .526792, .938006])),
        )
        for number, line in cases:
            with self.subTest(line=line["text"]):
                pages = _sequence()
                pages[number].append(line)
                self.assertIsNone(prove_continuous_pages(pages))
        for page, index, text, box in (
            (2, 2, "3 / 4", [.465716, .920416, .526792, .938006]),
            (2, 2, "3 / 5", [.321, .920416, .383, .938006]),
            (2, 1, "能源化工研发报告", [.767503, .031815, .939266, .053677]),
            (2, 0, "研究所", [.242727, .07971, .331345, .094562]),
        ):
            with self.subTest(text=text, box=box):
                pages = _sequence()
                pages[page][index] = _line(text, box)
                self.assertIsNone(prove_continuous_pages(pages))
        pages = _sequence()
        for page in pages:
            page[1]["text"] = "期货研发报告"
        self.assertIsNone(prove_continuous_pages(pages))

    def test_absent_tasks_and_compilation_flags_cannot_be_restored(self):
        parent = {"page_count": 5, "skipped_pages": []}
        route = {"page_tasks": [{"page_number": i} for i in (1, 2, 3, 5)], "table_tasks": [], "skipped_pages": []}
        edition = {"adapter": EDITION_ADAPTER, "active_pages": [1],
                   "blocked_pages": [[2, "historical_edition_unproved"]]}
        self.assertEqual(restore_continuous_issue(route, route, edition, "unused", parent), (route, edition))
        route["page_tasks"].append({"page_number": 4})
        old_tail = {**parent, "skipped_pages": [{"page_number": 5, "reason": "historical_daily_compilation_tail"}]}
        self.assertEqual(restore_continuous_issue(route, route, edition, "unused", old_tail), (route, edition))

    @unittest.skipUnless(_TARGET.is_file(), "archived issue fixture not present")
    def test_replays_normal_field_projection_from_revision_parent_and_preserves_ancestry(self):
        original = read_json(_TARGET)
        products = ["玉米", "玉米淀粉"]
        v1, _ = project_parent(_TARGET, _RUN, products)
        self.assertIsNone(v1)
        with tempfile.TemporaryDirectory(dir=ROOT/"tmp", prefix="edition-revision-parent-") as temp:
            path = Path(temp) / "bundle.json"
            revision_parent = deepcopy(original)
            revision_parent["version"] += "+test-revision-ancestor"
            revision_parent["revision_projection"] = {
                "parent_bundle": relative(_TARGET), "parent_sha256": sha256(_TARGET), "parent_run": _RUN,
            }
            write_json(path, revision_parent)
            parent_id = compute_run_id(revision_parent)
            successor, audit = project_parent(path, parent_id, products, audit=True, edition_adapter=ADAPTER)
            self.assertIsNotNone(successor)
            self.assertNotIn("revision_projection", successor)
            meta = successor["history_claim_projection"]
            self.assertEqual(meta["parent_bundle"], relative(path))
            self.assertEqual(read_json(path)["revision_projection"], revision_parent["revision_projection"])
            self.assertEqual(meta["edition_scope"]["adapter"], ADAPTER)
            self.assertEqual(meta["item_ids"], [_STOCK])
            repaired = next(n for n in audit if n["item_id"] == _STOCK)
            self.assertEqual(repaired["outcome"], "repaired")
            self.assertEqual(repaired["steps"][-1]["rule"], "named_single_physical_forecast")
            self.assertEqual(replay_projection(successor), successor)


if __name__ == "__main__":
    unittest.main()
