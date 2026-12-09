"""Read-only PostgreSQL VALUES regression for version-pinned snapshot predicates."""
import unittest

from agent.luna_digest_v2_contract import VIEW_GUARD_V5, VIEW_GUARD_V6
from agent.luna_digest_v2_store import DigestV2Store
from agent.recover_pending_views import SOURCE_CANDIDATE_PREDICATES


class SourceGuardSnapshotScopePGTests(unittest.TestCase):
    def test_v5_compound_and_normalized_supply_citation_vs_v6_short_spot(self):
        rows = [
            ('compound_spot', '产地煤价上涨支撑港口现货报价，贸易商挺价惜售。', 'price', 'fundamental_driver', 'author', 'forecast_or_view'),
            ('supply_citation', '世界铂⾦投资协会预计2026年将出现年度供应缺⼝。', 'supply', 'fundamental_driver', 'author', 'forecast_or_view'),
            ('spaced_citation_other_role', '世界铂 ⾦投资协会 预计2026年将出现年度供应缺⼝。', 'supply', 'fundamental_driver', 'author', 'monitoring'),
            ('short_spot', '生猪现货价格震荡下行。', 'price', 'price_outlook', 'author', 'forecast_or_view'),
            ('spot_other_role', '产地煤价上涨支撑港口现货报价。', 'price', 'fundamental_driver', 'author', 'monitoring'),
            ('correct_citation', '世界铂⾦投资协会预计2026年将出现年度供应缺⼝。', 'supply', 'fundamental_driver', 'cited_source', 'forecast_or_view'),
        ]
        values = ','.join(['(%s,%s,%s,%s,%s,%s)'] * len(rows))
        params = [value for row in rows for value in row]
        actual = {}
        with DigestV2Store().session() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            for guard in (VIEW_GUARD_V5, VIEW_GUARD_V6):
                query = f'''WITH v(name,quote,topic_slot,stance_type,attribution_kind,assertion_role) AS
                            (VALUES {values})
                            SELECT name FROM v WHERE attribution_kind='author'
                              AND {SOURCE_CANDIDATE_PREDICATES[guard]}
                            ORDER BY name'''
                actual[guard] = {row['name'] for row in conn.execute(query, params).fetchall()}
        self.assertEqual(actual[VIEW_GUARD_V5], {'compound_spot', 'supply_citation', 'spaced_citation_other_role'})
        self.assertEqual(actual[VIEW_GUARD_V6], {'short_spot'})
