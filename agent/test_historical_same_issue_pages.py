from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf

from .historical_same_issue_pages import restore_same_issue_pages
from .paths import sha256


class HistoricalSameIssuePagesTests(unittest.TestCase):
    def check(self, pages, *, other_skips=(), original_without_task=(), report_date="2026-11-12"):
        with TemporaryDirectory() as directory:
            pdf = Path(directory) / "dated.pdf"
            with pymupdf.open() as document:
                for lines in pages:
                    page = document.new_page(width=600, height=800)
                    for line in lines:
                        text, y, *x = line
                        page.insert_text((x[0] if x else 40, y), text, fontname="china-s", fontsize=11)
                document.save(pdf)
            identity = {"pdf_sha256": sha256(pdf), "page_count": len(pages)}
            unproved = [{"page_number": n, "reason": "historical_edition_unproved"}
                        for n in range(2, len(pages) + 1)]
            route = {**identity, "page_tasks": [
                {"page_number": n, "raw": f"p{n}"}
                for n in range(1, len(pages) + 1) if n not in original_without_task
            ], "table_tasks": [{"page_number": 2, "raw": "table"}] if 2 not in original_without_task else [],
                "skipped_pages": list(other_skips)}
            effective = {
                **route, "page_tasks": route["page_tasks"][:1], "table_tasks": [],
                "skipped_pages": [*other_skips, *unproved],
            }
            edition = {"active_pages": [1], "blocked_pages": [
                [item["page_number"], item["reason"]] for item in unproved
            ]}
            result, audit = restore_same_issue_pages(
                route, effective, edition, pdf, {**identity, "report_date": report_date},
            )
            self.assertEqual(edition["active_pages"], [1])
            self.assertEqual(len(effective["page_tasks"]), 1)
            return result, audit

    def test_exact_printed_header_restores_only_original_tasks(self):
        title = "集装箱航运日报 2026年11月12日"
        restored, audit = self.check([[(title, 50)], [(title, 50)], [(title, 50)]],
                                     original_without_task=(3,))
        self.assertEqual(audit["active_pages"], [1, 2])
        self.assertEqual(restored["page_tasks"][1], {"page_number": 2, "raw": "p2"})
        self.assertEqual(restored["table_tasks"], [{"page_number": 2, "raw": "table"}])
        self.assertEqual(audit["blocked_pages"], [[3, "historical_edition_unproved"]])
        proof, = audit["same_issue_restoration"]["pages"]
        self.assertEqual(proof["title"], "集装箱航运日报")
        self.assertEqual(proof["issue"], "2026-11-12")
        self.assertTrue(proof["cover"]["title"]["box"])
        self.assertTrue(proof["target"]["date"]["box"])
        self.assertNotEqual(audit["effective_route_sha256"], audit["same_issue_restoration"]["previous_effective_route_sha256"])

    def test_repeated_left_title_and_right_issue_share_the_masthead_row(self):
        cover = [("集装箱航运日报", 70, 60), ("2026年11月12日", 70, 460)]
        _, audit = self.check([cover, cover])
        proof, = audit["same_issue_restoration"]["pages"]
        self.assertEqual(proof["target"]["binding"], "repeated_masthead_row")
        for target in (
            [("集装箱航运日报", 70, 60), ("2026年11月12日", 84, 460)],
            [*cover, ("干散货航运日报", 70, 180)],
            [*cover, ("干散货航运日报 2026年11月12日", 70, 180)],
            [("集装箱航运日报", 70, 60), ("干散货航运日报 2026年11月12日", 70, 340)],
        ):
            with self.subTest(target=target):
                _, audit = self.check([cover, target])
                self.assertEqual(audit["active_pages"], [1])

    def test_other_title_body_date_and_independent_date_do_not_lend_issue(self):
        cover = [("集装箱航运日报 2026年11月12日", 50)]
        target_cases = [
            [("集装箱航运日报", 50), ("2026年11月12日", 65)],
            [("集装箱航运日报", 50), ("干散货航运日报 2026年11月12日", 65)],
            [("集装箱航运日报 2026年11月12日", 230)],
            [("集装箱航运日报 2026年11月12日", 50), ("干散货航运日报 2026年11月11日", 65)],
        ]
        for target in target_cases:
            with self.subTest(target=target):
                _, audit = self.check([cover, target])
                self.assertEqual(audit["active_pages"], [1])

    def test_cover_wrong_catalog_and_nonedition_skips_are_preserved(self):
        title = "集装箱航运日报 2026年11月12日"
        _, audit = self.check([[("集装箱航运日报", 50), ("干散货航运日报 2026年11月12日", 65)],
                               [(title, 50)]])
        self.assertEqual(audit["active_pages"], [1])
        _, audit = self.check([[(title, 50)], [(title, 50)]], report_date="2026-11-11")
        self.assertEqual(audit["active_pages"], [1])
        for reason in ("boilerplate", "historical_daily_compilation_tail"):
            with self.subTest(reason=reason):
                restored, audit = self.check([[(title, 50)], [(title, 50)]],
                                             other_skips=({"page_number": 2, "reason": reason},))
                self.assertIn({"page_number": 2, "reason": reason}, restored["skipped_pages"])
                self.assertEqual(audit["active_pages"], [1])
