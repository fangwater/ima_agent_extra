import unittest

from agent import printed_analysts as pa

D = {"Z0000001": "张一", "Z0000002": "李二", "Z0000003": "王三", "Z0000004": "赵四", "Z0000005": "钱五",
     "Z0000006": "孙六", "F03000001": "张一", "F03000009": "周九"}
PAD = "库存变化不大，价格震荡运行。" * 20


def view(quote, product="沥青", page=1):
    return {"quote": quote, "product": product, "page": page}


class RosterTests(unittest.TestCase):
    def roster(self, text, words=()):
        return pa.roster([(PAD + "\n" + text, list(words))], D)

    def test_complete_roster_may_exceed_the_three_catalogue_names(self):
        r = self.roster("张一\nZ0000001\n李二\nZ0000002\n王三\nZ0000003\n赵四\nZ0000004")
        self.assertEqual((r["status"], [p["name"] for p in r["people"]]), ("complete", ["张一", "李二", "王三", "赵四"]))

    def test_six_signers_are_a_team(self):
        text = "\n".join(f"{D[f'Z000000{i}']}\nZ000000{i}" for i in range(1, 7))
        self.assertEqual(self.roster(text)["status"], "team")

    def test_front_page_signer_beats_the_closing_staff_list(self):
        staff = "\n".join(f"{D[f'Z000000{i}']}\nZ000000{i}" for i in range(1, 7))
        run = lambda front: pa.roster([(PAD + front, []), (staff, [])], D)
        r = run("研究员：张一 联系方式：1\n交易咨询号：Z0000001")
        self.assertEqual((r["status"], [p["name"] for p in r["people"]]), ("complete", ["张一"]))
        self.assertEqual(run("张一\nZ0000001")["status"], "team")

    def test_separate_section_signers_are_not_coauthors(self):
        pages = [(PAD + "张一\nZ0000001", []), (PAD + "李二\nZ0000002", [])]
        self.assertEqual(pa.roster(pages, D)["status"], "sections")

    def test_reviewers_are_not_authors(self):
        r = self.roster("张一\n从业资格号：F03000001\n投资咨询号：Z0000001\n审核人：李二\n审核人投资咨询号：Z0000002")
        self.assertEqual([p["name"] for p in r["people"]], ["张一"])
        r = self.roster("编辑：张一\nZ0000001\n审核：王三：Z0000003\n复核：李二\nZ0000002")
        self.assertEqual([p["name"] for p in r["people"]], ["张一"])

    def test_catalogue_confirms_an_unrecognised_credential(self):
        run = lambda text, listed: pa.roster([(PAD + "\n" + text, [])], D, listed)
        r = run("研究员-马芸\n资格证号：Z0018708", ["马芸"])
        self.assertEqual((r["status"], r["people"][0]["name"], r["people"][0]["codes"]), ("complete", "马芸", ["Z0018708"]))
        self.assertEqual(run("研究员-某君\n资格证号：Z0018708", ["马芸"])["status"], "unknown_code")
        # Two unknown signers behind one unresolved name of a possibly cut-off list.
        r = run("张一 Z0000001 李二 Z0000002 马芸 Z0018708 某君 Z0018709", ["张一", "李二", "马芸"])
        self.assertEqual(r["status"], "unknown_code")
        # The reviewer is never promoted to author by the catalogue.
        self.assertEqual(run("审核人：马芸\nZ0018708", ["马芸"])["status"], "no_signature")
        # Known signer outside the catalogue list: the sources disagree.
        self.assertEqual(run("张一 Z0000001 马芸 Z0018708", ["马芸"])["status"], "unknown_code")

    def test_byline_without_credentials_needs_its_label(self):
        run = lambda text: pa.roster([(PAD + "\n" + text, [])], D, ["马芸"])
        self.assertEqual(run("研究员：马芸")["status"], "complete")
        self.assertEqual(run("会议由马芸主持")["status"], "no_signature")

    def test_contacts_are_not_authors(self):
        words = [(88, 109, 120, 118, "张一"), (44, 173, 80, 180, "联系人"), (88, 202, 120, 210, "李二")]
        r = self.roster("张一\nZ0000001\n联系人\n李二\nZ0000002", words)
        self.assertEqual([p["name"] for p in r["people"]], ["张一"])

    def test_code_without_its_owner_name_is_refused(self):
        self.assertEqual(self.roster("张一\nZ0000001\n某人\nZ0000002")["status"], "unknown_code")

    def test_assistants_without_advisory_code_need_a_label_or_listing(self):
        text = "张一\nZ0000001\n周九\nF03000009"
        names = lambda r: [p["name"] for p in r["people"]]
        self.assertEqual(names(self.roster(text)), ["张一"])
        self.assertEqual(names(self.roster(text.replace("周九", "研究员：周九"))), ["张一", "周九"])
        self.assertEqual(names(pa.roster([(PAD + text, [])], D, {"周九"})), ["张一", "周九"])

    def test_image_pdf_is_not_a_signature(self):
        self.assertEqual(pa.roster([("", [])], D)["status"], "no_text")


