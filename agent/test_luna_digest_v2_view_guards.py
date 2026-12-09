"""Regression examples for versioned source-bound analyst view guards."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from agent.luna_digest_v2_contract import VIEW_GUARD_V4, VIEW_GUARD_V5, VIEW_GUARD_V6, VIEW_GUARD_V7, VIEW_GUARD_V8, VIEW_GUARD_VERSION, project_page_extraction
from agent.luna_digest_v2_reproject import reproject_bundle_dir
from agent.recover_pending_views import _source_guard_withdrawal
from agent.luna_digest_v2_runner import TEXT_VIEWS_VERSION
from agent.paths import ROOT, write_json
from agent.test_luna_digest_v2_m4 import page, view


SHA = "a" * 64
PP_VIEW = (
    "成本支撑好转，现货涨价，上中游库存季节性下滑，供需矛盾并不突出。"
    "关注后续补库需求，短期逢低偏多。"
)
PP_BLOCK = (
    "资料来源：IFIND，中辉期货研究院\n"
    "【行情回顾】：L-PP05 价差日环比+32 元/吨，PP-3MA05 价差环比-52 元/吨。\n"
    "【基本逻辑】成本端，丙烯价格上涨，成本支撑好转。综上，\n"
    "成本支撑好转，现货涨价，上中游库存季节性下滑，供需矛盾并不突出。关注后续补库需求，短\n"
    "期逢低偏多。\n"
    "【策略推荐】：短期低多对待，PP 关注【7350-7450】。"
)


class ViewGuardTests(unittest.TestCase):
    def test_supply_prompts_cover_each_stage_without_changing_pinned_versions(self):
        from agent import luna_digest_v2_runner as runner
        for prompt in (runner.MULTI_PAGE_TEXT_EXTRACT_PROMPT, runner.MULTI_PAGE_VIEWS_ONLY_PROMPT,
                       runner.PAGE_EXTRACT_PROMPT, runner.SINGLE_PAGE_RECALL_PROMPT,
                       runner.BATCH_REVIEW_PROMPT, runner.SCOPED_VIEW_PATCH_PROMPT):
            for enforce in (True, False):
                with self.subTest(stage=prompt[:80], enforce=enforce):
                    before = runner._view_output_prompt(prompt, enforce)
                    self.assertEqual(runner._view_output_prompt(prompt, enforce, VIEW_GUARD_V7), before)
                    updated = runner._view_output_prompt(prompt, enforce, VIEW_GUARD_V8)
                    self.assertEqual(updated.count("For supply views, bind the product"), 1)
                    self.assertNotIn("Static high/low persistence", updated)
                    self.assertNotIn("E.g. 供给收缩/去库 ->", updated)
                    self.assertTrue(updated.endswith("Input JSON follows:\n"))

    def test_supply_diagnostic_survives_both_recovery_paths(self):
        from agent.bound_view_recovery import recover_view
        quote = "长期来看，全球平衡表依然相对我国平衡表来看略显过剩。"
        raw = view(quote=quote, statement="全球铁矿绝对过剩。", target_product="铁矿石", subject="铁矿石",
                   topic_slot="supply", stance_type="fundamental_driver", metric_direction="loose_or_build",
                   direction="down", price_direction="down", price_implication="bearish", price_level="high")
        source = page(1, quote)
        for price in ({"price_direction": "down", "price_implication": "bearish"},
                      {"price_direction": None, "price_implication": "unknown", "direction": "unknown"}):
            item = {**raw, **price}
            for repair in (True, False):
                fresh, = project_page_extraction({"views": [item]}, source, SHA, report_products=["铁矿石"],
                                                 view_guard_version=VIEW_GUARD_V8, apply_evidence_repairs=repair)["views"]
                self.assertIn("supply_balance_fields_not_bound", fresh["diagnostics"])
                for field in ("direction", "price_level", "price_direction", "price_implication"):
                    self.assertEqual(fresh[field], item[field])
            archived = {**fresh, "diagnostics": ["non_price_topic_cannot_assert_price_direction"]}
            self.assertIsNone(recover_view(archived, source, SHA, ["铁矿石"], view_guard_version=VIEW_GUARD_V8))

    def test_historical_supply_changes_require_matching_field_audit(self):
        from agent.recover_pending_views import _supply_balance_change
        old = {**view(), "review_status": "needs_code_repair", "topic_slot": "supply",
               "stance_type": "fundamental_driver", "price_implication": "bearish", "price_direction": "down",
               "direction": "down", "diagnostics": ["non_price_topic_cannot_assert_price_direction"]}
        for code, implication in (("bound_supply_balance_only", "unknown"),
                                  ("bound_supply_balance_price_pressure", "bearish")):
            fields = {"price_direction": None, "direction": "unknown"}
            if implication != old["price_implication"]:
                fields["price_implication"] = implication
            audit = [{"field": key, "from": old[key], "to": value, "rule_version": VIEW_GUARD_V8, "code": code,
                      "source_binding": {"block_ids": ["p1-b1"]}} for key, value in fields.items()]
            fixed = {**old, **fields, "review_status": "code_validated", "diagnostics": [], "code_repairs": audit}
            self.assertTrue(_supply_balance_change(old, fixed, audit))
            self.assertFalse(_supply_balance_change(old, {**fixed, "statement": "价格将下跌。"}, audit))
            self.assertFalse(_supply_balance_change(old, fixed, audit[1:]))
            self.assertFalse(_supply_balance_change(old, fixed, [{**r, "source_binding": {}} for r in audit]))
            alien = [{**r, "code": "bound_view_recovery"} for r in audit]
            self.assertFalse(_supply_balance_change(old, {**fixed, "code_repairs": alien}, alien))
            self.assertFalse(_supply_balance_change({**old, "review_status": "verified"}, fixed, audit, admitted=True))

    def test_unsupported_admitted_price_effect_returns_to_pending_with_original_fields(self):
        from agent.recover_pending_views import _recheck_supply_item, VIEW_FIELDS
        text = "中长期铁矿供应压力依旧较大，供需偏宽松格局或继续维持。"
        source = page(1, text)
        raw = view(quote=text, statement=text, target_product="铁矿石", subject="铁矿石",
                   topic_slot="supply", stance_type="fundamental_driver", metric_direction="loose_or_build",
                   price_direction=None, price_implication="bearish", direction="down",
                   driver_tags=["需求转弱"], horizon_text="中长期", horizon_bucket="long_term")
        original, = project_page_extraction({"views": [raw]}, source, SHA, view_guard_version=VIEW_GUARD_V7,
                                            apply_evidence_repairs=False)["views"]
        old = {**original, "review_status": "code_validated"}
        checked = _recheck_supply_item(old, source, SHA, ["铁矿石"], VIEW_GUARD_V8, True)
        self.assertEqual(checked["review_status"], "needs_code_repair")
        self.assertEqual(checked["diagnostics"], ["supply_balance_fields_not_bound"])
        self.assertEqual([old[k] for k in VIEW_FIELDS], [checked[k] for k in VIEW_FIELDS])
        for changed in ({**old, "review_status": "verified"},
                        {**old, "evidence": {**old["evidence"], "bboxes": [[0.1, 0.3, 0.5, 0.4]]}}):
            self.assertIsNone(_recheck_supply_item(changed, source, SHA, ["铁矿石"], VIEW_GUARD_V8, True))

    def test_v6_short_spot_recap_needs_past_section_and_no_author_outlook(self):
        quote = "生猪现货价格震荡下行。"
        review = "（1）本周市场回顾\n本周河南生猪价格8.48元/公斤，较上周9.03元/公斤下降。\n" + quote
        self.assertNotIn("short_spot_price_recap_not_outlook", self.project(
            quote, review, version=VIEW_GUARD_V5, target_product="生猪")["diagnostics"])
        self.assertIn("short_spot_price_recap_not_outlook", self.project(
            quote, review, version=VIEW_GUARD_V6, target_product="生猪")["diagnostics"])
        # Pinned v7 runs inherited the experimental check. Current supply extraction
        # keeps the production v5 spot policy while preserving historical replay.
        self.assertIn("short_spot_price_recap_not_outlook", self.project(
            quote, review, version=VIEW_GUARD_V7, target_product="生猪")["diagnostics"])
        self.assertNotIn("short_spot_price_recap_not_outlook", self.project(
            quote, review, version=VIEW_GUARD_V8, target_product="生猪")["diagnostics"])
        counterexamples = (
            # Source page section from the 2026-11-08 weekly hog report.
            "（1）本周市场回顾\n本周河南生猪价格8.48元/公斤（上周9.03元/公斤）。\n"
            "（2）下周市场展望\n" + quote + "10月中上旬出栏进度偏慢。",
            # The 2026-10-29 polyolefin report mixes observed price and author strategy.
            "评论及策略\n聚烯烃：聚烯烃期货继续收阳。线性LL，中石化部分上调100。"
            "聚烯烃现货价格走强。本周关注国际市场消息预期，建议理性观望。",
            "（1）本周市场回顾\n上周豆粕价格下降。\n" + quote,
            "（1）本周市场回顾\n本周河南生猪价格下降。预计" + quote,
            "（1）本周市场回顾\n本周河南生猪价格下降。" + quote + "如果供应减少，后续或反弹。",
        )
        for source in counterexamples:
            with self.subTest(source=source[:30]):
                q = "聚烯烃现货价格走强。" if "聚烯烃现货价格走强" in source else quote
                target = "聚烯烃" if q.startswith("聚烯烃") else "生猪"
                self.assertNotIn("short_spot_price_recap_not_outlook", self.project(
                    q, source, version=VIEW_GUARD_V6, target_product=target)["diagnostics"])

    def test_source_guard_withdrawal_requires_unique_geometry_product_and_pdf_quote(self):
        quote = "不过部分刚性需求订单仍支撑价格小幅上行，现货价格重心有所抬升。"
        source = f"【碳酸锂】市场整体成交清淡。{quote}供需基本面来看。"
        item = self.project(quote, source, target_product="碳酸锂", price_direction=None)
        self.assertEqual(item["diagnostics"], ["spot_price_recap_not_futures_outlook"])
        old = {**item, "diagnostics": [], "review_status": "code_validated"}
        source_page = page(1, source)
        document = MagicMock()
        document.__enter__.return_value = document
        document.__len__.return_value = 1
        document.__getitem__.return_value.get_text.return_value = source
        with patch("agent.recover_pending_views.pymupdf.open", return_value=document):
            checked = _source_guard_withdrawal(old, source_page, [], "source.pdf")
            self.assertEqual(checked["diagnostics"], ["spot_price_recap_not_futures_outlook"])
            self.assertEqual(checked["evidence"], old["evidence"])
            self.assertEqual(checked["quote"], old["quote"])
            self.assertIsNone(_source_guard_withdrawal({**old, "target_product": "原木"}, source_page, [], "source.pdf"))
            wrong = {**old, "evidence": {**old["evidence"], "block_ids": ["wrong"]}}
            self.assertIsNone(_source_guard_withdrawal(wrong, source_page, [], "source.pdf"))
            document.__getitem__.return_value.get_text.return_value = "不同来源页"
            self.assertIsNone(_source_guard_withdrawal(old, source_page, [], "source.pdf"))

    def test_v5_spot_recap_requires_observed_spot_price_and_no_forward_call(self):
        quote = "产地煤价上涨支撑港口现货报价，叠加终端节前阶段性补库带动市场情绪修复，贸易商挺价惜售。"
        for version, expected in ((VIEW_GUARD_V4, False), (VIEW_GUARD_V5, True)):
            row = self.project(quote, quote, version=version, target_product="动力煤",
                               stance_type="fundamental_driver", price_direction=None)
            self.assertEqual("spot_price_recap_not_futures_outlook" in row["diagnostics"], expected)
        for quote in (
            "产地煤价上涨支撑港口现货报价，预计下周煤价继续上涨。",
            "产地煤价上涨或支撑后续港口现货报价。",
            "产地煤价上涨，料港口现货报价可能继续走强。",
            "商报价有所上涨，给与了现货价格一定的上涨预期",
            "运费刺激进口铝土矿价格上涨，但面临国内港口及工厂高库存压力，现货价格上调幅度非常有限。",
            "在现货报价上涨及完全成本以上销售的强政策预期支持下，现货报价走强",
            "市场进入节前补库窗口，产地刚需维持韧性，贸易商逢低补库带动煤价止跌企稳。",
            "铂钯补涨行情或延续。",
        ):
            with self.subTest(quote=quote):
                row = self.project(quote, quote, version=VIEW_GUARD_V5, target_product="动力煤", price_direction=None)
                self.assertNotIn("spot_price_recap_not_futures_outlook", row["diagnostics"])
        clipped = "产地煤价上涨支撑港口现货报价，贸易商挺价惜售。"
        for source in ("预计节前" + clipped, "如果终端补库加快，" + clipped):
            row = self.project(clipped, source, version=VIEW_GUARD_V5, target_product="动力煤", price_direction=None)
            self.assertNotIn("spot_price_recap_not_futures_outlook", row["diagnostics"])

    def test_v5_named_forecast_stays_with_cited_source(self):
        quote = "基本⾯来看，铂⾦市场仍存在结构性供应紧张，世界铂⾦投资协会预计2026年将出现连续第四年的年度供应缺⼝。"
        statement = "铂金市场结构性供应偏紧，预计2026年连续第四年出现年度供应缺口。"
        for version, attribution, expected in (
            (VIEW_GUARD_V4, "author", False), (VIEW_GUARD_V5, "author", True),
            (VIEW_GUARD_V5, "cited_source", False),
        ):
            row = self.project(quote, quote, version=version, target_product="铂金",
                               statement=statement, stance_type="fundamental_driver", topic_slot="supply",
                               price_direction=None, attribution_kind=attribution)
            self.assertEqual("cited_forecast_misattributed_to_author" in row["diagnostics"], expected)
        author = self.project("中期来看或继续为铂价提供较强支撑。",
                              "中期来看或继续为铂价提供较强支撑。", version=VIEW_GUARD_V5, target_product="铂金")
        self.assertNotIn("cited_forecast_misattributed_to_author", author["diagnostics"])
        mixed = quote + "我们预计2027年铂金需求增长。"
        own = self.project(mixed, mixed, version=VIEW_GUARD_V5, target_product="铂金", statement="我们预计2027年铂金需求增长。",
                           stance_type="fundamental_driver", topic_slot="demand", price_direction=None)
        self.assertNotIn("cited_forecast_misattributed_to_author", own["diagnostics"])
        same_outcome = self.project(quote + "本研究所预计2026年供应缺口扩大。",
                                    quote + "本研究所预计2026年供应缺口扩大。", version=VIEW_GUARD_V5, target_product="铂金",
                                    statement="本研究所预计2026年供应缺口扩大。", stance_type="fundamental_driver",
                                    topic_slot="supply", price_direction=None)
        self.assertNotIn("cited_forecast_misattributed_to_author", same_outcome["diagnostics"])

    def test_conforming_driver_keeps_only_source_supported_price_effect(self):
        from agent.test_historical_view_recovery import ALUMINA, view as metric
        raw = {**view(), **metric(price_direction=None)}
        raw.pop("diagnostics")
        for implication, text in (("unknown", ALUMINA), ("bearish", ALUMINA.rstrip("。") + "，压制氧化铝价格。")):
            row = {**raw, "quote": text, "statement": text}
            result, = project_page_extraction({"views": [row]}, page(1, text), SHA,
                                              view_guard_version=VIEW_GUARD_VERSION)["views"]
            self.assertEqual(result["price_implication"], implication)
            self.assertEqual(result["metric_direction"], "loose_or_build")
            self.assertIsNone(result["price_direction"])

    def test_explicit_disagreement_and_range_are_distinct(self):
        quote = "当前铝市的核心矛盾在于低库存与弱现实的博弈，铝基本面呈现多空交织的格局。"
        for source, expected in ((quote, "two_sided"), (quote.rstrip("。") + "，短期预计区间震荡。", "range"),
                                 ("此前" + quote, "range")):
            row = view(quote=quote, statement="铝基本面多空交织。", target_product="铝",
                       price_direction="range", price_implication="range")
            result, = project_page_extraction({"views": [row]}, page(1, source), SHA,
                                              view_guard_version=VIEW_GUARD_VERSION)["views"]
            self.assertEqual(result["price_implication"], expected)
            if expected == "two_sided":
                self.assertTrue(all(result[key] == "unknown" for key in ("price_direction", "direction", "metric_direction")))

    def test_action_or_sector_label_cannot_supply_contract_price_call(self):
        for quote, target, diagnostic in (
            ("长线价值配置持仓继续持有。", "黄金", "position_advice_without_price_call"),
            ("白银短线离场观望。", "白银", "position_advice_without_price_call"),
            ("日内观点：钢价渐进式下跌。", "热轧卷板", "steel_sector_call_without_contract_product"),
        ):
            self.assertIn(diagnostic, self.project(quote, quote, target_product=target)["diagnostics"])

    def project(self, quote, source, *, version=VIEW_GUARD_VERSION, **overrides):
        statement = overrides.pop("statement", quote)
        return project_page_extraction(
            {"views": [view(quote=quote, statement=statement, **overrides)]}, page(1, source), SHA,
            view_guard_version=version, apply_evidence_repairs=False,
        )["views"][0]

    def test_report_block_caption_precedes_distinct_analyst_section(self):
        old = self.project(PP_VIEW, PP_BLOCK, version=None, target_product="聚丙烯")
        new = self.project(PP_VIEW, PP_BLOCK, target_product="聚丙烯")
        self.assertIn("footnote_not_analyst_view", old["diagnostics"])
        self.assertEqual(new["diagnostics"], [])
        for field in ("item_id", "quote", "statement", "evidence"):
            self.assertEqual(new[field], old[field])

    def test_footnote_context_stays_local_to_quote(self):
        quote = "多数机构近期上调糖市短缺预期，主要因厄尔尼诺风险升温。"
        sources = (
            f"注：{quote}",
            f"【核心观点】预计白糖震荡。\n注：{quote}",
            f"注：{quote}\n【核心观点】预计白糖震荡。",
        )
        for source in sources:
            with self.subTest(source=source):
                result = self.project(quote, source, target_product="白糖")
                self.assertIn("footnote_not_analyst_view", result["diagnostics"])

    def test_explicit_analysis_paragraph_after_source_caption(self):
        quote = "橡胶价格通常在年初到达高点，预料2025年年初出现橡胶价格的高点。"
        paragraph = f"从天气预期来看，历史上厄尔尼诺后有相应规律。\n{quote}"
        source = f"资料来源：WIND、华联期货研究所\n{paragraph}"
        self.assertIn("footnote_not_analyst_view", self.project(quote, source, version=None)["diagnostics"])
        self.assertEqual(self.project(quote, source)["diagnostics"], [])
        self.assertIn("footnote_not_analyst_view", self.project(quote, f"注：统计假设\n{paragraph}")["diagnostics"])
        quote = "下游冶金化工终端需求持续释放，大集团外购价格上涨。"
        source = f"资料来源：钢联，华泰期货研究院\n资料来源：钢联，华泰期货研究院\n\n消费方面：{quote}"
        self.assertEqual(self.project(quote, source)["diagnostics"], [])

    def test_explicit_forecast_survives_and_recap_does_not(self):
        examples = (
            ("日内观点：上涨", "日内观点：上涨    中期观点：强势"),
            ("预估本周PTA 行情下跌。", "PTA 现货仍然充足。预估本周PTA 行情下跌。"),
            ("本周推荐：黄金价格温和上涨", "上周表现：震荡。\n本周推荐：黄金价格温和上涨"),
            ("本周金价将继续维持区间震荡走势。", "本周金价将继续维持区间震荡走势。"),
        )
        for quote, text in examples:
            with self.subTest(quote=quote):
                self.assertIn("historical_price_recap_not_view", self.project(quote, text, version=None)["diagnostics"])
                self.assertEqual(self.project(quote, text)["diagnostics"], [])
        quote = "本周双焦盘面维持弱势震荡走势。"
        self.assertIn("historical_price_recap_not_view", self.project(quote, quote)["diagnostics"])
        self.assertIn("price_label_without_view_context", self.project("上涨", "价格：上涨")["diagnostics"])
        self.assertIn("quote_not_found_on_page", self.project("日内观点：上涨", "行情回顾：期价上涨")["diagnostics"])

    def test_levels_cannot_borrow_unquoted_judgment(self):
        level = "压力关注4360-4380，短线支撑关注4200"
        source = f"2608合约交易季节性消费旺季预期，{level}；2609合约短线压力关注3900-3920。"
        mixed = f"2608合约交易季节性消费旺季预期，{level}；"
        self.assertIn("technical_levels_only_not_view", self.project(mixed, source, version=None)["diagnostics"])
        self.assertEqual(self.project(mixed, source)["diagnostics"], [])
        self.assertIn("technical_levels_only_not_view", self.project(level, source)["diagnostics"])

        for quote, target in (
            ("1）单边：中期仍有压力，上方压力1250-1300，下方支撑1080-1100；", "纯碱"),
            ("IC2504 将下探支撑位5694 和5563 点，阻力位5821 和5890 点", "中证500"),
        ):
            with self.subTest(quote=quote):
                self.assertIn("technical_levels_only_not_view", self.project(
                    quote, quote, version=None, target_product=target,
                )["diagnostics"])
                self.assertEqual(self.project(quote, quote, target_product=target)["diagnostics"], [])

    def test_evidence_repairs_keep_receipt_id_and_document_collision_pending(self):
        full = "螺纹钢预计震荡偏强。"
        partial = "上涨"
        statement = "螺纹钢预计震荡偏强。"
        clean = view(quote=full, statement=statement)
        pending = view(quote=partial, statement=statement)
        source = page(1, f"价格：{partial}\n{full}")
        baseline = project_page_extraction(
            {"views": [pending, clean]}, source, SHA,
            view_guard_version=VIEW_GUARD_VERSION, apply_evidence_repairs=False,
        )
        recovered = {**baseline["views"][1], "code_repairs": [{"field": "quote", "from": partial, "to": full}]}
        with patch("agent.bound_view_recovery.recover_view", return_value=recovered):
            alone = project_page_extraction({"views": [pending]}, source, SHA, view_guard_version=VIEW_GUARD_VERSION)
            together = project_page_extraction(
                {"views": [pending, clean]}, source, SHA, view_guard_version=VIEW_GUARD_VERSION,
            )
        self.assertEqual(alone["views"][0]["item_id"], baseline["views"][0]["item_id"])
        self.assertEqual(alone["views"][0]["quote"], full)
        self.assertEqual(alone["repair_needed"], [])
        self.assertEqual(together, baseline)

    def test_legacy_replay_and_explicit_reprojection(self):
        raw = view(quote=PP_VIEW, statement="成本支撑好转、库存季节性下滑，短期逢低偏多。", target_product="聚丙烯")
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp") as temp:
            directory = Path(temp)
            stage = directory / "stages" / "p1-text"
            stage.mkdir(parents=True)
            write_json(stage / "receipt.json", {"status": "returned", "response": {"views": [raw]}})
            write_json(directory / "route.json", {
                "page_tasks": [{"page_number": 1, "blocks": page(1, PP_BLOCK)["blocks"]}],
            })
            bundle_path = directory / "bundle.json"
            write_json(bundle_path, {
                "version": TEXT_VIEWS_VERSION.partition("+")[0], "pdf_sha256": SHA,
                "admission_mode": "partial_item_level_text_views_only_no_review",
            })
            original_bytes = bundle_path.read_bytes()
            legacy = reproject_bundle_dir(directory)
            current = reproject_bundle_dir(directory, view_guard_version=VIEW_GUARD_VERSION)
            self.assertIn("footnote_not_analyst_view", legacy["views"][0]["diagnostics"])
            self.assertNotIn("view_guard_version", legacy)
            self.assertEqual(current["view_guard_version"], VIEW_GUARD_VERSION)
            self.assertEqual(current["views"][0]["diagnostics"], [])
            self.assertEqual(current["views"][0]["item_id"], legacy["views"][0]["item_id"])
            self.assertEqual(bundle_path.read_bytes(), original_bytes)
