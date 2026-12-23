import unittest

from scripts.hibor_history_index import build_index


class HiborHistoryIndexTest(unittest.TestCase):
    def test_every_report_is_counted_once_and_partial_runs_stay_open(self):
        queue = [{"pdf_sha256": s, "report_date": d} for s, d in
                 (("a", "2024-01-05"), ("b", "2024-01-09"), ("c", "2024-01-31"), ("d", "2024-12-31"), ("e", "2024-12-01"))]
        runs = {"a": {"haiku": True}, "b": {"helium": False}, "d": {"helium": True, "haiku": False},
                "e": {"helium": True, "haiku": True}, "other": {"helium": True}}
        index = build_index(queue, runs)
        self.assertEqual(index["2024-01"], {"total": 3, "open": 2, "partial": 1, "done": {"haiku": 1}})
        self.assertEqual(index["2024-12"], {"total": 2, "open": 0, "partial": 0, "done": {"helium": 1, "haiku + helium": 1}})


if __name__ == "__main__":
    unittest.main()
