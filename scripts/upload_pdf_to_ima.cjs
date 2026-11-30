#!/usr/bin/env node
// Official ima skill workflow: preflight -> duplicate check -> create -> COS -> add.
const fs = require('fs');
const path = require('path');
const os = require('os');
const crypto = require('crypto');
const { spawnSync } = require('child_process');
const skill = path.join(process.env.CODEX_HOME || path.join(os.homedir(), '.codex'), 'skills', 'ima-skill');
const { imaApi } = require(path.join(skill, 'ima_api.cjs'));

async function main() {
  const [file, knowledgeBaseId, receiptFile, originalFileName] = process.argv.slice(2);
  if (!file || !knowledgeBaseId || !receiptFile) throw Error('Usage: upload_pdf_to_ima.cjs FILE KB_ID RECEIPT');
  const receipt = { title: originalFileName || path.basename(file), knowledge_base_id: knowledgeBaseId, stages: [], committed: false };
  const secrets = [process.env.IMA_OPENAPI_CLIENTID, process.env.IMA_OPENAPI_APIKEY, process.env.IMA_CLIENT_ID, process.env.IMA_API_KEY].filter(Boolean);
  const clean = text => secrets.reduce((value, secret) => value.replaceAll(secret, '[REDACTED]'), String(text));
  const save = () => fs.writeFileSync(receiptFile, JSON.stringify(receipt, null, 2) + '\n');
  const stage = value => { value.at = new Date().toISOString(); receipt.stages.push(value); save(); console.log(JSON.stringify(value)); };
  async function api(endpoint, body) {
    for (let attempt = 0; ; attempt++) {
      // Only explicit rate-limit rejections are retried. Ambiguous write/network failures stop.
      const result = JSON.parse(await imaApi('openapi/wiki/v1/' + endpoint, body, {
        baseUrl: 'https://ima.qq.com', lastCheckFile: '/tmp/ima-api-research/official_skill_last_update_check',
      }));
      if ([110021, 200001].includes(result.code) && attempt < 4) {
        stage({ stage: 'rate_limit_retry', endpoint, code: result.code, retry: attempt + 1 });
        await new Promise(resolve => setTimeout(resolve, Math.min(30000, 3000 * 2 ** attempt)));
        continue;
      }
      if (result.code !== 0) throw Error(`[${result.code}] ${result.msg}`);
      return result.data;
    }
  }
  try {
    fs.mkdirSync(path.dirname(receiptFile), { recursive: true });
    const check = spawnSync('node', [path.join(skill, 'knowledge-base/scripts/preflight-check.cjs'), '--file', file], { encoding: 'utf8', timeout: 15000 });
    if (check.status !== 0) throw Error('Preflight failed: ' + check.stderr + check.stdout);
    const metadata = JSON.parse(check.stdout);
    if (!metadata.pass || metadata.media_type !== 1) throw Error('File did not pass PDF preflight');
    // Local cache paths may be shortened for filesystem limits; preserve the original cloud name.
    if (originalFileName) {
      if (!/\.pdf$/i.test(originalFileName) || originalFileName.length > 1024 || /[\x00-\x1f]/.test(originalFileName)) throw Error('Invalid original PDF filename');
      metadata.file_name = originalFileName;
    }
    receipt.sha256 = crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
    receipt.file_size = metadata.file_size;
    stage({ stage: 'preflight', pass: true, bytes: metadata.file_size });
    const cachedDuplicateCheck = require('./batch_duplicate_check.cjs').cachedCheck({ title: metadata.file_name,
      sha256: receipt.sha256, bytes: metadata.file_size, knowledgeBaseId });
    const repeated = cachedDuplicateCheck ? { results: [cachedDuplicateCheck] } :
      await api('check_repeated_names', { knowledge_base_id: knowledgeBaseId, params: [{ name: metadata.file_name, media_type: 1 }] });
    if (!Array.isArray(repeated.results) || repeated.results.length !== 1) throw Error('Duplicate-check response is incomplete');
    if (repeated.results[0].is_repeated !== false) throw Error('A file with this name already exists; no upload performed');
    stage({ stage: 'duplicate_check', is_repeated: false, batch_checked_at: cachedDuplicateCheck?.checked_at });
    const created = await api('create_media', {
      knowledge_base_id: knowledgeBaseId, file_name: metadata.file_name,
      file_size: metadata.file_size, content_type: metadata.content_type, file_ext: metadata.file_ext,
    });
    const credentials = created.cos_credential;
    if (!created.media_id || !credentials?.secret_id || !credentials?.secret_key || !credentials?.token || !credentials.cos_key) throw Error('Media creation returned incomplete upload credentials');
    secrets.push(credentials.secret_id, credentials.secret_key, credentials.token);
    receipt.created_media_id = created.media_id;
    stage({ stage: 'create_media', media_created: true });
    const uploadArgs = [path.join(skill, 'knowledge-base/scripts/cos-upload.cjs'), '--file', file,
      '--secret-id', credentials.secret_id, '--secret-key', credentials.secret_key,
      '--token', credentials.token, '--bucket', credentials.bucket_name, '--region', credentials.region,
      '--cos-key', credentials.cos_key, '--content-type', metadata.content_type,
      '--start-time', String(credentials.start_time), '--expired-time', String(credentials.expired_time), '--timeout', '300000'];
    const uploadEnv = { ...process.env };
    for (const key of ['IMA_OPENAPI_CLIENTID','IMA_OPENAPI_APIKEY','IMA_CLIENT_ID','IMA_API_KEY']) delete uploadEnv[key];
    const uploaded = spawnSync('node', uploadArgs, { encoding: 'utf8', timeout: 330000, env: uploadEnv });
    if (uploaded.status !== 0) throw Error('COS upload failed: ' + uploaded.stderr + uploaded.stdout);
    stage({ stage: 'cos_upload', success: true });
    const added = await api('add_knowledge', {
      knowledge_base_id: knowledgeBaseId, media_type: 1, media_id: created.media_id,
      title: metadata.file_name, file_info: { cos_key: credentials.cos_key, file_size: metadata.file_size, file_name: metadata.file_name },
    });
    receipt.media_id = added.media_id || created.media_id;
    receipt.committed = true;
    stage({ stage: 'add_knowledge', success: true });
    console.log(JSON.stringify({ committed: true, title: receipt.title, receipt: receiptFile }));
  } catch (error) {
    receipt.error = clean(error.message);
    save();
    console.error(JSON.stringify({ committed: receipt.committed, error: receipt.error, receipt: receiptFile }));
    process.exitCode = 1;
  }
}
const { withReceiptGuard } = require('./upload_receipt_guard.cjs');
const [guardFile, guardKb, guardReceipt, guardTitle] = process.argv.slice(2);
if (!guardFile || !guardKb || !guardReceipt) {
  console.error('Usage: upload_pdf_to_ima.cjs FILE KB_ID RECEIPT [ORIGINAL_NAME]');
  process.exitCode = 1;
} else {
  const bulkReceipt = path.basename(path.dirname(guardReceipt)) === 'receipts' && path.basename(path.dirname(path.dirname(guardReceipt))) === 'bulk_transfer';
  withReceiptGuard({ file: guardFile, knowledgeBaseId: guardKb, receiptFile: guardReceipt,
    title: guardTitle || path.basename(guardFile),
    pauseFile: bulkReceipt ? path.join(path.dirname(path.dirname(guardReceipt)), 'upload_pause.json') : null }, main)
    .then(result => { if (result.reused) console.log(JSON.stringify({ committed: true, reused_receipt: true })); })
    .catch(error => { console.error(error.message); process.exitCode = 1; });
}