class LearnTests(unittest.TestCase):
    def test_columns_do_not_shift_to_a_colleague(self):
        words = [(88, 109, 0, 0, "张一"), (259, 109, 0, 0, "李二"), (88, 138, 0, 0, "投资咨询号：Z0000001"),
                 (259, 138, 0, 0, "投资咨询号：Z0000002")]
        self.assertEqual(pa.learn_pairs("", words, {"张一", "李二"}), {("Z0000001", "张一"), ("Z0000002", "李二")})

    def test_labelled_names_drop_the_following_credential_words(self):
        self.assertEqual(pa.learn_pairs("研究员：黄莹\n期货从业证号：F03000001\n投资咨询证号：Z0000001", [], set()),
                         {("F03000001", "黄莹"), ("Z0000001", "黄莹")})
        self.assertEqual(pa.learn_pairs("研究员：王海峰\n021-60635728\nw@ccb.com\n期货从业资格号：F0230741", [], set()),
                         {("F0230741", "王海峰")})
        self.assertEqual(pa.learn_pairs("库存回升期货从业资格号：F0230741", [], set()), set())

    def test_side_by_side_columns_in_text_order_teach_nothing(self):
        text = "姓名：涂伟华\n姓名：毕慧\n从业资格证号：F3060359\n从业资格证号：F0268536\n投资咨询证号：Z0011688"
        self.assertEqual(pa.learn_pairs(text, [], {"涂伟华", "毕慧"}), set())

    def test_source_priority_and_disputes(self):
        merged, disputed = pa.merge_directories(
            {"Z0000001": "张一", "Z0000002": "李二"}, {"Z0000002": "王三", "Z0000003": "赵四"})
        self.assertEqual((merged, disputed), ({"Z0000001": "张一", "Z0000003": "赵四"}, {"Z0000002"}))

    def test_a_misread_word_cannot_contest_a_signature(self):
        merged, disputed = pa.merge_directories({"Z0000001": "张一"}, {"Z0000001": "研究所"}, {"张一", "李二"})
        self.assertEqual((merged, disputed), ({"Z0000001": "张一"}, set()))
        self.assertEqual(pa.merge_directories({"Z0000001": "张一"}, {"Z0000001": "李二"}, {"张一", "李二"})[1], {"Z0000001"})

    def test_headings_above_a_code_are_not_people(self):
        for heading in ("简介", "有色", "碳酸锂", "研究所"):
            words = [(88, 109, 0, 0, heading), (88, 138, 0, 0, "Z0000001")]
            self.assertEqual(pa.learn_pairs("", words, {"张一"}), set(), heading)

    def test_table_rows_and_one_line_signatures(self):
        text = "研究员\n资格证号\n咨询证号\n陈为昌\nF03122993\nZ0019850\n李海蓉\nF3051567\nZ0015849"
        self.assertEqual(pa.learn_pairs(text, [], set()), {
            ("F03122993", "陈为昌"), ("Z0019850", "陈为昌"), ("F03051567", "李海蓉"), ("Z0015849", "李海蓉")})
        self.assertEqual(pa.learn_pairs("唐立       投资咨询从业资格号：Z0021100   a@b.c", [], set()), {("Z0021100", "唐立")})
        for columns in ("张一\n李二\nZ0000001\nZ0000002", "张一\nZ0000001\nZ0000002"):
            self.assertEqual(pa.learn_pairs(columns, [], set()), set())

    def test_sole_listed_author_owns_the_sole_credential(self):
        text = "制作人：郝旭彤\n投资咨询资格：Z0013677\n"
        self.assertEqual(pa.sole_pairs([(text, [])], ["郝旭彤"]), {("Z0013677", "郝旭彤")})
        self.assertEqual(pa.sole_pairs([(text + "Z0013678", [])], ["郝旭彤"]), set())
        self.assertEqual(pa.sole_pairs([(text, [])], ["郝旭彤", "张一"]), set())
        self.assertEqual(pa.sole_pairs([("审核人：郝旭彤\nZ0013677", [])], ["郝旭彤"]), set())

    def test_rows_with_title_and_research_area(self):
        text = "张秀睿\n中级分析师\n工业硅\nF03099436\nZ0021022\n斯小伟\n油脂油料研究员\n从业资格号：F03114441\n交易咨询号：Z0022498"
        self.assertEqual(pa.learn_pairs(text, [], {"斯小伟"}), {
            ("F03099436", "张秀睿"), ("Z0021022", "张秀睿"), ("F03114441", "斯小伟"), ("Z0022498", "斯小伟")})

    def test_consecutive_blocks_and_bars(self):
        text = "余典\n从业资格号 F03122523\n投资咨询号 Z0019832\n陶存辉\n从业资格号 F03099559\n投资咨询号 Z0020955"
        self.assertIn(("Z0019832", "余典"), pa.learn_pairs(text, [], {"余典", "陶存辉"}))
        self.assertIn(("Z0014660", "封帆"), pa.learn_pairs(
            "封  帆 | 021-60827969 | fengfan@htfc.com |从业资格号：F03036024 |投资咨询号：Z0014660", [], {"封帆"}))
        self.assertEqual(pa.learn_pairs("涂伟华\n毕慧\n从业资格号：F03060359\n投资咨询号：Z0011688", [], {"涂伟华", "毕慧"}), set())

    def test_bracketed_signatures_teach_each_owner(self):
        text = "以上评论由分析师廖臣悦（Z0022951）、徐晨曦（Z0001908）及助理分析师康全贵（F03148699）提供"
        self.assertEqual(pa.learn_pairs(text, [], set()),
                         {("Z0022951", "廖臣悦"), ("Z0001908", "徐晨曦"), ("F03148699", "康全贵")})

    def test_directory_requires_repetition_and_dominance(self):
        self.assertEqual(pa.build_directory([("Z0000001", "张一", 9), ("Z0000001", "李二", 5), ("Z0000002", "李二", 2)]), {})
        self.assertEqual(pa.build_directory([("Z0020036", "董子勖", 15), ("Z0020036", "董子", 9)]), {"Z0020036": "董子勖"})
        self.assertEqual(pa.build_directory([("Z0000001", "张一", 9), ("Z0000001", "张一山", 1)]), {"Z0000001": "张一"})


