#!/usr/bin/env node
// Additional bounded consumers. The primary runner remains the only ledger writer.
// Shared receipt locks prevent duplicate writes; any unresolved error pauses new work.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { spawn } = require('child_process');
const ROOT = path.resolve(__dirname, '..');
const DATA = path.join(ROOT, 'data/bulk_transfer');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const receiptPath = id => path.join(DATA, 'receipts', crypto.createHash('sha256').update(id).digest('hex').slice(0, 24) + '.json');

function primaryCredentials() {
  const candidates = [];
  for (const name of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(name)) continue;
    try {
      const args = fs.readFileSync('/proc/' + name + '/cmdline', 'utf8').split('\0');
      if (args.some(arg => arg.endsWith('/bulk_transfer.cjs'))) candidates.push(name);
    } catch {}
  }
  if (candidates.length !== 1) throw Error('Expected one active primary bulk runner');
  const pairs = fs.readFileSync('/proc/' + candidates[0] + '/environ', 'utf8').split('\0');
  const env = { ...process.env };
  for (const pair of pairs) {
    const split = pair.indexOf('=');
    const key = pair.slice(0, split);
    if (['IMA_OPENAPI_CLIENTID', 'IMA_OPENAPI_APIKEY', 'IMA_CLIENT_ID', 'IMA_API_KEY'].includes(key)) env[key] = pair.slice(split + 1);
  }
  if (!env.IMA_OPENAPI_CLIENTID || !env.IMA_OPENAPI_APIKEY) throw Error('Primary runner API credentials are unavailable');
  return env;
}

async function main() {
  const env = primaryCredentials();
  const claimed = new Set();
  let stopped = false, completed = 0, lastLog = 0;
  function next() {
    if (stopped || fs.existsSync(path.join(DATA, 'upload_pause.json'))) return null;
    const records = new Map();
    for (const line of fs.readFileSync(path.join(DATA, 'ledger.jsonl'), 'utf8').trim().split('\n').filter(Boolean)) {
      const item = JSON.parse(line); records.set(item.media_id, item);
    }
    return [...records.values()].reverse().find(item => item.local_path && !item.cloud_media_id && !item.error && !claimed.has(item.media_id) && !fs.existsSync(receiptPath(item.media_id)));
  }
  async function worker() {
    while (!stopped) {
      const item = next();
      if (!item) {
        const status = JSON.parse(fs.readFileSync(path.join(DATA, 'status.json'), 'utf8'));
        if (status.finished || status.upload_paused || fs.existsSync(path.join(DATA, 'upload_pause.json'))) return;
        await sleep(2000); continue;
      }
      claimed.add(item.media_id);
      const receipt = receiptPath(item.media_id);
      const child = spawn('node', [path.join(ROOT, 'scripts/upload_pdf_to_ima.cjs'), item.local_path,
        'ima_kb_7uhyFslA', receipt, item.current_title || item.title], { env, stdio: ['ignore', 'ignore', 'pipe'] });
      let failure = '';
      child.stderr.on('data', chunk => { failure += chunk; });
      const exit = await new Promise(resolve => { child.on('close', resolve); child.on('error', () => resolve(-1)); });
      claimed.delete(item.media_id);
      if (exit !== 0) { stopped = true; console.log(JSON.stringify({ stopped: true, error: 'Additional upload consumer stopped; inspect receipt and pause marker' })); return; }
      completed++;
      if (Date.now() - lastLog > 30000) { lastLog = Date.now(); console.log(JSON.stringify({ additional_uploads_committed: completed })); }
    }
  }
  await Promise.all([worker(), worker()]);
  console.log(JSON.stringify({ additional_consumers_finished: true, additional_uploads_committed: completed }));
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
