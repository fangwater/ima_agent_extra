"""Generated page assets and evidence endpoints, using actual archived sources."""
import io,json,unittest
from pathlib import Path
import pymupdf
from PIL import Image
from urllib.error import HTTPError
import test_silicon_web as support

class SiliconPageHTTPTests(unittest.TestCase):
    setUpClass=classmethod(support.SiliconHTTPTests.setUpClass.__func__)
    tearDownClass=classmethod(support.SiliconHTTPTests.tearDownClass.__func__)
    get=support.SiliconHTTPTests.get
    data=support.SiliconHTTPTests.data
    def test_page_assets_and_crop_fallback(self):
        receipt=json.loads(Path('data/agent/silicon_archive/page_evidence_receipt.json').read_text())
        for status in receipt['crop_status_counts']:
            link=next(x for x in receipt['links'] if x['crop_status']==status)
            with self.get(link['crop_url']) as response:
                self.assertEqual(response.headers['X-Evidence-Crop-Status'],status)
                with Image.open(io.BytesIO(response.read())) as im:self.assertGreater(im.width,0)
            with self.get(link['page_pdf_url']) as response:
                with pymupdf.open(stream=response.read(),filetype='pdf') as pdf:self.assertEqual(len(pdf),1)
            with self.get(link['page_image_url'],{'Range':'bytes=0-1'}) as response:
                self.assertEqual(response.status,206);self.assertEqual(response.read(),b'\xff\xd8')
        sha=link['source_sha256']; listing=self.data('/api/reports/'+sha+'/pages?page_size=1')
        self.assertEqual(listing['asset_status'],'ready');self.assertEqual(len(listing['items']),1)
        for suffix,code in [('/pages/0/image',404),('/pages/9999/image',404),('/pages?page_size=101',400),('/pages/1/../../manifest.json',404)]:
            with self.subTest(suffix=suffix),self.assertRaises(HTTPError) as error:self.get('/api/reports/'+sha+suffix)
            self.assertEqual(error.exception.code,code)

    def test_reading_context_keeps_exact_bbox_and_whole_page(self):
        samples=[('cba67a23-21aa-5719-8427-1845abe7e35c',1,[0.673702,0.801416,0.704573,0.810344]),('24e00e6b-1246-50bd-8c67-faf8d114f7d0',1,[0.673702,0.759899,0.704573,0.768827]),('7acc555f-2a2f-54d4-bdf0-4fea123ba07d',0,[0.1,0.25,0.98,0.48])]
        for identifier,index,original_bbox in samples:
            evidence=self.data('/api/records/'+identifier)['record']['evidence'][index]
            self.assertEqual(evidence['bbox'],original_bbox)
            self.assertEqual(evidence['context_image_url'],evidence['page_image_url'])
            self.assertEqual(evidence['context_bbox'],[0,0,1,1])
            with self.get(evidence['context_image_url']) as response:
                with Image.open(io.BytesIO(response.read())) as full:
                    self.assertEqual(full.size,(evidence['context_pixel_width'],evidence['context_pixel_height']))
                    self.assertGreaterEqual(min(full.size),1000)
                    with self.get(evidence['crop_url']) as crop_response:
                        with Image.open(io.BytesIO(crop_response.read())) as exact:self.assertGreater(full.width*full.height,exact.width*exact.height)
