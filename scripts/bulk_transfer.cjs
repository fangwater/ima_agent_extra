#!/usr/bin/env node
// Download the selected reports through the authenticated browser session,
// then use the installed official skill to upload unchanged bytes to the personal KB.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { spawn } = require('child_process');
const { fileURLToPath } = require('url');
const ROOT = path.resolve(__dirname, '..');
const OUTPUT = path.join(ROOT, '商品期货研报');
const DATA = path.join(ROOT, 'data', 'bulk_transfer');
const KB = 'ima_kb_7uhyFslA';
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

function localName(title, mediaId) {
  let base = title.replace(/\.pdf$/i, '').replace(/[<>:"/\\|?*\x00-\x1f]/g, '_').replace(/[ .]+$/, '');
  const changed = base + '.pdf' !== title || Buffer.byteLength(base) > 220;
  while (Buffer.byteLength(base) > 220) base = [...base].slice(0, -1).join('');
  return base + (changed ? '__' + crypto.createHash('sha256').update(mediaId).digest('hex').slice(0,12) : '') + '.pdf';
}

class BrowserBridge {
  constructor(ws) {
    this.ws = ws; this.next = 1; this.pending = new Map();
    ws.onmessage = event => {
      const message = JSON.parse(event.data);
      if (!message.id) return;
      const wait = this.pending.get(message.id);
      if (!wait) return;
      this.pending.delete(message.id);
      if (message.error || message.result?.exceptionDetails) wait.reject(Error(message.error?.message || message.result.exceptionDetails.exception?.description || message.result.exceptionDetails.text));
      else wait.resolve(message.result.result.value);
    };
    ws.onclose = () => { for (const wait of this.pending.values()) wait.reject(Error('Browser session connection closed')); this.pending.clear(); };
  }
  async evaluate(expression) {
    const id = this.next++;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method: 'Runtime.evaluate', params: { expression, returnByValue: true, awaitPromise: true } }));
    });
  }
  call(name, argument) { return this.evaluate(`globalThis.__imaBulkBridge.${name}(${JSON.stringify(argument)})`); }
  static async connect() {
    const targets = await (await fetch('http://127.0.0.1:9229/json/list')).json();
    const driver = fs.realpathSync(path.join(ROOT, 'scripts/ima_web_session.cjs'));
    const target = targets.find(item => {
      try { return fs.realpathSync(fileURLToPath(item.url)) === driver; }
      catch { return false; }
    });
    if (!target) throw Error('Authenticated ima browser session not found');
    const socket = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
    return new BrowserBridge(socket);
  }
}

