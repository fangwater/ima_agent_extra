import unittest

from agent.infer_team_analysts import History


class InferenceTests(unittest.TestCase):
    def setUp(self):
        h = History()
        for day in (100, 101, 102):
            h.add("甲", "铜", "张一", day)
            h.add("甲", "铝", "张一", day)
            h.add("甲", "铝", "李二", day)
        self.h = h.freeze()

    def test_single_member_with_history(self):
        self.assertEqual(self.h.infer("甲", "铜", {"张一", "李二"}, 110, minimum=3), ("张一", "ok"))

    def test_refusals(self):
        self.assertEqual(self.h.infer("甲", "铝", {"张一", "李二"}, 110, minimum=3)[1], "several_members")
        self.assertEqual(self.h.infer("甲", "铜", {"李二"}, 110, minimum=3)[1], "no_history")
        self.assertEqual(self.h.infer("乙", "铜", {"张一"}, 110, minimum=3)[1], "no_history")
        self.assertEqual(self.h.infer("甲", "铜", {"张一"}, 900, minimum=3)[1], "no_history")
        self.assertEqual(self.h.infer("甲", "铜", {"张一"}, 190, minimum=3)[1], "ok")
        self.assertEqual(self.h.infer("甲", "铜", {"张一"}, 192, minimum=3)[1], "too_few")
        # Three solo reports were only 87% accurate at one institution; the default needs ten.
        self.assertEqual(self.h.infer("甲", "铜", {"张一"}, 110)[1], "too_few")


if __name__ == "__main__":
    unittest.main()
