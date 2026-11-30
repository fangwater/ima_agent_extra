import copy
import unittest
from urllib.parse import parse_qs,urlsplit
from scripts.report_digest_readback import all_claims

class ReadbackTests(unittest.TestCase):
    def source(self,count=184):
        records=[{'id':str(i)} for i in range(count)]
        def fetch(path):
            q=parse_qs(urlsplit(path).query);page=int(q['page'][0]);size=int(q['page_size'][0]);start=(page-1)*size
            return {'items':copy.deepcopy(records[start:start+size]),'total':count,'total_pages':(count+size-1)//size,'page':page,'page_size':size,'current_total':6,'counts_complete':True,'count_scope':'current PDFs','query_scope':None}
        return fetch
    def test_complete_pages_filters_forwarded_and_empty(self):
        paths=[];source=self.source()
        def fetch(path):paths.append(path);return source(path)
        result=all_claims(fetch,'panel=views&commodity_document_scope='+'a'*32)
        self.assertEqual(len(result['items']),184);self.assertEqual(result['readback_pages'],[{'page':1,'count':100},{'page':2,'count':84}]);self.assertEqual(len(paths),2)
        self.assertTrue(all('panel=views' in p and 'commodity_document_scope=' in p for p in paths))
        self.assertEqual(all_claims(self.source(0))['items'],[])
    def test_reject_duplicate_truncation_and_total_drift(self):
        for mode in ['duplicate','short','drift']:
            source=self.source()
            def fetch(path):
                result=source(path)
                if result['page']==2:
                    if mode=='duplicate':result['items'][0]['id']='0'
                    elif mode=='short':result['items'].pop()
                    else:result['current_total']=7
                return result
            with self.subTest(mode=mode),self.assertRaises(ValueError):all_claims(fetch)
    def test_reject_external_page_controls_and_unbounded_size(self):
        for query in ['page=1','page_size=100']:
            with self.assertRaises(ValueError):all_claims(self.source(),query)
        with self.assertRaises(ValueError):all_claims(self.source(),page_size=101)

if __name__=='__main__':unittest.main()
