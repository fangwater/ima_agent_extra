import json
import unittest

from agent.shfe_research_history import parse, parse_stock


class ShfeHistoryTests(unittest.TestCase):
    def test_late_published_snapshot_uses_the_exchange_trade_date(self):
        payload = {'o_year': '2024', 'o_month': '09', 'o_day': '06', 'o_code': '0000',
                   'report_date': '20240906', 'update_date': '20240907 08:11:23',
                   'o_curinstrument': [
                       {'PRODUCTID': code + '_f ', 'PRODUCTCLASS': '1', 'PRODUCTNAME': name,
                        'DELIVERYMONTH': '2412', 'SETTLEMENTPRICE': 100, 'OPENPRICE': 99, 'CLOSEPRICE': 101,
                        'OPENINTEREST': 50, 'VOLUME': 50}
                       for code, name in [('cu', '铜'), ('al', '铝'), ('ao', '氧化铝')]
                   ]}
        content = json.dumps(payload).encode()
        rows = parse(content, '2024-09-06', {})
        self.assertEqual({row['trade_date'] for row in rows}, {'2024-09-06'})
        self.assertEqual({row['market_updated_at'] for row in rows}, {'2024-09-07T08:11:23+08:00'})
        with self.assertRaisesRegex(ValueError, 'requested trade date'):
            parse(content, '2024-09-07', {})

    def test_warehouse_html_validates_details_and_requires_both_alumina_sections(self):
        html = '<table><tr><td>2026-11-18 2026年第211期</td></tr></table>'

        def table(name, total, detail):
            return f'''<table><tr class="special_row_type"><td>{name}</td><td>单位：吨</td></tr>
                <tr class="tdBorder"><td>仓库</td><td>{detail}</td><td>0</td></tr>
                <tr class="isTotal tdBorder"><td>总计</td><td>{total}</td><td>0</td></tr></table>'''

        warehouse = html + table('铜', 7406, 7406) + table('铝', 42825, 42825)
        warehouse += table('氧化铝(仓库)', 226210, 226210)
        source = {'source_sha256': 'hash'}
        rows = parse_stock(warehouse.encode(), '2026-11-18', source)
        self.assertEqual({row['commodity'] for row in rows}, {'al', 'cu'})
        both = warehouse + table('氧化铝(厂库)', 9900, 9900)
        rows = parse_stock(both.encode(), '2026-11-18', source)
        alumina = next(row for row in rows if row['commodity'] == 'ao')
        self.assertEqual(alumina['tonnes'], '236110')
        self.assertEqual(len(alumina['sources'][0]['components']), 2)
        with self.assertRaisesRegex(ValueError, 'detailed rows'):
            parse_stock((warehouse + table('氧化铝(厂库)', 9900, 9800)).encode(), '2026-11-18', source)
