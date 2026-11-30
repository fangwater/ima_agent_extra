#!/usr/bin/env python3
"""Run pipeline/model tests, project PG rollback tests and legacy catalog tests."""
from datetime import datetime,timezone
import json
import os
from pathlib import Path
import sys
import unittest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
os.environ['TMPDIR']=str(ROOT/'tmp')
os.environ['PIP_CACHE_DIR']=str(ROOT/'.cache/pip')
os.environ['IMA_ANALYSIS_TEST_DB']='1'
loader=unittest.TestLoader()
suite=unittest.TestSuite([
    loader.discover(str(ROOT/'tests'),pattern='test_*.py'),
    loader.loadTestsFromNames(['agent.test_storage','agent.test_fundamentals','agent.test_domain','agent.test_domain_pg','agent.test_pdf_processing','agent.test_ocr']),
    unittest.TestLoader().discover(str(ROOT/'db'),pattern='test_*.py'),
])
result=unittest.TextTestRunner(verbosity=1).run(suite)
receipt={'checked_at':datetime.now(timezone.utc).isoformat(),'tests_run':result.testsRun,'failures':len(result.failures),'errors':len(result.errors),'skipped':len(result.skipped),'successful':result.wasSuccessful(),'scope':'Pipeline/model boundaries, chunk/reference ownership, review binding, PG5435 rollback queue/storage/domain, OCR subprocess recovery, legacy catalog importer. Actual model acceptance recorded separately; fixtures rolled back.'}
path=ROOT/'data/agent/test_result.json';path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(receipt,indent=2)+'\n')
print(json.dumps(receipt,ensure_ascii=False))
sys.exit(0 if result.wasSuccessful() else 1)
