import tempfile
import unittest
from pathlib import Path
import pymupdf
from agent.report_digest_native_mentions import verify_mention_literal

ROOT = Path(__file__).resolve().parents[1]

class NativeMentionTests(unittest.TestCase):
    def make_pdf(self, pages):
        temp = tempfile.NamedTemporaryFile(suffix='.pdf', dir=ROOT / 'tmp', delete=False)
        temp.close(); self.addCleanup(Path(temp.name).unlink, missing_ok=True)
        doc = pymupdf.open()
        for entries in pages:
            page = doc.new_page(width=600, height=800)
            for x, y, text in entries:
                page.insert_text((x, y), text, fontsize=10)
        doc.save(temp.name); doc.close()
        return temp.name

    def evidence(self, path):
        with pymupdf.open(path) as doc:
            return [{'id': f'e{i}', 'page_number': i, 'quote': page.get_text('text', sort=True)} for i, page in enumerate(doc, 1)]

    def test_real_aluminum_and_lithium(self):
        import json
        specs = [('aluminum','商品期货研报/01_上期所/20261105_华宝期货_铝锭低库存支撑与淡季预期博弈铝价承压运行.pdf','m20'),('lithium','商品期货研报/05_广期所/20261105_华宝期货_碳酸锂供需博弈震荡走弱.pdf','m24')]
        for name, pdf, mid in specs:
            path = next((ROOT/'data/report_digest/automation-pilot'/f'{name}-atomic-v4/stages/repair-1').glob('*/candidate.raw-repair.json'))
            data=json.loads(path.read_text())['candidate']; m=next(m for m in data['mentions'] if m['id']==mid); e={e['id']:e for e in data['evidence']}
            proof=verify_mention_literal(ROOT/pdf,m['literal'],[e[x] for x in m['evidence_ids']])
            self.assertEqual(proof['kind'],'adjacent_line_suffix_prefix');self.assertTrue(proof['unique']);self.assertEqual(len(proof['fragments']),2)

    def test_single_line_normalized_whitespace(self):
        p=self.make_pdf([[(100,100,'alpha  beta')]])
        self.assertEqual(verify_mention_literal(p,'alpha beta',self.evidence(p))['kind'],'same_line')

    def test_reject_intervening_line(self):
        p=self.make_pdf([[(100,100,'alpha'),(100,112,'unrelated'),(100,124,'beta')]])
        with self.assertRaises(ValueError):verify_mention_literal(p,'alphabeta',self.evidence(p))

    def test_reject_nonadjacent(self):
        p=self.make_pdf([[(100,100,'alpha'),(100,180,'beta')]])
        with self.assertRaises(ValueError):verify_mention_literal(p,'alphabeta',self.evidence(p))

    def test_reject_cross_column(self):
        p=self.make_pdf([[(20,100,'alpha'),(300,112,'beta')]])
        with self.assertRaises(ValueError):verify_mention_literal(p,'alphabeta',self.evidence(p))

    def test_reject_cross_page(self):
        p=self.make_pdf([[(100,100,'alpha')],[(100,100,'beta')]])
        with self.assertRaises(ValueError):verify_mention_literal(p,'alphabeta',self.evidence(p))

    def test_reject_ambiguous(self):
        p=self.make_pdf([[(100,100,'alpha'),(100,130,'alpha')]])
        with self.assertRaises(ValueError):verify_mention_literal(p,'alpha',self.evidence(p))

    def test_reject_unbound_or_forged_quote(self):
        p=self.make_pdf([[(100,100,'alpha'),(100,112,'beta')]])
        with self.assertRaises(ValueError):verify_mention_literal(p,'alphabeta',[{'id':'e','page_number':1,'quote':'alpha'}])
        with self.assertRaises(ValueError):verify_mention_literal(p,'alpha',[{'id':'e','page_number':1,'quote':'forged alpha'}])

if __name__ == '__main__': unittest.main()