class TailTests(unittest.TestCase):
    signed = "沥青\n【相关资讯】\n库存变化\n【逻辑分析】\n沥青价格或保持相对低位运行。\n（姓名：张一 投资咨询证号：Z0000001 观点仅供参考）\n"

    def test_quote_takes_the_signature_that_closes_its_section(self):
        people, reason = pa.bind_tail([self.signed], view("沥青价格或保持相对低位运行。"), D)
        self.assertEqual((people[0]["name"], reason), ("张一", "ok"))

    def test_closing_note_names_only_advisory_analysts(self):
        text = "【行情资讯】\n沥青价格维持低位震荡运行。\n（分析师：张一，交易咨询号：Z0000001；周九，从业资格号：F03000009）\n"
        q = view("沥青价格维持低位震荡运行。")
        self.assertEqual(pa.bind_note([text], q, D), ([{"name": "张一", "codes": ["Z0000001"]}], "ok"))
        self.assertEqual(pa.bind_note(["沥青价格维持低位震荡运行。\n铁矿\n" + text.replace("沥青", "铁矿")], q, D)[1],
                         "another_section_starts")

    def test_unsigned_section_never_borrows_the_next_signature(self):
        text = "钢材\n【逻辑分析】\n钢材短期维持高位走势震荡。\n铁矿\n【相关资讯】\n" + self.signed
        self.assertEqual(pa.bind_tail([text], view("钢材短期维持高位走势震荡。"), D), (None, "another_section_starts"))

    def test_name_and_code_must_agree(self):
        text = self.signed.replace("Z0000001", "Z0000002")
        self.assertEqual(pa.bind_tail([text], view("沥青价格或保持相对低位运行。"), D)[1], "unknown_signer")


