import unittest
from unittest.mock import patch

from agent import agy_quota as q

USED_UP = ("Gemini Models\tWeekly Limit Remaining\t0%\t2026-12-28T05:50:29Z\nGemini Models\tFive Hour Limit Remaining\tdisabled\t\n"
           "Claude and GPT models\tWeekly Limit Remaining\t100%\t\nClaude and GPT models\tFive Hour Limit Remaining\t97%\t2026-12-24T09:00:00Z\n")


class AgyQuotaTest(unittest.TestCase):
    def test_allowances_are_read_per_model_group(self):
        self.assertEqual(q.parse_quota(USED_UP, q.GEMINI), {
            'weekly_pct': 0, 'weekly_reset': '2026-12-28T05:50:29Z', 'five_hour_pct': 0, 'five_hour_reset': None})
        self.assertEqual(q.parse_quota(USED_UP, q.CLAUDE_GPT), {
            'weekly_pct': 100, 'weekly_reset': None, 'five_hour_pct': 97, 'five_hour_reset': '2026-12-24T09:00:00Z'})
        self.assertIsNone(q.parse_quota('no table', q.GEMINI))

    def test_empty_gemini_allowance_does_not_stop_a_claude_model(self):
        with patch.object(q, 'query_agy_usage', side_effect=lambda group: q.parse_quota(USED_UP, group)), \
                patch.dict(q._LAST_CHECK, clear=True):
            self.assertTrue(q.quota_is_exhausted(group=q.quota_group('gemini-helium-high')))
            self.assertFalse(q.quota_is_exhausted(group=q.quota_group('claude-sonnet-5-5-medium')))


if __name__ == '__main__':
    unittest.main()
