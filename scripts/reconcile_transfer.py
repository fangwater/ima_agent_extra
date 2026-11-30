#!/usr/bin/env python3
"""Reconcile the existing selection with PDF files, upload receipts and final read-back."""
import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def write_json(path, value):
    temporary = path.with_suffix(path.suffix + '.reconcile.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    temporary.replace(path)


def read_ledger(path):
    records = {}
    lines = path.read_text().splitlines()
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            if i == len(lines) - 1:
                continue  # A running append may be visible before its final byte.
            raise
        records[record['media_id']] = record
    return records


def reconcile(root=ROOT, verify_sha256=False):
    output = root / '商品期货研报'
    data = root / 'data/bulk_transfer'
    manifest = json.loads((output / 'manifest.json').read_text())
    status = json.loads((data / 'status.json').read_text())
    ledger = read_ledger(data / 'ledger.jsonl')
    rows = manifest['reports']
    for row in rows:
        state = next((ledger[mid] for mid in row['source_media_ids'] if mid in ledger), {})
        receipt_path = data / 'receipts' / (hashlib.sha256(row['source_media_ids'][0].encode()).hexdigest()[:24] + '.json')
        receipt = {}
        if receipt_path.exists():
            try:
                receipt = json.loads(receipt_path.read_text())
            except json.JSONDecodeError:
                if status['finished']:
                    raise
        local_path = Path(state.get('local_path') or row.get('local_path') or output / row['exchange_folder'] / row['title'])
        local_ok = False
        if local_path.is_file():
            with local_path.open('rb') as file:
                local_ok = file.read(5) == b'%PDF-'
            local_ok &= local_path.stat().st_size == int(state.get('bytes') or row.get('bytes') or local_path.stat().st_size)
        row['download_status'] = '已下载' if local_ok else '待下载'
        if local_ok:
            row['local_path'] = str(local_path.resolve())
            row['relative_path'] = local_path.resolve().relative_to(output.resolve()).as_posix()
            row['bytes'] = local_path.stat().st_size
            row['sha256'] = state.get('sha256') or receipt.get('sha256') or row.get('sha256')
            if verify_sha256:
                with local_path.open('rb') as file:
                    actual_hash = hashlib.file_digest(file, 'sha256').hexdigest()
                if row['sha256'] and row['sha256'] != actual_hash:
                    raise ValueError('Downloaded file hash mismatch: ' + row['title'])
                if receipt.get('committed') and receipt.get('sha256') != actual_hash:
                    raise ValueError('Uploaded file hash mismatch: ' + row['title'])
                row['sha256'] = actual_hash
                row['local_sha256_verified'] = True
        else:
            row.pop('local_path', None)
        committed = receipt.get('committed') is True
        if committed and receipt.get('title') != (state.get('current_title') or row['title']):
            raise ValueError('Upload receipt title mismatch: ' + row['title'])
        cloud_id = state.get('cloud_media_id') or (receipt.get('media_id') if committed else None)
        row['personal_library_status'] = '待加入'
        row['cloud_verified'] = state.get('cloud_verified') if cloud_id else None
        row['uploaded_by_batch'] = committed or bool(state.get('uploaded_by_batch'))
        row['already_present_before_batch'] = bool(state.get('already_present'))
        if cloud_id:
            row['personal_library_media_id'] = cloud_id
            row['personal_library_status'] = ('已加入并回读确认' if row['cloud_verified'] is True else
                                              '最终回读未找到' if row['cloud_verified'] is False else '已加入，待最终回读')
        row['error'] = receipt.get('error') or state.get('error')
        row['source_deleted'] = row['error'] == '[0] 当前内容已被删除'
        if row['source_deleted'] and not local_ok:
            row['download_status'] = '源文件已删除'
            if not cloud_id:
                row['personal_library_status'] = '源文件已删除，未加入'
        if committed:
            row['upload_receipt'] = str(receipt_path.resolve())
            if row['error'] is None:
                row['error'] = None
    summary = {**manifest['summary'],
               'downloaded': sum(row['download_status'] == '已下载' for row in rows),
               'downloaded_bytes': sum(row.get('bytes', 0) for row in rows if row['download_status'] == '已下载'),
               'in_personal_library': sum(bool(row.get('personal_library_media_id')) for row in rows),
               'newly_uploaded_by_batch': sum(row['uploaded_by_batch'] for row in rows),
               'already_present_before_batch': sum(row['already_present_before_batch'] for row in rows),
               'cloud_verified': sum(row['cloud_verified'] is True for row in rows),
               'cloud_missing_on_final_readback': sum(row['cloud_verified'] is False for row in rows),
               'failures': sum(bool(row['error']) for row in rows),
               'source_deleted': sum(row['source_deleted'] for row in rows),
               'other_failures': sum(bool(row['error']) and not row['source_deleted'] for row in rows),
               'runner_finished': status['finished'],
               'upload_paused': status.get('upload_paused'), 'source_stopped': status.get('source_stopped'),
               'local_sha256_verified': sum(row.get('local_sha256_verified') is True for row in rows),
               'generated_at': datetime.now(timezone.utc).isoformat()}
    summary['overall_task_complete'] = summary['downloaded'] == len(rows) == summary['cloud_verified'] and not summary['failures']
    summary['available_reports'] = len(rows) - summary['source_deleted']
    summary['available_scope_complete'] = (summary['runner_finished'] and summary['downloaded'] == summary['available_reports'] == summary['cloud_verified'] and not summary['other_failures'])
    manifest['summary'] = summary
    write_json(output / 'manifest.json', manifest)
    columns = ['title', 'exchange_folder', 'exchanges', 'products', 'confidence', 'download_status',
               'personal_library_status', 'relative_path', 'local_path', 'bytes', 'sha256', 'error']
    def write_csv(destination, selected):
        temporary = destination.with_suffix('.reconcile.tmp')
        with temporary.open('w', encoding='utf-8-sig', newline='') as file:
            writer = csv.DictWriter(file, fieldnames=columns, extrasaction='ignore')
            writer.writeheader()
            for row in selected:
                writer.writerow({key: '、'.join(value) if isinstance(value, list) else value for key, value in row.items() if key in columns})
        temporary.replace(destination)
    write_csv(output / '商品期货研报清单.csv', rows)
    write_csv(output / '未能获取报告.csv', [row for row in rows if row['error']])
    for folder in sorted({row['exchange_folder'] for row in rows}):
        write_csv(output / folder / '目录.csv', [row for row in rows if row['exchange_folder'] == folder])
    for name, predicate in [('待转存标题.txt', lambda row: not row.get('personal_library_media_id') and not row['source_deleted']),
                            ('待下载标题.txt', lambda row: row['download_status'] != '已下载' and not row['source_deleted']),
                            ('源文件已删除.txt', lambda row: row['source_deleted'])]:
        pending = [row['title'] for row in rows if predicate(row)]
        (output / name).write_text('\n'.join(pending) + ('\n' if pending else ''))
    table = ['| 本地分类 | 候选报告 | 已下载 | 已加入个人库 | 回读确认 |', '| --- | ---: | ---: | ---: | ---: |']
    for folder, count in summary['by_folder'].items():
        selected = [row for row in rows if row['exchange_folder'] == folder]
        table.append(f"| {folder} | {count} | {sum(row['download_status'] == '已下载' for row in selected)} | {sum(bool(row.get('personal_library_media_id')) for row in selected)} | {sum(row['cloud_verified'] is True for row in selected)} |")
    text = ('# 商品期货报告处理状态\n\n' +
            ('处理完成。' if summary['overall_task_complete'] else '可获取报告已处理完成，部分源文件已删除。' if summary['available_scope_complete'] else '批量任务尚未全部完成。') +
            '已验证自动流程：订阅库导出原始 PDF → 官方 ima 技能上传 → 个人库回读。\n\n' +
            f"统计时间：{summary['generated_at']}。筛选 {len(rows):,} 篇，已下载 {summary['downloaded']:,} 篇，个人库已加入 {summary['in_personal_library']:,} 篇，最终回读确认 {summary['cloud_verified']:,} 篇，失败 {summary['failures']} 篇。\n\n" +
            f"服务端明确返回原文件已删除：{summary['source_deleted']} 篇；其他未解决失败：{summary['other_failures']} 篇。缺失标题和原因见 未能获取报告.csv。\n\n" +
            '个人知识库为「方海舟的知识库」；目前个人库中的报告位于根目录，本地 PDF 按下表分类。分类依据是标题和品种关键词，未逐篇阅读全文；综合及跨交易所报告单列。\n\n' +
            '\n'.join(table) + '\n\n' +
            '以 manifest.json 和各文件夹目录.csv 为明细；data/bulk_transfer/ledger.jsonl 与 receipts/ 保留执行回执。直接复制接口仍未验证成功，不影响已验证的导出再上传流程。\n')
    if summary['upload_paused'] or summary['source_stopped']:
        text += f"\n上传暂停原因：{summary['upload_paused']}\n源文件读取停止原因：{summary['source_stopped']}\n"
    (output / '处理状态.md').write_text(text)
    previous_path = root / 'data/automatic_transfer_status.json'
    previous = json.loads(previous_path.read_text()) if previous_path.exists() else {}
    previous.update(automatic_transfer_success=summary['in_personal_library'] > summary['already_present_before_batch'],
                    workflow='Authenticated subscribed PDF export -> official ima skill upload -> personal library read-back',
                    selected_report_candidates=len(rows), downloaded=summary['downloaded'],
                    automatic_transfer_new_documents=summary['newly_uploaded_by_batch'] + 1,
                    pilot_automatically_added_documents=1, in_personal_library=summary['in_personal_library'],
                    cloud_verified=summary['cloud_verified'], overall_task_complete=summary['overall_task_complete'],
                    available_scope_complete=summary['available_scope_complete'], source_deleted=summary['source_deleted'],
                    generated_at=summary['generated_at'])
    previous.pop('personal_library_titles', None)
    previous['direct_copy_verified'] = False
    write_json(previous_path, previous)
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--verify-sha256', action='store_true')
    args = parser.parse_args()
    print(json.dumps(reconcile(verify_sha256=args.verify_sha256), ensure_ascii=False, indent=2))