class HeadTests(unittest.TestCase):
    pages = ["观点与策略\n铜：库存减少，支撑价格\n3\n铝：区间震荡\n4",
             "研究所",
             "铜：库存减少，支撑价格\n张一 投资咨询从业资格号：Z0000001\n李二（联系人） 期货从业资格号：F03000009\n铜价受支撑",
             "铝：区间震荡\n李二 投资咨询从业资格号：Z0000002\n王三 投资咨询从业资格号：Z0000003\n铝价震荡",
             "铝库存续降"]

    def bind(self, *args, **kwargs):
        return pa.bind_head(self.pages, view(*args, **kwargs), pa.head_sections(self.pages, D))

    def test_section_continuation_page_and_contents_headline(self):
        self.assertEqual([p["name"] for p in self.bind("铝库存续降", "铝", 5)[0]], ["李二", "王三"])
        self.assertEqual([p["name"] for p in self.bind("铜：库存减少，支撑价格", "铜", 1)[0]], ["张一"])

    def test_other_product_in_the_section_is_refused(self):
        self.assertEqual(self.bind("铝库存续降", "白糖", 5), (None, "product_differs"))


class RoleTests(unittest.TestCase):
    def test_letter_spaced_role_and_name(self):
        text = "负责人：李\n二\n从业资格号：F03000001\n成\n材：张一\n从业资格号：F03000001\n投资咨询号：Z0000001\n"
        self.assertEqual({k: v[0]["name"] for k, v in pa.printed_roles(text, D).items()}, {"成材": "张一"})


class ScannedAndGroupTests(unittest.TestCase):
    def test_ocr_codes_split_and_one_misread_character_allowed(self):
        d = {"Z0003096": "胡华钎"}
        lines = [{"text": "胡华针高级分析师", "bbox": [.6, .1, .8, .12], "confidence": .98},
                 {"text": "F0285606Z0003096", "bbox": [.6, .13, .8, .15], "confidence": .98}]
        page = pa.ocr_page(lines)
        self.assertIn("F0285606 Z0003096", page[0])
        self.assertEqual(pa.bind_page([page], view("x"), d)[0][0]["name"], "胡华钎")
        self.assertFalse(pa.owner_printed("李二", "李三王二"))

    def test_code_alone_needs_same_institution_and_no_other_name(self):
        d = {"Z0000001": "张一", "Z0000002": "李二"}
        page = lambda *t: ("", [(.1, .1, .2, .12, x) for x in t])
        own = {"Z0000001", "Z0000002"}
        self.assertEqual(pa.bind_page([page("Z0000001")], view("x"), d, own)[0][0]["name"], "张一")
        self.assertEqual(pa.bind_page([page("Z0000001")], view("x"), d)[1], "unknown_signer")
        self.assertEqual(pa.bind_page([page("李二", "Z0000001")], view("x"), d, own)[1], "unknown_signer")

    def test_page_signature_must_belong_to_that_page(self):
        page = pa.ocr_page([{"text": "张一 Z0000001", "bbox": [.6, .1, .8, .12], "confidence": .99}])
        self.assertEqual(pa.bind_page([page, ("", [])], view("x", page=2), D), (None, "no_signature"))

    def test_group_signature_excludes_assistants(self):
        text = "沥青价格低位震荡运行为主。\n以上评论由分析师张一（Z0000001）、李二（Z0000002）及助理分析师周九（F03000009）提供。"
        self.assertEqual([p["name"] for p in pa.bind_group([text], view("沥青价格低位震荡运行为主。"), D)[0]], ["张一", "李二"])
        self.assertEqual(pa.bind_group([text.replace("李二", "某某")], view("沥青价格低位震荡运行为主。"), D)[1], "unknown_signer")


