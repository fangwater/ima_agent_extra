import unittest

from scripts.record_published_ids import published_codes


class PublishedCodeTests(unittest.TestCase):
    def test_only_unambiguous_credentials_are_remembered(self):
        row = lambda i, n, houses, tier="cert_global": {
            "analyst_id": i, "canonical_name": n, "institutions": houses, "id_tier": tier}
        self.assertEqual(published_codes([
            row("anl_z_0001784", "师秀明", ["宁证期货"]), row("anl_f_0201351", "李卫东", ["中辉期货", "乙期货"]),
            row("anl_z_0000001", "张一", ["甲期货"]), row("anl_z_0000002", "张一", ["甲期货"]),
            row("anl_in_426ceb6bb851", "刘书源", ["中信建投期货"], "inst_name_scoped"),
        ]), {("宁证期货", "师秀明"): "Z0001784", ("中辉期货", "李卫东"): "F0201351", ("乙期货", "李卫东"): "F0201351"})


if __name__ == "__main__":
    unittest.main()
