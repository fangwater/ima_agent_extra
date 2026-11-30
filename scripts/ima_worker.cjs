#!/usr/bin/env node
// Persistent worker around the installed official ima helper. No credentials on disk.
const fs = require('fs');
const path = require('path');
const readline = require('readline');
const os = require('os');
const skillRoot = path.join(process.env.CODEX_HOME || path.join(os.homedir(), '.codex'), 'skills', 'ima-skill');
const { imaApi } = require(path.join(skillRoot, 'ima_api.cjs'));
const emit = value => process.stdout.write(JSON.stringify(value) + '\n');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function api(endpoint, body) {
  for (let attempt = 0; ; attempt++) {
    let result;
    try {
      result = JSON.parse(await imaApi(`openapi/wiki/v1/${endpoint}`, body, {
        baseUrl: 'https://ima.qq.com',
        lastCheckFile: path.join(__dirname, '..', 'tmp', 'official_skill_last_update_check'),
      }));
    } catch (error) {
      if (error.code === -200 || attempt >= 2) throw error;
      await delay(1000 * (attempt + 1));
      continue;
    }
    if ([110021, 200001].includes(result.code) && attempt < 4) {
      emit({ progress: 'rate_limit_backoff', seconds: 20 * (attempt + 1) });
      await delay(20000 * (attempt + 1));
      continue;
    }
    if (result.code !== 0) throw new Error(`[${result.code}] ${result.msg}`);
    return result.data;
  }
}

async function catalog(job) {
  fs.mkdirSync(path.dirname(job.output), { recursive: true });
  const journal = `${job.output}.pages.jsonl`;
  const checkpoint = `${job.output}.state.json`;
  let state = { queue: [{ id: job.kb_id, cursor: '', seen: [] }], visited: [], pages: 0 };
  const records = new Map();
  if (fs.existsSync(checkpoint)) {
    state = JSON.parse(fs.readFileSync(checkpoint, 'utf8'));
    if (fs.existsSync(journal)) {
      for (const line of fs.readFileSync(journal, 'utf8').trim().split('\n').filter(Boolean)) {
        for (const item of JSON.parse(line).items) records.set(item.media_id, item);
      }
    }
  }
  const visited = new Set(state.visited);
  while (state.queue.length) {
    const folder = state.queue[0];
    const request = { knowledge_base_id: job.kb_id, cursor: folder.cursor, limit: 50 };
    if (folder.id !== job.kb_id) request.folder_id = folder.id;
    const data = await api('get_knowledge_list', request);
    if (!Array.isArray(data.knowledge_list) || typeof data.is_end !== 'boolean') {
      throw new Error('Catalog response has no valid entries or pagination status');
    }
    for (const item of data.knowledge_list) {
      records.set(item.media_id, item);
      if (job.recursive && item.media_type === 99 && !visited.has(item.media_id)
          && !state.queue.some(entry => entry.id === item.media_id)) {
        state.queue.push({ id: item.media_id, cursor: '', seen: [] });
      }
    }
    fs.appendFileSync(journal, JSON.stringify({ folder: folder.id, cursor: folder.cursor, items: data.knowledge_list }) + '\n');
    state.pages++;
    if (data.is_end) {
      visited.add(folder.id);
      state.queue.shift();
    } else {
      const next = data.next_cursor;
      if (!next || next === folder.cursor || folder.seen.includes(next)) throw new Error('Missing or repeated cursor');
      folder.seen.push(folder.cursor);
      folder.cursor = next;
    }
    state.visited = [...visited];
    fs.writeFileSync(checkpoint, JSON.stringify(state));
    if (state.pages % 10 === 0 || !state.queue.length) {
      emit({ progress: 'catalog', pages: state.pages, entries: records.size, remaining_folders: state.queue.length });
    }
    if (state.queue.length) await delay(job.delay_ms || 1500);
  }
  const result = { knowledge_base_id: job.kb_id, complete: true, recursive: !!job.recursive,
    pages: state.pages, collected_at: new Date().toISOString(), knowledge_list: [...records.values()] };
  fs.writeFileSync(job.output, JSON.stringify(result, null, 2));
  emit({ done: 'catalog', output: job.output, entries: records.size, pages: state.pages });
}

async function main() {
  emit({ ready: true });
  const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of input) {
    try {
      const job = JSON.parse(line);
      if (job.action === 'quit') break;
      if (job.action === 'catalog') await catalog(job);
      else if (job.action === 'read') {
        if (!['get_knowledge_list', 'search_knowledge_base', 'get_knowledge_base', 'search_knowledge', 'get_media_info'].includes(job.endpoint)) {
          throw new Error('Unsupported read endpoint');
        }
        const result = await api(job.endpoint, job.body || {});
        // Signed file access information stays in memory, never in responses or receipts.
        if (result.url_info) result.url_info = { available: !!result.url_info.url };
        if (job.output) fs.writeFileSync(job.output, JSON.stringify(result, null, 2));
        emit({ done: 'read', result });
      } else throw new Error('Unknown worker action');
    } catch (error) {
      let message = error.message || String(error);
      for (const key of ['IMA_OPENAPI_CLIENTID', 'IMA_OPENAPI_APIKEY']) {
        if (process.env[key]) message = message.replaceAll(process.env[key], '[REDACTED]');
      }
      emit({ error: message });
    }
  }
}
main().catch(error => { emit({ error: error.message }); process.exitCode = 1; });
