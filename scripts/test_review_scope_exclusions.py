"""Exercise scoped download removals without changing the frozen event schema."""

import csv
import gzip
import json
import tempfile
import unittest
from pathlib import Path

from agent.luna_digest_v2_labels import views_to_event_csv
from agent.paths import ROOT, read_json, sha256, write_json
from scripts.verify_review_scope_downloads import (OPTION_FUTURES_EXCLUSION, PRODUCT_COLUMNS, SOURCE_LABEL_COLUMNS,
                                                   compare_events, compare_factors, ingestion_cutoff_matches,
                                                   ordered_release_entries)
from scripts.verify_view_hold_downloads import compare_buckets


class ScopedExclusionTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(dir=ROOT / "tmp")
        self.addCleanup(temporary.cleanup)
        self.release = Path(temporary.name) / "release"
        self.before = Path(temporary.name) / "prior"
        self.after = self.release / "downloads/exports_monthly"
        self.before.mkdir()
        self.after.mkdir(parents=True)
        self.pdf = "picked-report"
        self.other = "other-report"
        self.day = "2025-02-03"
        self.product = "白糖"
        self.item = "archived-risk"
        self.key = self.pdf, self.item, self.product, self.day
        self.report_scope = {self.pdf: "volatility_risk"}
        self.daily_scope = {(self.product, self.day): {self.pdf}}

    def describe(self, path, rows):
        return {"file": path.name, "month": self.day[:7], "rows": len(rows), "sha256": sha256(path)}

    def write_events(self, folder, rows):
        path = folder / "events.csv.gz"
        with gzip.open(path, "wt", encoding="utf-8-sig", newline="") as stream:
            header = next(csv.reader(views_to_event_csv([]).splitlines()))
            writer = csv.DictWriter(stream, header)
            writer.writeheader()
            writer.writerows(rows)
        return self.describe(path, rows)

    def test_event_deletion_matches_report_and_item(self):
        picked = dict(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        picked["view_score"] = "1.0"
        unrelated = {**picked, "pdf_sha256": self.other}
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [unrelated, picked])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        proof = {(self.pdf, self.item): "risk_quote_source_text_hidden_by_chapter_divider"}
        for retained, allowed, succeeds in (([unrelated], proof, True), ([picked], proof, False), ([unrelated], {}, False)):
            with self.subTest(retained=retained, exclusions=allowed):
                second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, retained)]}
                args = (self.release, self.before, (first, second), {}, self.report_scope, allowed)
                if succeeds:
                    _, direct, removed, added = compare_events(*args)
                    self.assertEqual(direct, self.daily_scope)
                    self.assertEqual(removed, self.daily_scope)
                    self.assertEqual(added, {})
                    result = read_json(self.release / "prior-current-event-diff.json")
                    self.assertEqual(result["groups"]["volatility_risk"]["excluded_numeric_scores"], 1)
                else:
                    with self.assertRaises(ValueError):
                        compare_events(*args)

        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [unrelated])]}
        group = {self.pdf: "printed_single_option_contract"}
        ref = {(self.pdf, self.item): OPTION_FUTURES_EXCLUSION}
        selected = {(self.pdf, self.item): ("printed_single_option_contract", "review_required", "single_option_order")}
        compare_events(self.release, self.before, (first, second), selected, group, ref)
        result = read_json(self.release / "prior-current-event-diff.json")
        self.assertEqual((result["selection_count"], result["futures_route_excluded_event_rows"],
                          result["excluded_items"], result["excluded_event_rows"]), (1, 1, 0, 0))

    def test_provenance_reopening_keeps_source_score_and_disables_action(self):
        columns = next(csv.reader(views_to_event_csv([]).splitlines()))
        picked = dict.fromkeys(columns, "")
        picked.update(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        picked.update({"review_status": "verified", "view_score": "1.0", "price_implication": "bullish",
                       "price_evidence_status": "usable", "is_actionable_signal": "True"})
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [picked])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        selected = {(self.pdf, self.item): ("invalid_ordinary_review", "review_required", None)}
        group = {self.pdf: "invalid_ordinary_review"}
        pending = {**picked, "review_status": "review_required", "is_actionable_signal": "False"}
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [pending])]}
        compare_events(self.release, self.before, (first, second), selected, group, {})
        for wrong in ({**pending, "view_score": ""}, {**pending, "is_actionable_signal": "True"}):
            with self.subTest(wrong=wrong):
                second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [wrong])]}
                with self.assertRaises(ValueError):
                    compare_events(self.release, self.before, (first, second), selected, group, {})

        old_usage = ("hedged", "0.5", "bullish_hedged")
        new_usage = ("moderate", "1.0", "bullish_moderate")
        picked.update(zip(("conviction", "view_score", "score_basis"), old_usage))
        pending.update(zip(("conviction", "view_score", "score_basis"), new_usage))
        first["event_partitions"] = [self.write_events(self.before, [picked])]
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        group = {self.pdf: "scoped_patch_review"}
        selected = {(self.pdf, self.item): ("scoped_patch_review", "review_required", None, old_usage, new_usage)}
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [pending])]}
        compare_events(self.release, self.before, (first, second), selected, group, {})
        for wrong in ({**pending, "view_score": "2.0"}, {**pending, "price_implication": "bearish"}):
            second["event_partitions"] = [self.write_events(self.after, [wrong])]
            with self.assertRaises(ValueError):
                compare_events(self.release, self.before, (first, second), selected, group, {})

    def test_visible_risk_can_clear_inferred_direction_while_preserving_its_quote(self):
        columns = next(csv.reader(views_to_event_csv([]).splitlines()))
        picked = dict.fromkeys(columns, "")
        picked.update(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        picked.update({"review_status": "needs_code_repair", "price_implication": "unknown",
                       "price_evidence_status": "unproven", "quote": "短期价格双向波动风险较大。",
                       "extracted_price_direction": "range", "extracted_price_implication": "two_sided",
                       "metric_direction": "range", "template_statement": "多空交织"})
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [picked])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        selected = {(self.pdf, self.item): ("volatility_risk", "review_required", "product_sentiment_review_pending")}
        pending = {**picked, "review_status": "review_required", "price_evidence_status": "product_sentiment_review_pending",
                   "extracted_price_direction": "unknown", "extracted_price_implication": "unknown",
                   "metric_direction": "unknown", "template_statement": "待定"}
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [pending])]}
        compare_events(self.release, self.before, (first, second), selected, self.report_scope, {})
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [{**pending, "quote": "另一条引文"}])]}
        with self.assertRaises(ValueError):
            compare_events(self.release, self.before, (first, second), selected, self.report_scope, {})

    def test_same_report_edges_are_ordered_without_accepting_forks(self):
        first = {"pdf_sha256": self.pdf, "parent_run": "root", "child_run": "middle"}
        last = {"pdf_sha256": self.pdf, "parent_run": "middle", "child_run": "terminal"}
        self.assertEqual(list(ordered_release_entries([last, first])), [first, last])
        with self.assertRaises(ValueError):
            list(ordered_release_entries([first, {**last, "parent_run": "root"}]))

    def test_cutoff_change_requires_the_ingestion_fallback(self):
        row = {"source_available_at": "", "time_precision": "minute_utc8",
               "publish_time_est": "2026-11-10T22:00:32+08:00", "ingest_time": "2026-11-25T09:40:57+08:00",
               "available_at": "2026-11-25T09:40:57+08:00", "after_0900_cutoff": "True"}
        self.assertTrue(ingestion_cutoff_matches(row))
        self.assertFalse(ingestion_cutoff_matches({**row, "source_available_at": row["publish_time_est"]}))
        self.assertFalse(ingestion_cutoff_matches({**row, "after_0900_cutoff": "False"}))
        self.assertFalse(ingestion_cutoff_matches({**row, "available_at": row["publish_time_est"]}))

    def test_display_only_report_checks_exact_approved_author_fields(self):
        columns = next(csv.reader(views_to_event_csv([]).splitlines()))
        picked = dict.fromkeys(columns, "")
        picked.update(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [picked])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        group = {self.pdf: "report_author_display"}
        approved = [{"key": self.key, "fields": {"analyst_name": ["", "张某"], "analyst_cert": ["", "Z100"]}}]
        current = {**picked, "analyst_name": "张某", "analyst_cert": "Z100"}
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [current])]}
        _, direct, _, _ = compare_events(self.release, self.before, (first, second), {}, group, {},
                                         display_changes=approved)
        self.assertEqual(direct, self.daily_scope)
        for wrong in (picked, {**current, "analyst_cert": "Z200"}, {**current, "view_score": "1"}):
            second["event_partitions"] = [self.write_events(self.after, [wrong])]
            with self.assertRaises(ValueError):
                compare_events(self.release, self.before, (first, second), {}, group, {}, display_changes=approved)

    def test_signed_period_rating_requires_frozen_contract_and_author(self):
        columns = next(csv.reader(views_to_event_csv([]).splitlines()))
        picked = dict.fromkeys(columns, "")
        picked.update(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        picked.update(review_status="needs_code_repair", price_implication="unknown",
                      price_evidence_status="unproven", quote="震荡偏强")
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [picked])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        group = {self.pdf: "signed_period_rating"}
        hold = "outlook_rating_row_review_pending"
        selected = {(self.pdf, self.item): ("signed_period_rating", "review_required", hold, "张某", "P2505")}
        pending = {**picked, "review_status": "review_required", "price_evidence_status": hold,
                   "contract": "P2505", "attribution_name": "张某"}
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [pending])]}
        compare_events(self.release, self.before, (first, second), selected, group, {})
        for wrong in ({**pending, "contract": "P2509"}, {**pending, "attribution_name": "李某"}):
            with self.subTest(wrong=wrong):
                second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [wrong])]}
                with self.assertRaisesRegex(ValueError, "signed_period_rating labels differ"):
                    compare_events(self.release, self.before, (first, second), selected, group, {})

    def test_printed_inventory_verdict_requires_frozen_labels(self):
        columns = next(csv.reader(views_to_event_csv([]).splitlines()))
        picked = dict.fromkeys(columns, "")
        picked.update(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        picked.update(review_status="needs_code_repair", price_implication="unknown",
                      price_evidence_status="unproven", quote="库存下降，评级偏强")
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [picked])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        group = {self.pdf: "printed_inventory_verdict"}
        hold = "product_sentiment_review_pending"
        labels = ("某机构", "inventory", "down", "库存下降，评级偏强")
        selected = {(self.pdf, self.item): ("printed_inventory_verdict", "review_required", hold, *labels)}
        pending = {**picked, "review_status": "review_required", "price_evidence_status": hold,
                   **dict(zip(SOURCE_LABEL_COLUMNS["printed_inventory_verdict"], labels))}
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [pending])]}
        compare_events(self.release, self.before, (first, second), selected, group, {})
        second = {"generated_at": "after", "event_partitions": [
            self.write_events(self.after, [{**pending, "metric_direction": "up"}])]}
        with self.assertRaisesRegex(ValueError, "printed_inventory_verdict labels differ"):
            compare_events(self.release, self.before, (first, second), selected, group, {})

    def test_native_relation_export_requires_its_own_source_fields(self):
        columns = next(csv.reader(views_to_event_csv([]).splitlines()))
        old = dict.fromkeys(columns, "")
        old.update(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        old.update(review_status="needs_code_repair", price_implication="unknown",
                   price_evidence_status="unproven", is_actionable_signal="False",
                   metric_direction="up", quote="若需求回落，库存仍将累积。")
        new = {**old, "review_status": "review_required", "price_evidence_status": "no_price_evidence",
               "condition_text": "若需求回落", "horizon_bucket": "short_term"}
        allowed = {key: [old[key], new[key]] for key in old if old[key] != new[key]}
        rule = "native_driver_relations"
        labels = tuple(new[key] for key in SOURCE_LABEL_COLUMNS[rule])
        selected = {(self.pdf, self.item): (rule, "review_required", "no_price_evidence", *labels, allowed)}
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [old])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [old]}],
        })
        def compare(candidate):
            second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [candidate])]}
            return compare_events(self.release, self.before, (first, second), selected, {self.pdf: rule}, {})

        _, direct, _, _ = compare(new)
        self.assertEqual(direct, self.daily_scope)
        with self.assertRaisesRegex(ValueError, "Unscoped changed fields"):
            compare({**new, "metric_direction": "down"})
        with self.assertRaisesRegex(ValueError, "event fields differ from the selected source"):
            compare({**new, "condition_text": "若需求回升"})

    def write_buckets(self, folder, rows):
        path = folder / "buckets.jsonl.gz"
        with gzip.open(path, "wt", encoding="utf-8-sig") as stream:
            for row in rows:
                stream.write(json.dumps(row) + "\n")
        return {"bucket_partitions": [self.describe(path, rows)]}

    def test_whole_bucket_requires_all_members_to_be_in_removal_scope(self):
        def bucket(pdfs):
            reports = [{"pdf_sha256": pdf} for pdf in pdfs]
            return {"product": self.product, "report_date": self.day, "reports": reports,
                    "quant": {"report_events": reports}}

        second = self.write_buckets(self.after, [])
        first = self.write_buckets(self.before, [bucket([self.pdf])])
        _, changes, days, _ = compare_buckets(self.release, self.before, (first, second), self.report_scope,
                                              self.daily_scope, removed=self.daily_scope)
        self.assertEqual(days, {self.day})
        self.assertTrue(changes[self.day[:7]]["changed_buckets"][0]["bucket_removed"])

        first = self.write_buckets(self.before, [bucket([self.pdf, self.other])])
        with self.assertRaises(ValueError):
            compare_buckets(self.release, self.before, (first, second), self.report_scope,
                            self.daily_scope, removed=self.daily_scope)

    def test_price_policy_marker_requires_rebuilt_date_and_current_version(self):
        from agent.price_read_protection import VERSION

        report = {"pdf_sha256": self.other}
        before = {"product": "碳酸锂", "report_date": self.day, "reports": [report],
                  "quant": {"report_events": [report]}}
        first = self.write_buckets(self.before, [before])
        for version, dates, extra in ((VERSION, {self.day}, {}),
                                      (VERSION, set(), {}),
                                      ("unknown-version", {self.day}, {}),
                                      (VERSION, {self.day}, {"conclusion_score": 1})):
            with self.subTest(version=version, dates=dates, extra=extra):
                after = {**before, "quant": {**before["quant"], "price_read_policy_version": version, **extra}}
                second = self.write_buckets(self.after, [after])
                args = self.release, self.before, (first, second), self.report_scope, {}
                if version == VERSION and dates and not extra:
                    _, months, _, _ = compare_buckets(*args, rebuilt_dates=dates)
                    change = months[self.day[:7]]["changed_buckets"][0]
                    self.assertEqual(change["quant_changes"], {"price_read_policy_version": [None, VERSION]})
                    self.assertFalse(change["direct"])
                else:
                    with self.assertRaises(ValueError):
                        compare_buckets(*args, rebuilt_dates=dates)

    def test_product_move_requires_matching_pair_and_scopes_both_buckets(self):
        columns = next(csv.reader(views_to_event_csv([]).splitlines()))
        picked = dict.fromkeys(columns, "")
        picked.update(zip(("pdf_sha256", "event_id", "product", "report_date"), self.key))
        old = (self.product, "化工", "SR")
        new = ("聚乙烯", "化工", "L")
        picked.update(zip(PRODUCT_COLUMNS, old))
        picked.update(review_status="needs_code_repair", price_implication="unknown", price_evidence_status="unproven")
        first = {"generated_at": "before", "event_partitions": [self.write_events(self.before, [picked])]}
        write_json(self.release / "prior-affected-events.json", {
            "generated_at": "before", "selected_pdf_sha256": [self.pdf],
            "rows_by_key": [{"key": self.key, "events": [picked]}],
        })
        group = {self.pdf: "printed_energy_detail"}
        hold = "product_sentiment_review_pending"
        selected = {(self.pdf, self.item): ("printed_energy_detail", "review_required", hold, "来源原文")}
        moves = {(self.pdf, self.item): (old, new)}
        after = {**picked, **dict(zip(PRODUCT_COLUMNS, new)), "review_status": "review_required",
                 "price_evidence_status": hold, "template_statement": "来源原文"}
        second = {"generated_at": "after", "event_partitions": [self.write_events(self.after, [after])]}
        _, direct, removed, added = compare_events(self.release, self.before, (first, second), selected, group, {}, moves)
        new_day = (new[0], self.day)
        self.assertEqual(direct, {**self.daily_scope, new_day: {self.pdf}})
        self.assertEqual(removed, self.daily_scope)
        self.assertEqual(added, {new_day: {self.pdf}})
        for wrong in ({**after, "product": "玻璃"}, {**after, "product_symbol": "BU"}, {**after, "event_id": "different"}):
            second["event_partitions"] = [self.write_events(self.after, [wrong])]
            with self.assertRaises(ValueError):
                compare_events(self.release, self.before, (first, second), selected, group, {}, moves)

        def bucket(product, pdf):
            event = {"pdf_sha256": pdf}
            return {"product": product, "report_date": self.day, "reports": [event],
                    "quant": {"report_events": [event]}}

        first_bucket = self.write_buckets(self.before, [bucket(self.product, self.pdf)])
        second_bucket = self.write_buckets(self.after, [bucket(new[0], self.pdf)])
        _, diff, days, _ = compare_buckets(self.release, self.before, (first_bucket, second_bucket), group,
                                           direct, removed=removed, added=added)
        self.assertEqual(days, {self.day})
        rows = diff[self.day[:7]]["changed_buckets"]
        self.assertTrue(rows[0]["bucket_removed"])
        self.assertTrue(rows[1]["bucket_added"])
        for output, product in ((self.before / "downloads", self.product), (self.release / "downloads", new[0])):
            output.mkdir(exist_ok=True)
            (output / "subjective_product_date_factors.csv").write_text(
                f"product,trade_date,n_events\n{product},{self.day},1\n", encoding="utf-8-sig")
        compare_factors(self.release, self.before, diff)
        factors = read_json(self.release / "prior-current-factor-csv-diff.json")
        self.assertEqual(factors["added_rows"], [{"product": new[0], "date": self.day}])
        self.assertEqual(factors["removed_rows"], [{"product": self.product, "date": self.day}])
        foreign = self.write_buckets(self.after, [bucket(new[0], self.other)])
        with self.assertRaises(ValueError):
            compare_buckets(self.release, self.before, (first_bucket, foreign), group,
                            direct, removed=removed, added=added)


if __name__ == "__main__":
    unittest.main()
