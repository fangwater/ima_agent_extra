#!/usr/bin/env python3
"""Package the verified selection into a portable ZIP64 archive."""
import hashlib
import json
from pathlib import Path
import shutil
import zipfile

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / '商品期货研报'


def main():
    manifest = json.loads((OUTPUT / 'manifest.json').read_text())
    summary = manifest['summary']
    if not summary.get('overall_task_complete') and not summary.get('available_scope_complete'):
        raise RuntimeError('Refusing to label an incomplete transfer as a complete archive')
    rows = [row for row in manifest['reports'] if row['download_status'] == '已下载' and row['cloud_verified'] is True]
    if len(rows) != summary['downloaded'] or any(not row.get('local_sha256_verified') for row in rows):
        raise RuntimeError('Every packaged PDF must be downloaded, read back and checksum verified')
    pdfs = [Path(row['local_path']) for row in rows]
    if len(set(pdfs)) != len(rows) or any(not file.is_relative_to(OUTPUT) for file in pdfs):
        raise RuntimeError('Invalid or duplicated report path')
    checksums = OUTPUT / 'SHA256SUMS.txt'
    checksums.write_text(''.join(row['sha256'] + '  ' + Path(row['local_path']).relative_to(OUTPUT).as_posix() + '\n' for row in rows))
    metadata = [OUTPUT / '商品期货研报清单.csv', OUTPUT / '未能获取报告.csv', OUTPUT / '处理状态.md', checksums, *sorted(OUTPUT.rglob('目录.csv'))]
    files = pdfs + metadata
    expected_size = sum(file.stat().st_size for file in files)
    if shutil.disk_usage(ROOT).free < expected_size + 1024 ** 3:
        raise RuntimeError('Insufficient space for archive and working-space reserve')
    archive = ROOT / ('商品期货研报_可获取报告_按交易所.zip' if summary.get('source_deleted') else '商品期货研报_按交易所.zip')
    temporary = archive.with_suffix('.zip.part')
    with zipfile.ZipFile(temporary, 'w', compression=zipfile.ZIP_STORED, allowZip64=True) as result:
        for file in files:
            result.write(file, arcname=file.relative_to(ROOT).as_posix())
    with zipfile.ZipFile(temporary) as result:
        names = result.namelist()
        if len(names) != len(set(names)) or sum(name.lower().endswith('.pdf') for name in names) != len(rows):
            raise RuntimeError('Archive entry count does not match the selected reports')
        if sum(item.file_size for item in result.infolist()) != expected_size:
            raise RuntimeError('Archive byte count differs from the original files')
    temporary.replace(archive)
    with archive.open('rb') as file:
        digest = hashlib.file_digest(file, 'sha256').hexdigest()
    archive.with_suffix('.zip.sha256').write_text(digest + '  ' + archive.name + '\n')
    receipt = {'archive': str(archive), 'reports': len(rows), 'bytes': archive.stat().st_size,
               'selected_candidates': len(manifest['reports']), 'source_deleted': summary.get('source_deleted', 0),
               'complete_for_catalog_snapshot': summary['overall_task_complete'],
               'complete_for_available_scope': summary['available_scope_complete'],
               'sha256': digest, 'pdf_bytes': summary['downloaded_bytes'],
               'pdf_checksums_verified': summary.get('local_sha256_verified') == len(rows)}
    (ROOT / 'data/bulk_transfer/archive.json').write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
