import unittest
from agent.tables import extract, from_ocr, join_continuation
from agent.layout import regions
import pymupdf
from agent.prepare import _bbox

class PDFTests(unittest.TestCase):
    def test_blank_is_not_declared_covered(self):
        doc=pymupdf.open(); page=doc.new_page()
        candidates=regions(page, [], _bbox)
        self.assertEqual(candidates[-1]['kind'], 'uncovered_possible')
        self.assertEqual(candidates[-1]['status'], 'review_required')
    def test_rotation_coordinates(self):
        doc=pymupdf.open(); page=doc.new_page(width=200,height=100); page.set_rotation(90)
        box=_bbox((10,20,40,50),page)
        self.assertTrue(0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1)
    def test_table_candidates_not_auto_merged(self):
        doc=pymupdf.open(); page=doc.new_page()
        tables,status=extract(page,1,_bbox)
        self.assertIn(status, ('candidates_only','failed'))
        self.assertTrue(all(t['continuation']=='unresolved' for t in tables))

    def test_ocr_table_and_strict_join(self):
        lines=[]
        for row, values in enumerate([['品种','价格(元/吨)'],['铜','-123.5'],['铝','456.7']]):
            for col, value in enumerate(values):
                x=.1+col*.4; y=.1+row*.15
                lines.append({'id':f'{row}-{col}','text':value,'confidence':.95,'bbox':[x,y,x+.1,y+.05]})
        a=from_ocr(lines,1,[0,0,1,1],'a')
        b=from_ocr(lines,2,[0,0,1,1],'b')
        self.assertEqual(a['rows'][1][1]['text'],'-123.5')
        self.assertEqual(a['header_rows'],[0])
        self.assertTrue(a['unit_evidence'])
        a['topic']=b['topic']='有色现货'
        result=join_continuation(a,b)
        self.assertEqual(result['status'],'joined_candidate')
        self.assertEqual(result['rows'][-1][0]['page_number'],2)
        b['unit_evidence'][0]['text']='价格(美元/吨)'
        self.assertEqual(join_continuation(a,b)['status'],'review_required')

if __name__ == '__main__': unittest.main()
