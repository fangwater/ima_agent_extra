#!/usr/bin/env python3
"""Refresh human-readable progress; verify and package only after the runner finishes."""
import json
from pathlib import Path
import subprocess
import sys
import time

from reconcile_transfer import ROOT, reconcile


while True:
    summary = reconcile()
    keys = ['generated_at', 'selected_unique_reports', 'downloaded', 'in_personal_library',
            'cloud_verified', 'failures', 'source_deleted', 'other_failures', 'upload_paused', 'source_stopped', 'runner_finished']
    print(json.dumps({key: summary[key] for key in keys}, ensure_ascii=False), flush=True)
    if summary['runner_finished']:
        if not summary['overall_task_complete'] and not summary['available_scope_complete']:
            print(json.dumps({'complete': False, 'message': 'Review pending or missing reports; no complete archive generated'}), flush=True)
            sys.exit(1)
        verified = reconcile(verify_sha256=True)
        print(json.dumps({'sha256_verified': verified['local_sha256_verified']}, ensure_ascii=False), flush=True)
        subprocess.run([sys.executable, str(ROOT / 'scripts/package_reports.py')], check=True)
        break
    time.sleep(30)
