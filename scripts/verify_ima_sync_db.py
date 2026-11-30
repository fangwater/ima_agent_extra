#!/usr/bin/env python3
"""Read back project report rows and ensure all archived PDF paths resolve on NVMe."""
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from agent.storage import AnalysisStore
OTHER_SOURCE_PATTERN='hibor:%'
with AnalysisStore().session() as con:
    rows=con.execute('SELECT r.source_media_id,r.sha256,r.relative_path,s.directory FROM ima_reports.reports r LEFT JOIN ima_reports.storage_roots s ON s.name=r.storage_root_name WHERE r.source_media_id NOT LIKE %s',(OTHER_SOURCE_PATTERN,)).fetchall()
    # IMA sync receipts describe IMA rows only; other sources (M15 Hibor) are counted separately.
    other_sources=con.execute('SELECT count(*) AS n FROM ima_reports.reports WHERE source_media_id LIKE %s',(OTHER_SOURCE_PATTERN,)).fetchone()['n']
    hashes=set();references=0;paths=set()
    for row in rows:
        if row['sha256']:
            file=(Path(row['directory'])/row['relative_path']).resolve()
            if not file.is_relative_to(ROOT) or not file.is_file():
                raise ValueError('Archived PDF path missing or outside project NVMe')
            hashes.add(row['sha256']);references+=1;paths.add(str(file))
    duplicates=con.execute('SELECT count(*) AS n FROM (SELECT source_media_id FROM ima_reports.reports GROUP BY source_media_id HAVING count(*)>1) q').fetchone()['n']
    if duplicates:raise ValueError('Duplicate source rows')
print(json.dumps({'reports':len(rows),'downloaded_report_references':references,'physical_pdf_paths':len(paths),'unique_content_sha256':len(hashes),'duplicate_source_rows':duplicates,'other_source_reports':other_sources,'resolved_paths_on_nvme':True}))
