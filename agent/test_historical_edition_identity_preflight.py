import unittest

from .historical_edition_identity_preflight import (
    dates_from_header, pagination_proof, title_strings,
)


def _line(text, y):
    return {"text": text, "box": [0.10, y, 0.80, y + 0.008]}


class HistoricalEditionIdentityPreflightTests(unittest.TestCase):
    def test_actual_title_and_issue_share_a_native_header_line(self):
        lines = [_line("集装箱航运日报 2026 年 11 月 12 日", 0.065)]
        titles = title_strings(lines, 0.115)
        self.assertEqual(set(titles), {"集装箱航运日报"})
        self.assertEqual(set(dates_from_header(lines, 0.115, titles)), {"2026-11-12"})

    def test_body_or_unrelated_date_is_not_an_issue(self):
        lines = [
            _line("集装箱航运日报", 0.050),
            _line("2026年11月12日", 0.109),
            _line("截至2026年11月11日，航运指数下跌", 0.062),
            _line("2026年11月10日", 0.180),
        ]
        self.assertEqual(dates_from_header(lines, 0.115, title_strings(lines, 0.115)), {})

    def test_continuity_rejects_restart_conflicting_issue_and_wrong_length(self):
        parts = [[_line("1 / 3", .96)], [_line("2 / 3", .96)], [_line("3 / 3", .96)]]
        issue = "2026-11-12"
        title = {"集装箱航运日报": _line("集装箱航运日报", .03)}
        titles = [title, title, title]
        self.assertIsNotNone(pagination_proof(parts, [{issue: []}, {}, {}], issue, 2, titles))
        self.assertIsNone(pagination_proof(parts, [{issue: []}, {"2026-11-11": []}, {}], issue, 2, titles))
        for replacement in ("1 / 3", "2 / 4"):
            with self.subTest(replacement=replacement):
                invalid = [parts[0], [_line(replacement, .96)], parts[2]]
                self.assertIsNone(pagination_proof(invalid, [{issue: []}, {}, {}], issue, 2, titles))
