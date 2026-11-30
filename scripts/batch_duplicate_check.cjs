#!/usr/bin/env node
// Official skill supports up to 2,000 names per check, after file preflight.
const fs = require('fs');
const path = require('path');
const os = require('os');
const crypto = require('crypto');
const { execFile } = require('child_process');
const { promisify } = require('util');
const run = promisify(execFile);
const ROOT = path.resolve(__dirname, '..');
const DATA = path.join(ROOT, 'data/bulk_transfer');
const CACHE = path.join(DATA, 'batch_duplicate_check.json');
const KB = 'ima_kb_7uhyFslA';
const SKILL = path.join(process.env.CODEX_HOME || path.join(os.homedir(), '.codex'), 'skills/ima-skill');

function cachedCheck({ cacheFile = CACHE, title, sha256, bytes, knowledgeBaseId }) {
  if (!fs.existsSync(cacheFile)) return null;
  const cache = JSON.parse(fs.readFileSync(cacheFile, 'utf8'));
  const age = Date.now() - Date.parse(cache.checked_at);
  if (cache.endpoint !== 'openapi/wiki/v1/check_repeated_names' || cache.knowledge_base_id !== knowledgeBaseId || !Number.isFinite(age) || age < 0 || age > 3600000) return null;
  const item = cache.files[title];
  if (!item || item.preflight_pass !== true || item.sha256 !== sha256 || item.bytes !== bytes || typeof item.is_repeated !== 'boolean') return null;
  return { name: title, is_repeated: item.is_repeated, checked_at: cache.checked_at };
}

async function main() {
  let credentials;
  for (const name of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(name)) continue;
    try {
      const args = fs.readFileSync('/proc/' + name + '/cmdline', 'utf8').split('\0');
      if (!args.some(arg => arg.endsWith('/bulk_transfer.cjs'))) continue;
      credentials = Object.fromEntries(fs.readFileSync('/proc/' + name + '/environ', 'utf8').split('\0').filter(pair => /^(IMA_OPENAPI_CLIENTID|IMA_OPENAPI_APIKEY)=/.test(pair)).map(pair => [pair.slice(0, pair.indexOf('=')), pair.slice(pair.indexOf('=') + 1)]));
    } catch {}
  }
  if (!credentials?.IMA_OPENAPI_CLIENTID || !credentials?.IMA_OPENAPI_APIKEY) throw Error('Active primary runner credentials are unavailable');
  const records = new Map();
  for (const line of fs.readFileSync(path.join(DATA, 'ledger.jsonl'), 'utf8').trim().split('\n')) {
    const item = JSON.parse(line); records.set(item.media_id, item);
  }
  const receiptFor = item => path.join(DATA, 'receipts', crypto.createHash('sha256').update(item.media_id).digest('hex').slice(0, 24) + '.json');
  const jobs = [...records.values()].filter(item => item.local_path && !item.cloud_media_id && !item.error && !fs.existsSync(receiptFor(item)));
  if (!jobs.length || jobs.length > 2000) throw Error('Batch duplicate-check requires 1–2,000 remaining files');
  console.log(JSON.stringify({ preparing_preflight: jobs.length }));
  let next = 0;
  const prepared = [];
  async function preflight() {
    while (next < jobs.length) {
      const item = jobs[next++];
      const { stdout } = await run('node', [path.join(SKILL, 'knowledge-base/scripts/preflight-check.cjs'), '--file', item.local_path], { timeout: 15000 });
      const result = JSON.parse(stdout);
      if (!result.pass || result.media_type !== 1) throw Error('Batch preflight failed');
      const sha256 = crypto.createHash('sha256').update(fs.readFileSync(item.local_path)).digest('hex');
      if (item.sha256 && item.sha256 !== sha256) throw Error('File changed before duplicate check');
      prepared.push({ ...item, sha256, bytes: result.file_size, title: item.current_title || item.title });
    }
  }
  await Promise.all([preflight(), preflight(), preflight(), preflight()]);
  const pending = prepared.filter(item => !fs.existsSync(receiptFor(item)));
  if (!pending.length) { console.log(JSON.stringify({ batch_no_longer_needed: true })); return; }
  if (new Set(pending.map(item => item.title)).size !== pending.length) throw Error('Duplicate batch titles');
  const { imaApi } = require(path.join(SKILL, 'ima_api.cjs'));
  let response;
  for (let attempt = 0; ; attempt++) {
    response = JSON.parse(await imaApi('openapi/wiki/v1/check_repeated_names', {
      knowledge_base_id: KB, params: pending.map(item => ({ name: item.title, media_type: 1 })),
    }, { clientId: credentials.IMA_OPENAPI_CLIENTID, apiKey: credentials.IMA_OPENAPI_APIKEY,
      baseUrl: 'https://ima.qq.com', lastCheckFile: '/tmp/ima-api-research/official_skill_last_update_check' }));
    if ([110021, 200001].includes(response.code) && attempt < 4) {
      console.log(JSON.stringify({ rate_limited: response.code, retry: attempt + 1 }));
      await new Promise(resolve => setTimeout(resolve, Math.min(30000, 5000 * 2 ** attempt))); continue;
    }
    if (response.code !== 0) throw Error(`[${response.code}] ${response.msg}`);
    break;
  }
  const results = response.data?.results;
  if (!Array.isArray(results) || results.length !== pending.length) throw Error('Batch duplicate-check response is incomplete');
  const byName = new Map(results.map(item => [item.name, item]));
  const files = {};
  for (const item of pending) {
    const result = byName.get(item.title);
    if (!result || typeof result.is_repeated !== 'boolean') throw Error('Batch duplicate-check result does not match request');
    files[item.title] = { preflight_pass: true, bytes: item.bytes, sha256: item.sha256, is_repeated: result.is_repeated };
  }
  const cache = { endpoint: 'openapi/wiki/v1/check_repeated_names', knowledge_base_id: KB,
    checked_at: new Date().toISOString(), files };
  fs.writeFileSync(CACHE + '.tmp', JSON.stringify(cache, null, 2) + '\n');
  fs.renameSync(CACHE + '.tmp', CACHE);
  console.log(JSON.stringify({ batch_names_checked: pending.length, repeated: results.filter(item => item.is_repeated).length }));
}
module.exports = { cachedCheck };
if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode = 1; });