class DutyTests(unittest.TestCase):
    table = ("板块\n品种\n分析师\n从业资格号\n交易咨询从业证书号\n软商品\n棉花、白糖\n张一\nF03000001\nZ0000001\n"
             "黑色\n螺矿、煤焦\n李二\nF03000002\nZ0000002\n王三\nF03000003\nZ0000003\n免责声明：")

    def test_table_groups(self):
        rows = pa.duty_table(self.table, D)
        self.assertEqual([p["name"] for p in pa.bind_duty({"product": "白糖"}, rows)[0]], ["张一"])
        self.assertEqual([p["name"] for p in pa.bind_duty({"product": "铁矿石"}, rows)[0]], ["李二", "王三"])
        self.assertEqual(pa.bind_duty({"product": "铜"}, rows), (None, "no_duty"))

    def test_unrecognised_row_blocks_only_its_group(self):
        rows = pa.duty_table(self.table.replace("王三", "某某"), D)
        self.assertEqual(pa.bind_duty({"product": "铁矿石"}, rows)[1], "unknown_signer")
        self.assertEqual(pa.bind_duty({"product": "棉花"}, rows)[1], "ok")

    def test_duty_line_between_name_and_code(self):
        text = "张一\n组长、生鲜品研究员\n从业资格号：F03000001\n周九\n白糖、棉花研究员\n从业资格号：F03000009\n"
        rows = pa.duties(text, D)
        self.assertEqual([p["name"] for p in pa.bind_duty({"product": "棉花"}, rows)[0]], ["周九"])
        self.assertEqual([p["name"] for p in pa.bind_duty({"product": "生猪"}, rows)[0]], ["张一"])

    def test_bracketed_products(self):
        rows = pa.duties("研究员：张一（工业硅/多晶\n硅）\n期货从业资格号：F03000001\n研究员：李二(纸浆)\n", D)
        self.assertEqual([p["name"] for p in pa.bind_duty({"product": "工业硅"}, rows)[0]], ["张一"])
        self.assertEqual(pa.bind_duty({"product": "纸浆"}, rows)[1], "no_duty")


