import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import resume_hibor_agy_if_quota as mod


SAMPLE_USAGE = (
    '\r⠋ Fetching usage...\r⠙ Fetching usage...\rQuota:\n'
    'Gemini Models          Weekly Limit Remaining     76%   2026-12-21 05:50 UTC\n'
    'Gemini Models          Five Hour Limit Remaining  89%   2026-12-18 12:06 UTC\n'
    'Claude and GPT models  Weekly Limit Remaining     100%  \n'
    'Claude and GPT models  Five Hour Limit Remaining  100%  \n'
)


class ResumeHiborAgyTests(unittest.TestCase):
    def test_parse_gemini_quota(self):
        parsed = mod.parse_gemini_quota(SAMPLE_USAGE)
        self.assertEqual(parsed, {
            'weekly_pct': 76,
            'weekly_reset': '2026-12-21 05:50 UTC',
            'five_hour_pct': 89,
            'five_hour_reset': '2026-12-18 12:06 UTC',
        })
        self.assertIsNone(mod.parse_gemini_quota('Error: network failed'))

    def test_decide_resume_matrix(self):
        q_ok = {'weekly_pct': 70, 'five_hour_pct': 100}
        q_5h_zero = {'weekly_pct': 70, 'five_hour_pct': 0}
        q_week_zero = {'weekly_pct': 0, 'five_hour_pct': 100}

        # Already active -> noop
        self.assertEqual(mod.decide_resume(service_state='active', status_doc={'state': 'running'}, quota=q_ok), (False, 'already_active'))
        # Queue completely finished -> noop
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'finished', 'remaining': 0}, quota=q_ok), (False, 'queue_finished'))
        # Clean manual stop -> noop unless forced
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'stopped', 'remaining': 100}, quota=q_ok), (False, 'manually_stopped'))
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'stopped', 'remaining': 100}, quota=q_ok, force=True), (True, 'quota_recovered'))
        # Quota exhausted -> wait while either limit < 5%, start when both >= 5%
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'stopped_quota_exhausted', 'remaining': 100}, quota=q_5h_zero), (False, 'waiting_for_quota'))
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'stopped_quota_exhausted', 'remaining': 100}, quota=q_week_zero), (False, 'waiting_for_quota'))
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'stopped_quota_exhausted', 'remaining': 100}, quota=q_ok), (True, 'quota_recovered'))
        # Unexpected shutdown / reboot -> resume when quota is available
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'running', 'remaining': 100}, quota=q_ok), (True, 'quota_recovered'))
        self.assertEqual(mod.decide_resume(service_state='failed', status_doc={'state': 'stopped', 'remaining': 100}, quota=q_ok), (True, 'quota_recovered'))
        # Unreachable usage check -> fail safe noop
        self.assertEqual(mod.decide_resume(service_state='inactive', status_doc={'state': 'stopped_quota_exhausted', 'remaining': 100}, quota=None), (False, 'quota_unavailable'))


if __name__ == '__main__':
    unittest.main()
