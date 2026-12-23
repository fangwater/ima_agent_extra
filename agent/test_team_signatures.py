import unittest

from agent import team_signatures as ts


class TeamTests(unittest.TestCase):
    def test_spelling_variants_share_one_team(self):
        for name in ("研究中心能化团队", "能源化工组研究团队", "能源化⼯团队"):
            self.assertEqual(ts.team_of(["报告\n" + name]), "能化", name)
        self.assertEqual(ts.team_of(["⿊⾊建材团队\n研究员："]), "黑色")
        self.assertEqual(ts.team_of(["研究中心有色团队2026/02/06"]), "有色")

    def test_different_teams_stay_apart(self):
        self.assertEqual(ts.team_of(["金融衍生品团队"]), "金融衍生品")
        self.assertEqual(ts.team_of(["宏观金融研究团队"]), "宏观")

    def test_front_page_beats_a_closing_list_of_every_team(self):
        closing = "黑色金属研究团队\n有色金属研究团队\n农业产品研究团队"
        self.assertEqual(ts.team_of(["黑色金属研究团队", closing]), "黑色")
        self.assertEqual(ts.team_of(["日报", closing]), "")

    def test_prose_and_generic_names_give_no_sector(self):
        self.assertEqual(ts.team_of(["今年公司黑色金属产业服务团队获得交易所优秀分析师团队称号并继续服务客户"]), "")
        self.assertEqual(ts.team_of(["招商期货研究团队"]), "")


if __name__ == "__main__":
    unittest.main()
