import unittest

from agent.printed_identities import alias_groups, contacts


class AliasTests(unittest.TestCase):
    def run_groups(self, rows, directory=None):
        return {(i, n): (first, set(others)) for i, n, first, others, _ in alias_groups(rows, directory or {})}

    def test_earliest_own_code_is_kept_for_good(self):
        rows = [("国泰君安期货", "刘豫武", ["Z0021518"], "2024-12-06", 1)] + [
            ("国泰君安期货", "刘豫武", ["Z0023649"], "2025-12-28", k) for k in range(2, 9)]
        self.assertEqual(self.run_groups(rows), {("国泰君安期货", "刘豫武"): ("Z0021518", {"Z0023649"})})

    def test_colleagues_code_is_never_canonical(self):
        rows = [("银河期货", "沈忱", ["F3035416", "Z0015142"], "2024-11-08", 1),
                ("银河期货", "沈忱", ["F3053225", "Z0015885"], "2024-11-09", 2),
                ("银河期货", "彭烜", ["F3035416", "Z0015142"], "2024-11-09", 3)]
        self.assertEqual(self.run_groups(rows, {"Z0015142": "彭烜", "Z0015885": "沈忱"}),
                         {("银河期货", "沈忱"): ("Z0015885", {"Z0015142"})})

    def test_one_off_or_unowned_code_is_not_canonical(self):
        rows = [("甲期货", "张一", ["Z0000009"], "2024-01-01", 0)] + [
            ("甲期货", "张一", ["Z0000001"], "2025-01-01", k) for k in range(1, 30)]
        for known in ({}, {"Z0000001": "张一"}):
            self.assertEqual(self.run_groups(rows, known), {("甲期货", "张一"): ("Z0000001", {"Z0000009"})})
        self.assertEqual(self.run_groups([("甲期货", "张一", ["Z002313"], "2024-01-01", 0)] + rows[1:]), {})

    def test_partial_print_of_one_credential_is_not_a_second_one(self):
        rows = [("甲期货", "张一", ["F03000001", "Z0000001"], "2025-01-01", 1),
                ("甲期货", "张一", ["F3000001"], "2024-01-01", 2), ("乙期货", "张一", ["Z0000009"], "2024-01-01", 3)]
        self.assertEqual(self.run_groups(rows), {})

    def test_contacts_come_from_beside_the_code(self):
        text = "刘豫武Z0021518liuyuwu025832@gtjas.com" + "行" * 300 + "yjzx@gtjas.com 18516056442"
        self.assertEqual(contacts(text, {"Z0021518"}), {"liuyuwu"})


if __name__ == "__main__":
    unittest.main()
