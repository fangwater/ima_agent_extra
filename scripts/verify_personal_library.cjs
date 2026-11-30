#!/usr/bin/env node
// Read-only verification using the official API. Credentials are accepted in memory.
const fs = require('fs');
const path = require('path');
const os = require('os');
const readline = require('readline');
const ROOT = path.resolve(__dirname, '..');
const DATA = path.join(ROOT, 'data/bulk_transfer');
const { imaApi } = require(path.join(process.env.CODEX_HOME || path.join(os.homedir(), '.codex'), 'skills/ima-skill/ima_api.cjs'));
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function main() {
  const input = readline.createInterface({ input: process.stdin });
  const credentials = await new Promise(resolve => input.once('line', line => { resolve(JSON.parse(line)); input.close(); }));
  let cursor = '', pages = 0;
  const seen = new Set(), actual = new Map();
  while (true) {
    let response;
    for (let attempt = 0; ; attempt++) {
      response = JSON.parse(await imaApi('openapi/wiki/v1/get_knowledge_list', {
        knowledge_base_id: 'ima_kb_7uhyFslA', cursor, limit: 50,
      }, { clientId: credentials.clientId, apiKey: credentials.apiKey, baseUrl: 'https://ima.qq.com',
        lastCheckFile: '/tmp/ima-api-research/official_skill_last_update_check' }));
      if ([110021, 200001].includes(response.code) && attempt < 4) {
        console.log(JSON.stringify({ rate_limited: response.code, retry: attempt + 1 }));
        await sleep(Math.min(30000, 5000 * 2 ** attempt)); continue;
      }
      if (response.code !== 0) throw Error(`[${response.code}] ${response.msg}`);
      break;
    }
    const data = response.data;
    const items = data.knowledge_list;
    if (!Array.isArray(items)) throw Error('Official personal-library response has no knowledge_list');
    for (const item of items) actual.set(item.media_id, { title: item.title, media_type: item.media_type });
    pages++;
    if (pages % 10 === 0) console.log(JSON.stringify({ verified_pages: pages, observed_entries: actual.size }));
    if (data.is_end) break;
    if (!data.next_cursor || seen.has(data.next_cursor)) throw Error('Invalid official verification cursor');
    seen.add(data.next_cursor); cursor = data.next_cursor;
    await sleep(350);
  }
  const records = new Map();
  const ledger = path.join(DATA, 'ledger.jsonl');
  for (const line of fs.readFileSync(ledger, 'utf8').trim().split('\n')) { const item = JSON.parse(line); records.set(item.media_id, item); }
  let verified = 0, missing = 0, titleMismatch = 0;
  const events = [];
  for (const item of records.values()) if (item.cloud_media_id) {
    const found = actual.get(item.cloud_media_id);
    const titleOk = found?.title === (item.current_title || item.title);
    const ok = !!found && titleOk;
    if (ok) verified++; else missing++;
    if (found && !titleOk) titleMismatch++;
    events.push(JSON.stringify({ ...item, cloud_verified: ok, cloud_verification_source: 'official_openapi',
      updated_at: new Date().toISOString() }));
  }
  fs.appendFileSync(ledger, events.join('\n') + '\n');
  const summary = { checked_at: new Date().toISOString(), pages, observed_entries: actual.size,
    selected_verified: verified, selected_missing: missing, title_mismatches: titleMismatch };
  fs.writeFileSync(path.join(DATA, 'official_cloud_readback.json'), JSON.stringify(summary, null, 2) + '\n');
  console.log(JSON.stringify(summary));
  if (missing) process.exitCode = 1;
}
main().catch(error => { console.error(error.message); process.exitCode = 1; });
