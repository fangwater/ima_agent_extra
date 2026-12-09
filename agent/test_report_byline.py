import unittest

from agent.luna_digest_v2_labels import (
    _clean_person_name,
    _parse_author_from_text,
    preserve_unresolved_byline,
)
from agent.price_implication import derived_price_implication
from agent.report_byline import (
    PREVIOUS_BYLINE_VERSION, has_middle_signature, parse_explicit_dual_credentials, resolve_byline,
)


class BylineTests(unittest.TestCase):
    def test_native_research_cover_retains_multiple_signers_and_legacy_replay(self):
        header = "中信期货国际化研究 | CITIC Futures International Research"
        first = ("桂晨曦  Gui Chenxi 从业资格号Qualification No：F3023159  "
                 "投资咨询号Consulting No.：Z0013632")
        second = ("张默涵  Zhang Mohan  从业资格号Qualification No：F03097187     "
                  "投资咨询号Consulting No.：Z0020317")
        platform = "CITIC Futures International Service Platform：https://internationalservice.citicsf.com"
        cover = "\n".join((header, "风险提示：宏观经济波动", first, platform))
        evidence = []
        self.assertEqual(resolve_byline([cover], [], _clean_person_name, evidence=evidence),
                         ("桂晨曦", "F3023159/Z0013632", None))
        self.assertEqual(evidence[0]["rule"], "bilingual_research_cover")
        self.assertEqual(resolve_byline([cover], [], _clean_person_name, version=PREVIOUS_BYLINE_VERSION),
                         (None, None, None))
        for pages in (
            [cover.replace(first, second + "\n" + first)],
            [cover.replace(first, second.replace("F03097187", "Z03097187") + "\n" + first)],
            [cover.replace(first, "联系人：\n" + first)],
            [cover.replace(header, "引用来源")],
            [cover.replace(platform, "资料来源：第三方平台")],
            ["其他封面", cover],
        ):
            with self.subTest(pages=pages):
                self.assertEqual(resolve_byline(pages, [], _clean_person_name), (None, None, None))
        self.assertEqual(resolve_byline([cover], [], _clean_person_name, native=False), (None, None, None))

    def test_native_quant_cover_binds_only_the_printed_consulting_code(self):
        cover = ("Integrity    Integration    Innovation    Excellence\n量化研究员陈蔚文\n"
                 "交易咨询证号：Z0019441\n联系电话：0571-28132619\n邮箱：chenweiwen@cindasc.com")
        self.assertEqual(resolve_byline([cover], [], _clean_person_name),
                         ("陈蔚文", "Z0019441", None))
        self.assertEqual(resolve_byline([cover], [], _clean_person_name, version=PREVIOUS_BYLINE_VERSION),
                         (None, None, None))
        for pages in (
            [cover.replace("量化研究员", "联系人：")],
            [cover.replace("交易咨询证号：Z0019441", "交易咨询证号：F0019441")],
            [cover.replace("邮箱：chenweiwen@cindasc.com", "邮箱：another@outside.com")],
            [cover.replace("交易咨询证号", "联系人：张岱玮\n交易咨询证号")],
            ["其他封面", cover],
        ):
            with self.subTest(pages=pages):
                self.assertIsNone(resolve_byline(pages, [], _clean_person_name)[1])

    def test_new_printed_dual_blocks_bind_name_and_codes_in_order(self):
        blocks = (
            (
                "大越期货投资咨询部  祝森林\n从业资：F3023048\n投资咨询证：Z0013626\n联系方式：0575-85226759",
                "祝森林", "F3023048/Z0013626", "department_dual_credentials",
            ),
            (
                "作者：李正邦咨询证号：Z0021124 从业证号：F03100742 邮箱：lizhengbang@cofco.com",
                "李正邦", "F03100742/Z0021124", "author_joined_dual",
            ),
            (
                "作者：刘幸华从业证号：F03088692\n交易咨询证号：Z0016646",
                "刘幸华", "F03088692/Z0016646", "author_joined_dual",
            ),
            (
                "研究员：刘倩楠\n电  话：010-68569781\n邮  箱：\n"
                "liuqiannan_qh@chinastock.com.cn 期\n货从业资格证号：F3013727\n"
                "投资咨询资格证号：Z0014425\n作者承诺",
                "刘倩楠", "F3013727/Z0014425", "commitment_dual_credentials",
            ),
        )
        for raw, name, cert, rule in blocks:
            with self.subTest(rule=rule, name=name):
                proof = []
                self.assertEqual(resolve_byline([raw], [], _clean_person_name, evidence=proof),
                                 (name, cert, None))
                self.assertEqual(proof[0]["rule"], rule)
                self.assertEqual(proof[0]["credential_lines"], raw.splitlines())

    def test_new_dual_blocks_do_not_attach_contacts_or_multiple_signers(self):
        dept = ("大越期货投资咨询部  祝森林\n从业资：F3023048\n"
                "投资咨询证：Z0013626\n联系方式：0575-85226759")
        office = ("研究员：刘倩楠\n电  话：010-68569781\n邮  箱：\n"
                  "liuqiannan_qh@chinastock.com.cn 期\n货从业资格证号：F3013727\n"
                  "投资咨询资格证号：Z0014425\n作者承诺")
        for pages in (
            ["正文", dept],
            ["联系人：\n" + dept],
            [dept.replace("投资咨询证", "联系人：王海\n投资咨询证")],
            [dept.replace("F3023048", "Z3023048")],
            [dept + "\n作者：刘幸华从业证号：F03088692\n交易咨询证号：Z0016646"],
            [office.replace("作者承诺", "研究团队")],
            [office.replace("货从业资格证号", "联系人：王海\n货从业资格证号")],
            ["作者：刘幸华从业证号：F03088692\n联系人：王海\n交易咨询证号：Z0016646"],
            ["姓名 执业编号 投资咨询号\n" + dept],
        ):
            with self.subTest(pages=pages):
                proof = []
                _, cert, _ = resolve_byline(pages, [], _clean_person_name, evidence=proof)
                self.assertIsNone(cert)
                if len(pages) > 1 or not pages[0].startswith(dept + "\n作者"):
                    self.assertFalse(any(item.get("rule") in {
                        "author_joined_dual", "department_dual_credentials", "commitment_dual_credentials",
                    } for item in proof))

    def test_native_glyph_placeholder_requires_review(self):
        page = ("研究员：第第第\n电  话：021-65789256\n邮  箱：\n"
                "jiaruilin_qh@chinastock.com.cn\n期货从业资格证号：F3084078\n"
                "投资咨询资格证号：Z0018656\n作者承诺")
        proof, decision = [], {}
        self.assertEqual(resolve_byline([page], [], _clean_person_name, evidence=proof, decision=decision),
                         (None, None, None))
        self.assertEqual(decision["status"], "unreadable_signature")
        self.assertEqual(proof, [{"source_index": 0, "line_number": 1,
                                  "signature_text": "研究员：第第第", "rule": "unreadable_signature"}])
        unresolved = {"identity_version": "byline-v2.14", "byline_status": "unreadable_signature"}
        self.assertTrue(preserve_unresolved_byline({"analyst_name": "张三"}, unresolved))
        self.assertFalse(preserve_unresolved_byline({"analyst_name": "第第第"}, unresolved))

    def test_unreadable_cleanup_only_permits_clearing_a_proven_legacy_placeholder(self):
        from agent.repair_report_bylines import _unreadable_signature_cleanup

        valid = {
            "old": ["第第第", None, "测试期货 · 第第第"],
            "new": [None, None, "测试期货"],
            "institution": "测试期货",
            "byline_status": "unreadable_signature",
            "signatures": [{"rule": "unreadable_signature", "crop_sha256": "a" * 64,
                            "bbox_points": [1, 2, 3, 4]}],
        }
        self.assertTrue(_unreadable_signature_cleanup(valid))
        for changed in (
            {"old": ["张三", None, "测试期货 · 张三"]},
            {"old": ["第第第", "Z0000001", "测试期货 · 第第第"]},
            {"new": ["张三", None, "测试期货 · 张三"]},
            {"signatures": []},
            {"signatures": valid["signatures"] + [{"rule": "explicit_dual_credentials"}]},
        ):
            with self.subTest(changed=changed):
                self.assertFalse(_unreadable_signature_cleanup(valid | changed))

    def test_real_joined_author_with_qualification_on_next_row(self):
        import hashlib
        from pathlib import Path

        import pymupdf

        path = Path(
            "data/hibor/futures-reports-realtime-20250101-20261231/files/"
            "2025-09/2025-09-02/e168da878b4955f328826737fd9e0bc1.pdf"
        )
        if not path.exists():
            self.skipTest("archived source PDF unavailable")
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(),
                         "292881b685f838c68d45559e0e8885bc2551a54f5eeb444014699536ff02e106")
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            pages = [doc[i].get_text() for i in (0, 1, 5)]
        proof = []
        self.assertEqual(resolve_byline(pages, ["不锈钢", "镍"], _clean_person_name, evidence=proof),
                         ("赖建新", "F03141922/Z0021719", None))
        self.assertEqual(proof[0]["source_index"], 2)
        self.assertEqual(proof[0]["credential_lines"], [
            "作者：赖建新从业证号：F03141922", "投资咨询证号：Z0021719",
        ])

    def test_bounded_credentials_from_actual_multi_person_covers(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        cases = (
            ("a67c48bba7bc8b9ca836d284d4e4e61b51e484d76fdc3c4d432fb3f29a2461c0",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-04/2026-04-03/7e7f9e8bc4a4c0e2176d77d80f4f8c1a.pdf",
             "吴坤金", "F3036210"),
            ("ced5b9f704c87a3ee30b855a9c92b8c05e30da84863330185aaabdfdf1fafc3c",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-03/2026-03-14/8370317d615b57c938cc89c3bb5b9d05.pdf",
             "张正华", "F0270766/Z0003000"),
            ("d17fb98ef656f8a839caa4bdbbf1a98640bd5d458423163f06ea6961c27b46ad",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-12/2025-12-05/aa015ecb4a12322a4c787b964ff5741e.pdf",
             "刘洁文", "F03097315"),
            ("d843ac98cd3ec020eb6eab3ef140e9fc463404a1a69bc21c6b155b82a18e4ac9",
             "商品期货研报/07_跨交易所及综合/20261113_东亚期货_双焦市场周报_.pdf",
             "胡俊", "F03153917/Z0023785"),
        )
        for sha, path, name, cert in cases:
            with self.subTest(name=name):
                raw = Path(path).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), sha)
                with pymupdf.open(stream=raw, filetype="pdf") as doc:
                    text = doc[0].get_text("text")
                self.assertEqual(resolve_byline([text], [], _clean_person_name)[:2], (name, cert))

    def test_other_person_codes_do_not_fill_author(self):
        text = ("联系人：李四\n交易咨询号：Z0000001\n从业资格号：F0000001\n"
                "张三（能源化工组）\n从业资格号：F0000002")
        self.assertEqual(resolve_byline([text], [], _clean_person_name)[:2], ("张三", "F0000002"))
        ambiguous = "作者：张三\n从业资格号：F0000002\n从业资格号：F0000003"
        self.assertEqual(resolve_byline([ambiguous], [], _clean_person_name)[:2], ("张三", None))

    def test_explicit_dual_credentials_from_real_cover(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        path = Path("data/hibor/futures-reports-realtime-20250101-20261231/files/2025-09/2025-09-06/2404208e56da9a2ea176839a8f393401.pdf")
        sha = "012c308f722a1484434a2d1988103e483478c3a81ab9899f736978b341b83d6b"
        if not path.exists():
            self.skipTest("archived source PDF unavailable")
        raw = path.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), sha)
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            cover = doc[0].get_text("text")
        proof = []
        self.assertEqual(
            resolve_byline([cover], ["甲醇"], _clean_person_name, evidence=proof),
            ("张晓珍", "F0288167/Z0003135", None),
        )
        self.assertEqual(proof[0]["rule"], "explicit_dual_credentials")
        self.assertIn("2025年9月6日   张晓珍", proof[0]["signature_text"])

    def test_explicit_dual_credentials_rejects_partial_or_ambiguous_lines(self):
        accepted = (
            "2025年9月6日   张晓珍      从业资格：F0288167       投资咨询资格：Z0003135",
            "研究分析师：安致远（期货从业资格证号：F03143832；投资咨询证书号：Z0022799)",
            "研究员：漆建华（从业资格号：F03099134；投资咨询从业证书号：Z0017731)",
            "分析师： 安致远 （期货从业资格 证号：F03143832 ； 投资咨询 证书号：Z0022799 ）",
            "2019年9月6日 张晓珍 从业资格：F0288167 投资咨询资格：Z0003135",
        )
        for line in accepted:
            with self.subTest(line=line):
                self.assertIsNotNone(parse_explicit_dual_credentials(line))
        rejected = (
            "研究分析师：安致远（期货从业资格证号：F03143832；投资咨询证书号：Z0022799) 联系人：李四",
            "研究分析师：安致远（期货从业资格证号：F03143832；投资咨询证书号：Z0022799；备注）",
            "研究分析师：安致远（期货从业资格证号：F03143832；投资咨询证书号：Z0022799)；漆建华",
            "研究分析师：安致远（期货从业资格证号：F03143832；从业资格号：F03099134)",
            "研究分析师：安致远（期货从业资格证号：Z0022799；投资咨询证书号：F03143832)",
            "研究分析师：安致远（期货从业资格证号：F03143832；投资咨询证书号：Z0022799；投资咨询证书号：Z0000001)",
            "2025年9月6日 张晓珍 从业资格：F0288167 投资咨询资格：Z0003135 附注",
            "2025年9月6日 张晓珍 从业资格：F0288167",
        )
        for line in rejected:
            with self.subTest(line=line):
                self.assertIsNone(parse_explicit_dual_credentials(line))
                self.assertEqual(resolve_byline([line], [], _clean_person_name), (None, None, None))

        roster = "姓名 执业编号 投资咨询号\n" + accepted[1]
        self.assertEqual(resolve_byline([roster], [], _clean_person_name), (None, None, None))
        self.assertEqual(
            resolve_byline(["分析师：张三（从业资格号：F03143832）"], [], _clean_person_name),
            ("张三", "F03143832", None),
        )
        self.assertEqual(
            resolve_byline(["分析师：张三（F1234567，Z1234567）"], [], _clean_person_name),
            ("张三", "F1234567/Z1234567", None),
        )
        self.assertEqual(
            resolve_byline(["报告首页", accepted[0] + "；李四"], [], _clean_person_name),
            (None, None, None),
        )
        self.assertEqual(
            resolve_byline(["报告首页", accepted[0]], [], _clean_person_name),
            (None, None, None),
        )
        self.assertEqual(
            resolve_byline(["分析师：张三（F1234567，Z1234567）", accepted[0]], [], _clean_person_name),
            ("张三", "F1234567/Z1234567", None),
        )
        self.assertEqual(
            resolve_byline(["联系人：李四\n" + accepted[0] + "\n分析师：张三（F1234567，Z1234567）"], [], _clean_person_name),
            ("张三", "F1234567/Z1234567", None),
        )
        self.assertEqual(
            resolve_byline(["分析师：安致远（从业资格号：F03143832）\n" + rejected[2]], [], _clean_person_name),
            (None, None, None),
        )

    def test_securities_cover_and_repeated_layout(self):
        cover = "团队成员\n分析师：\n王保庆(S0210522090001)"
        self.assertEqual(
            _parse_author_from_text(cover, "", [cover], ["铜"])[1:],
            ("王保庆", "S0210522090001"),
        )

    def test_contact_is_not_licensed_analyst(self):
        cover = "季先飞（首席分析师/联席行政负责人）\n投资咨询从业资格号：Z0012691\n王宗源（联系人）\n期货从业资格号：F03142619"
        self.assertEqual(
            _parse_author_from_text(cover, "", [])[1:], ("季先飞", "Z0012691")
        )

    def test_sections_headers_and_team_awards(self):
        for body in (
            "（分析师：程靖茹，交易咨询号：Z0024328；朱明，从业资格号：F03159993）\n国债",
            "姓名\n执业编号\n投资咨询号\n赵丹琪\nF3039881\nZ0014940",
            "晨会纪要\n交易咨询业务资格：证监许可[2012]112",
            "日报\n投资咨询业务资格：证监许可[2012]338",
            "获最佳金属产业期货研究团队奖。",
            "铅周报\n期货从业资格号：F03012345",
            "作者：张三、李四",
            "作者：张三；李四（投资咨询编号：Z0012345）",
        ):
            with self.subTest(body=body):
                self.assertEqual(
                    resolve_byline([body], [], _clean_person_name), (None, None, None)
                )
        self.assertEqual(
            resolve_byline(["研究中心能化团队"], [], _clean_person_name),
            (None, None, "研究中心能化团队"),
        )

    def test_team_signature_with_date_spacing_or_institution_from_source(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        cases = (
            ("daa0ebb33a88", "商品期货研报/02_能源中心/20261204_永安期货_原油成品油早报.pdf", "研究中心能化团队"),
            ("e717f3a63ccc", "商品期货研报/04_郑商所/20261204_永安期货_动力煤早报.pdf", "研究中心黑色团队"),
            ("e9c7cb85c8be", "商品期货研报/05_广期所/20261204_永安期货_铂钯早报.pdf", "研究中心贵金属团队"),
        )
        for prefix, path, team in cases:
            with self.subTest(path=path):
                raw = Path(path).read_bytes()
                self.assertTrue(hashlib.sha256(raw).hexdigest().startswith(prefix))
                with pymupdf.open(stream=raw, filetype="pdf") as doc:
                    page = doc[0].get_text("text")
                decision = {}
                self.assertEqual(
                    resolve_byline([page], [], _clean_person_name, decision=decision),
                    (None, None, team),
                )
                self.assertEqual(decision["status"], "team")

        for text in (
            "宏观金融团队成员介绍",
            "本报告由研究中心能化团队2026/12/04编写。",
            "获最佳金属产业期货研究团队奖。",
            "研究中心能化团队2026/12/04；联系人：张三",
        ):
            with self.subTest(text=text):
                self.assertEqual(resolve_byline([text], [], _clean_person_name), (None, None, None))

    def test_phone_between_person_and_dual_credentials_from_source(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        cases = (
            ("f99109c55aa30bf42a0024b7e18d05bf465d17a5d7cf0e3756bb20f32cbd8894",
             "商品期货研报/07_跨交易所及综合/20261119_长江期货_油脂期货下跌点评.pdf",
             "叶天", "F03089203/Z0020750"),
            ("543e5336532dad4eed80c50277444cc4e1d94049c60684c9e530d5b0c41d43c2",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-06/2026-06-04/aab429252686e21a3d1a1f391f2a2c0b.pdf",
             "姜玉龙", "F3022468/Z0013681"),
        )
        for sha, path, name, cert in cases:
            with self.subTest(name=name):
                raw = Path(path).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), sha)
                with pymupdf.open(stream=raw, filetype="pdf") as doc:
                    page = doc[0].get_text("text")
                proof = []
                self.assertEqual(resolve_byline([page], [], _clean_person_name, evidence=proof),
                                 (name, cert, None))
                self.assertTrue(any(p["rule"] == "phone_dual_credentials" and p["name"] == name
                                    for p in proof))
        for text in (
            "联系人：叶天 027-65777093 从业编号：F03089203 投资咨询号：Z0020750",
            "叶天 027-65777093 从业编号：F03089203 投资咨询号：Z0020750；张英",
            "叶天 027-65777093 从业编号：F03089203 投资咨询号：Z0020750\n张英 027-65777103 从业编号：F03105021 投资咨询号：Z0021335",
            "叶天 027-65777093 从业编号：F03089203 投资咨询号：F03105021",
        ):
            with self.subTest(text=text):
                self.assertEqual(resolve_byline([text], [], _clean_person_name), (None, None, None))

    def test_joined_name_and_credential_label_from_source(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        cases = (
            ("7bb0acdbd86a30f367aafcf1110ce3f1331ecb72e74703bf38570a51c4ee0498",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-05/2026-05-11/d64b65accb6d9e146e1642c89aa77e5f.pdf",
             0, "汪国栋", "F03101701/Z0021167"),
            ("998d2f9113659ae45cc3df30d4fdea52088121bad4946cb61343507b9f8bc221",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-07/2026-07-15/941f41d153e91f7ccd7d227a23edcdc4.pdf",
             -1, "金海东", "F03088653/Z0016875"),
        )
        for sha, path, page_index, name, cert in cases:
            with self.subTest(name=name):
                raw = Path(path).read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(), sha)
                with pymupdf.open(stream=raw, filetype="pdf") as doc:
                    page = doc[page_index].get_text("text")
                evidence = []
                self.assertEqual(resolve_byline([page], [], _clean_person_name, evidence=evidence),
                                 (name, cert, None))
                self.assertTrue(any(s["rule"] == "joined_labeled_credential" for s in evidence))
        for text in (
            "联系人：汪国栋执业编号：F03101701 投资咨询号：Z0021167",
            "作者：汪国栋执业编号：F03101701；张英",
            "作者：汪国栋执业编号：Z0021167",
        ):
            with self.subTest(text=text):
                self.assertEqual(resolve_byline([text], [], _clean_person_name), (None, None, None))

    def test_institute_name_with_spaced_consult_certificate_from_source(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        path = Path("data/hibor/futures-reports-realtime-20250101-20261231/files/2026-11/2026-11-08/a86b9193a80fae59cddda1ac01454177.pdf")
        raw = path.read_bytes()
        self.assertTrue(hashlib.sha256(raw).hexdigest().startswith("24bb3ae86dbc"))
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            cover = doc[0].get_text("text")
        evidence = []
        self.assertEqual(resolve_byline([cover], [], _clean_person_name, evidence=evidence),
                         ("楼家豪", "Z0018424", None))
        self.assertTrue(any(s["rule"] == "institute_consultant" for s in evidence))
        for text in (
            "信达期货研究所：楼家豪\n联系人：楼家豪\n交易咨询从业证书号：Z0018424",
            "信达期货研究所：楼家豪\n交易咨询从业证书号：Z 0 0 1 8 4 2 4\n信达期货研究所：张三\n交易咨询从业证书号：Z0010000",
            "信达期货研究所：楼家豪\n交易咨询从业证书号：F0018424",
        ):
            with self.subTest(text=text):
                self.assertEqual(resolve_byline([text], [], _clean_person_name), (None, None, None))

    def test_cover_center_and_joined_name_dual_signatures_from_source(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        cases = (
            ("7c7a8e78eb60", "商品期货研报/01_上期所/20261123_国贸期货_沥青（BU）地缘溢价加速回吐，成本坍塌主导沥青补跌，供需边际转弱共振下行.pdf",
             "卢钊毅", "F3171622/Z0021177", "center_dual_credentials"),
            ("04b6238d3ccd", "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-11/2026-11-20/444417bd216d8319871ac842b1193c4e.pdf",
             "王军龙", "F03120816/Z0022960", "joined_name_dual_credentials"),
        )
        for prefix, path, name, cert, rule in cases:
            with self.subTest(name=name):
                raw = Path(path).read_bytes()
                self.assertTrue(hashlib.sha256(raw).hexdigest().startswith(prefix))
                with pymupdf.open(stream=raw, filetype="pdf") as doc:
                    page = doc[0].get_text("text")
                proof = []
                self.assertEqual(resolve_byline([page], [], _clean_person_name, evidence=proof),
                                 (name, cert, None))
                self.assertTrue(any(s["rule"] == rule and s["name"] == name for s in proof))
        for text in (
            "能源化工研究中心助理：陈国霖\n从业资格证号：F03157625 投资咨询证号：Z0021177",
            "能源化工研究中心：卢钊毅\n从业资格证号：F3171622 投资咨询证号：Z0021177\n能源化工研究中心：张三\n从业资格证号：F0000001 投资咨询证号：Z0000001",
            "王军龙从业资格证号：F03120816\n投资咨询证号：F03120816",
        ):
            with self.subTest(text=text):
                self.assertEqual(resolve_byline([text], [], _clean_person_name), (None, None, None))

    def test_unique_penultimate_signature_from_actual_four_page_report(self):
        import hashlib
        from pathlib import Path
        import pymupdf

        path = Path("data/hibor/futures-reports-realtime-20250101-20261231/files/2026-06/2026-06-30/526637f461597d191db1796fd981b874.pdf")
        raw = path.read_bytes()
        self.assertTrue(hashlib.sha256(raw).hexdigest().startswith("020fa9881baa"))
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            pages = [doc[i].get_text("text") for i in range(len(doc))]
        self.assertTrue(has_middle_signature(pages[-2]))
        self.assertEqual(resolve_byline(pages, [], _clean_person_name),
                         ("陈栋", "F0251793/Z0001617", None))
        self.assertFalse(has_middle_signature(
            "分析师团队介绍：\n姓名：陈栋\n从业资格证号：F0251793\n投资咨询证号：Z0001617"))
        self.assertFalse(has_middle_signature(
            "姓名：陈栋\n从业资格证号：F0251793\n姓名：李四\n投资咨询证号：Z0001617"))
        variant = Path("data/hibor/futures-reports-realtime-20250101-20261231/files/2026-04/2026-04-20/e29580915ae48e9737945742f870f919.pdf")
        variant_raw = variant.read_bytes()
        self.assertTrue(hashlib.sha256(variant_raw).hexdigest().startswith("ffdb16fa6cff"))
        with pymupdf.open(stream=variant_raw, filetype="pdf") as doc:
            variant_pages = [doc[i].get_text("text") for i in range(len(doc))]
        self.assertTrue(has_middle_signature(variant_pages[-2]))
        self.assertEqual(resolve_byline(variant_pages, [], _clean_person_name),
                         ("陈栋", "F0251793/Z0001617", None))

    def test_keep_plausible_unconfirmed_old_record(self):
        old = {"analyst_name": "张三"}
        self.assertTrue(
            preserve_unresolved_byline(
                old, {"identity_version": "v", "byline_status": "unresolved"}
            )
        )
        self.assertFalse(
            preserve_unresolved_byline(
                old, {"identity_version": "v", "byline_status": "multiple"}
            )
        )
        self.assertFalse(
            preserve_unresolved_byline(
                {"analyst_name": "姓名"},
                {"identity_version": "v", "byline_status": "unresolved"},
            )
        )


class ImplicationTests(unittest.TestCase):
    def view(self, quote="高位震荡运行", **changes):
        return dict(
            {
                "quote": quote,
                "statement": quote,
                "evidence": {"matched_text": quote},
                "stance_type": "price_outlook",
                "topic_slot": "price",
                "target_product": "锡",
                "price_implication": "unknown",
                "price_direction": "range",
                "direction": "range",
                "review_status": "code_validated",
            },
            **changes,
        )

    def test_evidence_and_scope(self):
        self.assertEqual(derived_price_implication(self.view()), "range")
        self.assertEqual(
            derived_price_implication(
                self.view("多空分歧", price_direction=None, direction="unknown")
            ),
            "two_sided",
        )
        self.assertEqual(
            derived_price_implication(
                self.view(
                    "进口与去库并存，甲醇多空分歧明显。",
                    target_product="甲醇",
                    stance_type="fundamental_driver",
                    price_direction=None,
                    direction="unknown",
                )
            ),
            "two_sided",
        )
        for v in (
            self.view("白银跟随黄金，等待方向选择"),
            self.view("美豆震荡偏弱，国内豆粕跟随波动"),
            self.view("多空分歧，短期预计维持宽幅调整"),
            self.view(condition_text="若减产"),
            self.view(review_status="needs_revision"),
            self.view(evidence={}),
            self.view(topic_slot="inventory"),
            self.view("震荡偏强", price_direction="down"),
        ):
            self.assertIsNone(derived_price_implication(v))


class SignedSectionTests(unittest.TestCase):
    def test_section_binding_uses_product_quote_page_and_signature(self):
        from agent.section_bylines import bind_sections

        pages = [
            "股指\n【行情资讯】\n股指今日偏弱震荡\n（分析师：李四，交易咨询号：Z0123456；张三，从业资格号：F0123456）\n国债\n【行情资讯】",
            "【策略观点】\n预计短期国债期货维持偏强震荡\n（分析师：程靖茹，交易咨询号：Z0024328）\n铜\n【行情资讯】\n铜价预计短期维持偏强震荡",
        ]
        v = {
            "item_id": "v",
            "page_number": 2,
            "quote": "预计短期国债期货维持偏强震荡",
            "target_product": "国债期货",
            "review_status": "code_validated",
            "attribution_kind": "author",
            "evidence": {"matched_text": "预计短期国债期货维持偏强震荡"},
        }
        self.assertEqual(bind_sections(pages, [v])["v"]["cert"], "Z0024328")
        for change in (
            {"page_number": 1},
            {"target_product": "铜"},
            {"attribution_kind": "third_party"},
            {"evidence": {}},
        ):
            self.assertEqual(bind_sections(pages, [dict(v, **change)]), {})


class CachedOcrBylineTests(unittest.TestCase):
    def test_real_explicit_dual_credentials_artifacts(self):
        from agent.ocr_byline import resolve_cached_ocr
        from agent.paths import ROOT

        cases = (
            ("000cef3c132059f17c39396020d47e85a2c69a23cdd46039d315931249796ccf", 3, "安致远", "F03143832/Z0022799"),
            ("001f8ed8006646382e39d1b9fb7bf233a2aec0145536038f68e0b36b5ff2d781", 4, "漆建华", "F03099134/Z0017731"),
        )
        for sha, pages, name, cert in cases:
            if not (ROOT / "artifacts" / sha).exists():
                self.skipTest("archived OCR artifact unavailable")
            with self.subTest(sha=sha):
                found = resolve_cached_ocr(sha, pages, _clean_person_name)
                self.assertEqual(found[:2], (name, cert))
                self.assertEqual(found[2]["pages"][0]["rule"], "explicit_dual_credentials")
                self.assertIn(name, found[2]["pages"][0]["signature_text"])

    def test_bound_signature_requires_matching_source_render_and_confident_local_text(
        self,
    ):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        from agent.ocr_byline import resolve_cached_ocr
        from agent.paths import ROOT
        from agent.prepare import PARSER_VERSION, _parse_key

        sha = "1" * 64
        config = {"parser_version": PARSER_VERSION, "ocr": "rapidocr_onnxruntime-1.4.4"}
        key = _parse_key(config)
        image_hash = "2" * 64
        author = {
            "text": "撰写人：孙昭君",
            "bbox": [0.1, 0.11, 0.22, 0.15],
            "id": "p1-ocr1",
            "confidence": 0.998,
        }
        cert = {
            "text": "执业资格号：F3047243",
            "bbox": [0.1, 0.16, 0.35, 0.20],
            "id": "p1-ocr2",
            "confidence": 0.998,
        }
        ocr = {
            "engine": config["ocr"],
            "lines": [author, cert],
            "render_sha256": image_hash,
        }
        page = {
            "page_number": 1,
            "ocr_status": "complete",
            "image_sha256": image_hash,
            "ocr": ocr,
        }
        doc = {
            "status": "prepared",
            "sha256": sha,
            "page_count": 1,
            "parser_version": PARSER_VERSION,
            "parse_config": config,
            "parse_key": key,
            "pages": [page],
        }
        with (
            TemporaryDirectory(dir=ROOT / "tmp") as tmp,
            patch("agent.ocr_byline.ROOT", Path(tmp)),
        ):
            path = Path(tmp) / "artifacts" / sha / "parse" / key / "prepared.json"
            path.parent.mkdir(parents=True)

            def check():
                path.write_text(json.dumps(doc))
                return resolve_cached_ocr(sha, 1, _clean_person_name)

            self.assertEqual(check()[:2], ("孙昭君", "F3047243"))
            for obj, k, bad in [
                (author, "confidence", 0.7),
                (cert, "bbox", [0.8, 0.6, 0.95, 0.8]),
                (doc, "sha256", "3" * 64),
                (ocr, "render_sha256", "4" * 64),
                (author, "text", "审核人：孙昭君"),
            ]:
                with self.subTest(field=k), patch.dict(obj, {k: bad}):
                    self.assertIsNone(check())