class AuditRegressionTests(unittest.TestCase):
    """Failures found while checking the 2025/2026 output against source PDFs."""

    def test_misread_name_folds_only_toward_the_catalogued_spelling(self):
        rows = [("Z0016553", "韩惊", 60), ("Z0016553", "韩倞", 40)]
        self.assertEqual(pa.build_directory(rows, catalogued={"韩倞": 504, "韩惊": 37}), {"Z0016553": "韩倞"})
        self.assertEqual(pa.build_directory(rows, catalogued={"韩倞": 50, "韩惊": 37}), {})
        self.assertEqual(pa.build_directory([("Z0016553", "韩惊", 60), ("Z0016553", "王倞", 40)],
                                            catalogued={"王倞": 504}), {})

    def test_reviewers_in_every_printed_form(self):
        self.assertEqual(pa.reviewers("审核人：李明玉；审核人执业资格号：F0299477"), {"李明玉"})
        self.assertEqual(pa.reviewers("初审：\n张莎：从业资格号：F03088817"), {"张莎"})
        self.assertIn("严丽丽", pa.reviewers("【审核人：严丽丽】【审核人从业资格号：F3030757】"))
        self.assertEqual(pa.reviewers("初审：潘兆敏：从业资格号：F3064781"), {"潘兆敏"})
        self.assertEqual(pa.reviewers("分析师：李瑶瑶执业资格号：F3060236"), set())

    def test_contact_code_is_not_the_sole_authors(self):
        page = lambda t: [(t, [])]
        both = "研究所李亚飞投资咨询从业资格号：Z0021184研究所·金园园（联系人）从业资格号：F03134630"
        self.assertEqual(pa.sole_pairs(page(both), ["李亚飞"]), {("Z0021184", "李亚飞")})
        self.assertEqual(pa.sole_pairs(page("李亚飞 jinyuanyuan 锰硅期货从业资格号F03134630"), ["李亚飞"]), set())
        self.assertEqual(pa.sole_pairs(page("李亚飞从业资格号：F03000001投资咨询号：Z0021184"), ["李亚飞"]),
                         {("F03000001", "李亚飞"), ("Z0021184", "李亚飞")})

    def test_codes_glued_by_line_joining_do_not_crash(self):
        text = "李亚飞\nF03000001从业\nZ0021184\n12"
        self.assertEqual(len(pa.sole_pairs([(text, [])], ["李亚飞"])), 2)

    def test_second_analyst_heading_closes_contacts(self):
        words = [(0, y, 1, y + 1, t) for y, t in ((10, "分析师："), (20, "张一"), (30, "联系人："), (40, "周九"),
                                                  (50, "分析师："), (60, "李二"))]
        self.assertEqual(pa._contact_names(words) & {"张一", "周九", "李二"}, {"周九"})

    def test_reviewer_credentials_never_reach_the_author(self):
        text = "蒋琴期货交易咨询业务资格：审核：石舒宇，期货从业资格号：F03117664，期货交易咨询证书号：Z0022772请务必阅读"
        self.assertEqual(pa.reviewer_codes([(text, [])]), {"F03117664", "Z0022772"})
        self.assertEqual(pa.reviewer_codes([("审核：李文涛投资咨询证号：Z0015640作者：姜振飞从业资格证号：F03143941", [])]),
                         {"Z0015640"})
        self.assertEqual(pa.sole_pairs([(text, [])], ["蒋琴"]), set())

    def test_copied_template_code_goes_to_the_colleague_without_another(self):
        signed = {"Z0015142": "沈忱", "Z0015885": "沈忱", "F03118729": "王玺圳"}
        layout = {"Z0015142": "彭烜", "F03118729": "刘倩楠", "F03013727": "刘倩楠"}
        merged, disputed = pa.merge_directories(signed, layout, {"彭烜", "刘倩楠", "沈忱", "王玺圳"})
        self.assertEqual((merged["Z0015142"], merged["F03118729"], disputed), ("彭烜", "王玺圳", set()))

    def test_author_who_also_reviews_stays_author(self):
        text = "研究员：李雨馨从业资格号：F3023505投资咨询号：Z0013987初审：潘兆敏：从业资格号：F3064781复审：李雨馨：从业资格号：F3023505"
        self.assertEqual(pa.reviewers(text), {"潘兆敏"})
        self.assertEqual(pa.reviewer_codes([(text, [])]), {"F03064781"})
        self.assertEqual(pa.reviewer_codes([("审核人执业资格号：F0256332审核人咨询资格号：Z0003042本报告", [])]),
                         {"F0256332", "Z0003042"})

    def test_catalogue_completes_partly_known_signers(self):
        pad = "行情" * 120
        run = lambda text, listed, d=D: pa.roster([(text + pad, [])], d, listed)
        sole = run("李二F03000002\nZ0099999\n", ["李二"], {"F03000002": "李二"})
        self.assertEqual((sole["status"], sole["people"][0]["codes"]), ("complete", ["F03000002", "Z0099999"]))
        four = "某甲Z0088888张一Z0000001李二Z0000002王三Z0000003"
        self.assertEqual([p["name"] for p in run(four, ["某甲", "张一", "李二"])["people"]], ["某甲", "张一", "李二", "王三"])
        self.assertEqual(run(four, ["某甲", "张一"])["status"], "unknown_code")

    def test_catalogue_misspelling_is_not_a_second_signer(self):
        text = "韩惊高级分析师Z0016553\n张一Z0000001" + "行情" * 120
        d = {**D, "Z0016553": "韩倞"}
        self.assertEqual([p["name"] for p in pa.roster([(text, [])], d, ["韩惊", "张一"])["people"]], ["韩倞", "张一"])

    def test_colleagues_code_is_not_assigned_to_the_printed_author(self):
        text = "研究员：曹柏泉（从业资格号：F03000001；投资咨询从业证书号：Z0000001)" + "行情" * 120
        result = pa.roster([(text, [])], D, ["曹柏泉"], frozenset({"F03000001", "Z0000001"}))
        self.assertEqual([(p["name"], p["codes"]) for p in result["people"]], [("曹柏泉", [])])

    def test_unversioned_signer_does_not_hide_section_signatures(self):
        from agent.run_printed_analysts import series_of
        report = {"institution": "广发期货", "title": "20251112_广发期货_《有色》日报.pdf", "name": "周敏波", "status": ""}
        self.assertEqual(series_of(report), "page")
        self.assertIsNone(series_of({**report, "status": "resolved"}))

    def test_named_writer_apart_from_staff_list(self):
        pad = "行情" * 120
        staff = "张一从业资格号：F03000001交易咨询号：Z0000001李二从业资格号：F03000002交易咨询号：Z0000002"
        names = lambda head, listed: [p["name"] for p in pa.roster([(head + pad + staff, [])], D, listed)["people"]]
        self.assertEqual(names("本文撰写者：李二", ["李二"]), ["李二"])
        self.assertEqual(names("资源品团队研究员介绍", ["李二"]), ["李二"])
        self.assertEqual(names("", ["李二"]), ["张一", "李二"])


if __name__ == "__main__":
    unittest.main()