async function main() {
  fs.mkdirSync(DATA, { recursive: true });
  fs.mkdirSync(path.join(DATA, 'receipts'), { recursive: true });
  const ledgerPath = path.join(DATA, 'ledger.jsonl');
  const statusPath = path.join(DATA, 'status.json');
  const manifest = JSON.parse(fs.readFileSync(path.join(OUTPUT, 'manifest.json'), 'utf8'));
  const jobs = manifest.reports.map(item => ({ ...item, media_id: item.source_media_ids[0], target: path.join(OUTPUT, item.exchange_folder, localName(item.title, item.source_media_ids[0])) }))
    .sort((a,b) => b.title.localeCompare(a.title, 'zh'));
  if (new Set(jobs.map(job => job.target)).size !== jobs.length) throw Error('Output filename collision');
  const records = new Map();
  if (fs.existsSync(ledgerPath)) for (const line of fs.readFileSync(ledgerPath, 'utf8').trim().split('\n').filter(Boolean)) {
    const item = JSON.parse(line); records.set(item.media_id, item);
  }
  const bridge = await BrowserBridge.connect();
  const publicKey = fs.readFileSync(path.join(ROOT, 'config/ima_media_public_key.pem'), 'utf8');
  await bridge.evaluate(`(async()=>{
    const objects=[...process.mainModule.require('/tmp/ima-browser-tools/node_modules/playwright-core').chromium._connection._objects.values()];
    const page=objects.find(o=>o._type==='Page'&&o.url().includes('/wikis'));
    const request=objects.filter(o=>o._type==='Request').findLast(r=>r.url().includes('/get_knowledge_base_home_page'));
    if(!page||!request)throw Error('Authenticated ima page is required');
    const original=await request.allHeaders();
    const headers=Object.fromEntries(Object.entries(original).filter(([k])=>!k.startsWith(':')&&!k.startsWith('sec-')&&!['host','content-length','cookie','origin','referer','user-agent','accept-encoding','connection'].includes(k)));
    globalThis.__imaBulkBridge=process.mainModule.require(${JSON.stringify(path.join(ROOT, 'scripts/subscribed_media_export.cjs'))})({page,headers,publicKey:${JSON.stringify(publicKey)},sourceKb:'7314697732761447',personalKb:'001abcafa8c0673d',outputRoot:${JSON.stringify(OUTPUT)},allowedMediaIds:${JSON.stringify(jobs.map(job => job.media_id))}});
    return true;
  })()`);
  const cloud = new Map();
  let cursor = '', seen = new Set();
  while (true) {
    const page = await bridge.call('listPersonal', cursor);
    if (page.owner_role !== 10000) throw Error('Destination is not the authenticated personal library');
    for (const item of page.items) cloud.set(item.title, item);
    if (page.is_end) break;
    if (!page.next_cursor || seen.has(page.next_cursor)) throw Error('Invalid personal-library cursor');
    seen.add(page.next_cursor); cursor = page.next_cursor;
  }
  let uploadPaused = null, sourceStopped = null, finished = false;
  let activeProducers = 2, nextJob = 0;
  const queue = [], waiting = [];
  const startedAt = new Date().toISOString();
  function saveStatus() {
    const values = [...records.values()];
    const status = { total: jobs.length, processed: values.length,
      downloaded: values.filter(item => item.local_path).length,
      in_personal_library: values.filter(item => item.cloud_media_id).length,
      newly_uploaded: values.filter(item => item.uploaded_by_batch).length,
      already_present: values.filter(item => item.already_present).length,
      failed: values.filter(item => item.error).length,
      upload_queue: queue.length, upload_paused: uploadPaused, source_stopped: sourceStopped,
      finished, started_at: startedAt, updated_at: new Date().toISOString() };
    fs.writeFileSync(statusPath + '.tmp', JSON.stringify(status, null, 2));
    fs.renameSync(statusPath + '.tmp', statusPath);
    return status;
  }
  function record(item) {
    const merged = { ...records.get(item.media_id), ...item, updated_at: new Date().toISOString() };
    records.set(item.media_id, merged);
    fs.appendFileSync(ledgerPath, JSON.stringify(merged) + '\n');
    saveStatus(); return merged;
  }
  function push(job) { if (waiting.length) waiting.shift()(job); else queue.push(job); }
  async function pop() {
    if (queue.length) return queue.shift();
    if (!activeProducers) return null;
    return new Promise(resolve => waiting.push(resolve));
  }
  async function producer() {
    try {
      while (nextJob < jobs.length) {
        const job = jobs[nextJob++];
        let state = records.get(job.media_id) || { media_id: job.media_id, title: job.title, exchange_folder: job.exchange_folder };
        const existing = cloud.get(job.title);
        if (existing) state = { ...state, already_present: true, cloud_media_id: existing.media_id };
        const cached = fs.existsSync(job.target) && fs.statSync(job.target).size > 5;
        if (cached) {
          const fd = fs.openSync(job.target, 'r'), prefix = Buffer.alloc(5); fs.readSync(fd, prefix, 0, 5, 0); fs.closeSync(fd);
          if (prefix.toString() !== '%PDF-') throw Error('Existing cache has no PDF signature: ' + job.target);
          state = record({ ...state, local_path: job.target, bytes: fs.statSync(job.target).size });
        } else if (!sourceStopped) {
          try {
            const result = await bridge.call('exportPdf', { media_id: job.media_id, title: job.title, target: job.target });
            if (!result.success) {
              const message = `[${result.code ?? ''}] ${result.toast || result.message}`;
              if (/600001|110031|登录|过期|升级|明天|次数.*上限/.test(message)) sourceStopped = message;
              record({ ...state, error: message, stage: 'source_unavailable' }); continue;
            }
            state = record({ ...state, local_path: result.path, bytes: result.bytes, sha256: result.sha256, current_title: result.title });
          } catch (error) {
            sourceStopped = error.message;
            record({ ...state, error: error.message, stage: 'source_error' }); continue;
          }
        } else { record({ ...state, error: sourceStopped, stage: 'source_stopped' }); continue; }
        if (state.cloud_media_id) { record({ ...state, stage: 'complete_existing' }); continue; }
        push({ job, state });
      }
    } finally {
      activeProducers--;
      if (!activeProducers) while (waiting.length) waiting.shift()(null);
    }
  }
  async function consumer() {
    while (true) {
      const entry = await pop();
      if (!entry) break;
      const { job, state } = entry;
      if (uploadPaused) { record({ ...state, stage: 'downloaded_pending_upload', error: uploadPaused }); continue; }
      const receipt = path.join(DATA, 'receipts', crypto.createHash('sha256').update(job.media_id).digest('hex').slice(0,24) + '.json');
      const child = spawn('node', [path.join(ROOT, 'scripts/upload_pdf_to_ima.cjs'), state.local_path, KB, receipt, state.current_title || job.title], { env: process.env, stdio: ['ignore','pipe','pipe'] });
      let output = '';
      child.stdout.on('data', chunk => { output += chunk.toString(); });
      child.stderr.on('data', chunk => { output += chunk.toString(); });
      const exit = await new Promise(resolve => { child.on('close', resolve); child.on('error', () => resolve(-1)); });
      const result = fs.existsSync(receipt) ? JSON.parse(fs.readFileSync(receipt, 'utf8')) : { error: output.slice(-1200) };
      if (exit === 0 && result.committed) {
        cloud.set(job.title, { media_id: result.media_id });
        record({ ...state, cloud_media_id: result.media_id, uploaded_by_batch: true, upload_receipt: receipt, stage: 'complete', error: null });
      } else {
        const message = result.error || 'Upload process failed';
        uploadPaused = message; // Stop subsequent writes after an unresolved upload failure.
        record({ ...state, error: message, upload_receipt: receipt, stage: 'downloaded_pending_upload' });
      }
    }
  }
  const timer = setInterval(() => emit({ progress: saveStatus() }), 30000);
  emit({ started: saveStatus(), destination: '方海舟的知识库' });
  const uploads = consumer();
  await Promise.all([producer(), producer()]);
  await uploads;
  clearInterval(timer);
  // Verify committed media IDs against a fresh destination listing.
  try {
    const verified = new Set(); cursor = ''; seen = new Set();
    while (true) {
      const page = await bridge.call('listPersonal', cursor);
      for (const item of page.items) verified.add(item.media_id);
      if (page.is_end) break;
      if (!page.next_cursor || seen.has(page.next_cursor)) throw Error('Invalid verification cursor');
      seen.add(page.next_cursor); cursor = page.next_cursor;
      await sleep(300);
    }
    for (const item of [...records.values()]) if (item.cloud_media_id) record({ ...item, cloud_verified: verified.has(item.cloud_media_id) });
  } catch (error) { fs.writeFileSync(path.join(DATA, 'verification_error.json'), JSON.stringify({ error: error.message })); }
  finished = true;
  emit({ done: saveStatus() });
  bridge.ws.close();
}

module.exports = { localName, BrowserBridge };
if (require.main === module) main().catch(error => { emit({ error: error.message }); process.exitCode = 1; });
