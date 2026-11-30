import tempfile
import time
import unittest
from pathlib import Path
from PIL import Image
from agent.ocr import OCR
from agent.paths import ROOT

class WorkerReliability(unittest.TestCase):
    def run_scenario(self, first):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as temp:
            root=Path(temp)
            exe=root/'.venv-ocr/bin/python'; exe.parent.mkdir(parents=True)
            marker=root/'marker'
            exe.write_text('#!/usr/bin/python3\nimport json,sys,time\nfrom pathlib import Path\nm=Path('+repr(str(marker))+')\nfor line in sys.stdin:\n if not m.exists():\n  m.touch()\n  '+first+'\n else:\n  print(json.dumps({"lines":[[[[10,20],[30,20],[30,40],[10,40]],"ok",0.9]]}),flush=True)\n')
            exe.chmod(0o755)
            image=root/'image.png'; Image.new('RGB',(100,100),'white').save(image)
            with OCR(root, timeout_seconds=.3) as ocr:
                old=ocr.process
                start=time.monotonic()
                result=ocr.recognize(image,'hash',1)
                self.assertEqual(result['status'],'failed')
                self.assertLess(time.monotonic()-start,3)
                self.assertIsNotNone(old.poll())
                result=ocr.recognize(image,'hash',1,region=[.1,.2,.5,.6])
                self.assertEqual(result['status'],'complete')
                self.assertEqual(result['lines'][0]['bbox'],[.1,.2,.3,.4])
                new=ocr.process
            self.assertIsNotNone(new.poll())
    def test_hung_and_restart(self): self.run_scenario('time.sleep(10)')
    def test_exit_and_restart(self): self.run_scenario('sys.exit(1)')
    def test_invalid_json_and_restart(self): self.run_scenario('print("invalid",flush=True)')

if __name__=='__main__': unittest.main()
