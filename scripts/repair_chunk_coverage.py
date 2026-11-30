#!/usr/bin/env python3
"""Repair only rejected out-of-batch not-reviewed coverage, then source-validate."""
import argparse
import sys
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from agent.paths import read_json,write_json,local_path
from agent.coverage import normalize_chunk_coverage
from agent.validation import validate_analysis
p=argparse.ArgumentParser();p.add_argument('prepared');p.add_argument('rejected');p.add_argument('output');args=p.parse_args()
rejected=read_json(local_path(args.rejected))
if rejected.get('validation_reason')!='Coverage must register every physical page once':raise SystemExit('Refusing repair for another validation reason')
prepared=read_json(local_path(args.prepared));analysis=normalize_chunk_coverage(prepared,rejected['payload'])
result=validate_analysis(prepared,analysis)
write_json(local_path(args.output,must_exist=False),analysis)
print(result)
