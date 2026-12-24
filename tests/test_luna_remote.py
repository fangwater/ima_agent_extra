import unittest
from unittest import mock

from scripts.luna_remote import Remote, batches, usable


class LunaRemoteTests(unittest.TestCase):
    def test_batches_keep_order_and_lose_nothing(self):
        self.assertEqual(batches([1, 2, 3, 4, 5], 2), [[1, 2], [3, 4], [5]])

    def test_failed_stage_needs_admitted_views(self):
        bundle = lambda views, failures: {"counts": {"views_code_validated": views}, "stage_failures": failures}
        self.assertTrue(usable(bundle(0, [])))
        self.assertTrue(usable(bundle(3, [{"error": "x"}])))
        self.assertFalse(usable(bundle(0, [{"error": "x"}])))

    def test_only_relative_copies_can_be_removed(self):
        remote = Remote("host", "/data/work")
        with mock.patch("scripts.luna_remote.subprocess.run") as run:
            for bad in ("", "/data/x", "data", "data/../../x"):
                with self.assertRaises(AssertionError):
                    remote.remove(["tmp/a.json", bad])
            run.assert_not_called()
            remote.remove(["tmp/a.json", "data/x y.pdf"])
            self.assertEqual(run.call_args.kwargs["input"], "tmp/a.json\0data/x y.pdf")


if __name__ == "__main__":
    unittest.main()
