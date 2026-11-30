#!/usr/bin/env node
// Keep authentication in the browser; execute same-origin requests from the page itself.
// This avoids losing the actual browser's Origin, Referer, User-Agent and cookie context.
const fs = require('fs');
const path = require('path');
const readline = require('readline');
const { chromium } = require(process.env.IMA_PLAYWRIGHT_MODULE || 'playwright-core');
const ROOT = 'https://ima.qq.com';
const allowed = new Set([
  '/cgi-bin/knowledge_tab_reader/get_knowledge_list',
  '/cgi-bin/knowledge_tab_reader/get_knowledge',
  '/cgi-bin/knowledge_tab_reader/get_addable_knowledge_base_list',
  '/cgi-bin/knowledge_tab_writer/copy_knowledge',
  '/cgi-bin/knowledge_tab_writer/add_knowledge',
  '/cgi-bin/knowledge_tab_sse/copy_knowledge_sse',
]);
const emit = data => process.stdout.write(JSON.stringify(data) + '\n');

function sanitize(value) {
  if (Array.isArray(value)) return value.map(sanitize);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value).map(([key, item]) => [key,
      /cookie|token|authorization|secret|bkn/i.test(key) ? '[REDACTED]' : sanitize(item)]));
  }
  if (typeof value === 'string' && value.startsWith('https://')) {
    try { const u = new URL(value); if (u.search) u.search = '[REDACTED]'; return u.toString(); } catch {}
  }
  return value;
}

async function main() {
  const browser = await chromium.launch({ headless: true, executablePath: process.env.IMA_BROWSER_EXECUTABLE });
  const context = await browser.newContext({ viewport: { width: 1280, height: 900 }, locale: 'zh-CN' });
  let authHeaders = null;
  let lastObservedNames = [];
  context.on('request', async request => {
    if (!request.url().startsWith(ROOT + '/cgi-bin/')) return;
    const headers = await request.allHeaders();
    if (headers['x-ima-cookie'] && headers['x-ima-bkn']) {
      // Only replay the authentication fields. Browser-controlled fields stay browser-controlled.
      authHeaders = Object.fromEntries(['x-ima-cookie', 'x-ima-bkn', 'from_browser_ima']
        .filter(key => headers[key]).map(key => [key, headers[key]]));
      lastObservedNames = Object.keys(headers);
    }
  });
  let page = await context.newPage();
  await page.goto(ROOT, { waitUntil: 'domcontentloaded', timeout: 60000 });
  emit({ ready: true });
  const input = readline.createInterface({ input: process.stdin, crlfDelay: Infinity });
  for await (const line of input) {
    try {
      const job = JSON.parse(line);
      if (job.action === 'quit') break;
      if (job.action === 'status') {
        emit({ pages: context.pages().map(p => p.url()), authentication_observed: !!authHeaders,
          observed_header_names: lastObservedNames, text: (await page.locator('body').innerText()).slice(0,3000) });
      } else if (job.action === 'qr') {
        if (job.refresh) await page.reload({ waitUntil: 'domcontentloaded', timeout: 60000 });
        await page.waitForTimeout(1000);
        if (!page.frames().some(frame => frame.url().includes('open.weixin.qq.com'))) {
          const login = page.getByText('登录', { exact: true }).first();
          const modalVisible = await page.locator('.ant-modal-wrap').first().isVisible().catch(() => false);
          if (!modalVisible && await login.isVisible()) await login.click({ timeout: 10000 });
        }
        const frame = await Promise.race([
          new Promise(resolve => {
            const timer = setInterval(() => {
              const found = page.frames().find(frame => frame.url().includes('open.weixin.qq.com'));
              if (found) { clearInterval(timer); resolve(found); }
            }, 200);
            setTimeout(() => { clearInterval(timer); resolve(null); }, 15000);
          }),
        ]);
        if (!frame) throw Error('WeChat login QR frame was not found');
        const image = frame.locator('img.qrcode').first();
        await image.waitFor({ state: 'attached', timeout: 20000 });
        const imageUrl = new URL(await image.getAttribute('src'), frame.url()).href;
        const imageResponse = await context.request.get(imageUrl);
        if (!imageResponse.ok()) throw Error('Login QR image request failed');
        fs.writeFileSync(job.output, await imageResponse.body());
        emit({ saved_qr: job.output });
      } else if (job.action === 'open_wikis') {
        page = context.pages().find(p => p.url().includes('/wikis')) || page;
        if (!page.url().includes('/wikis')) {
          const [opened] = await Promise.all([
            context.waitForEvent('page', { timeout: 20000 }),
            page.getByText('知识库', { exact: true }).first().click(),
          ]);
          page = opened;
          await page.waitForLoadState('domcontentloaded');
        }
        await page.getByText('个人知识库', { exact: true }).first().waitFor({ timeout: 30000 });
        emit({ opened: page.url(), text: (await page.locator('body').innerText()).slice(0,2500) });
      } else if (job.action === 'request') {
        if (!allowed.has(job.path)) throw Error('Unsupported official endpoint');
        if (!authHeaders || new URL(page.url()).origin !== ROOT) throw Error('Authenticated ima page required');
        const result = await page.evaluate(async ({ endpoint, body, headers, sse }) => {
          const response = await fetch(endpoint, {
            method: 'POST', credentials: 'include',
            headers: { ...headers, 'content-type': 'application/json', accept: sse ? 'text/event-stream' : 'application/json' },
            body: JSON.stringify(body),
          });
          const text = await response.text();
          let value;
          try { value = JSON.parse(text); } catch { value = text; }
          return { http_status: response.status, content_type: response.headers.get('content-type'), response: value };
        }, { endpoint: job.path, body: job.body || {}, headers: authHeaders, sse: !!job.sse });
        const safe = sanitize(result);
        if (job.output) fs.writeFileSync(job.output, JSON.stringify(safe, null, 2) + '\n');
        emit(safe);
      } else if (job.action === 'catalog') {
        if (!authHeaders) throw Error('Authenticated ima page required');
        const post = async (endpoint, body) => {
          const result = await page.evaluate(async ({ endpoint, body, headers }) => {
            const response = await fetch(endpoint, { method: 'POST', credentials: 'include',
              headers: { ...headers, 'content-type': 'application/json' }, body: JSON.stringify(body),
              signal: AbortSignal.timeout(60000) });
            return response.json();
          }, { endpoint, body, headers: authHeaders });
          if (result.code !== 0) throw Error(`[${result.code}] ${result.msg || result.toast_text || 'Catalog request failed'}`);
          return result;
        };
        const result = await require('./collect_web_catalog.cjs')({ post,
          knowledgeBaseId: job.kb_id, output: job.output, delayMs: job.delay_ms || 1500 });
        emit({ done: 'catalog', ...result });
      } else if (job.action === 'export_batch') {
        if (!authHeaders) throw Error('Authenticated ima page required');
        const manifest = JSON.parse(fs.readFileSync(job.manifest, 'utf8'));
        const exporter = require('./subscribed_media_export.cjs')({ page, headers: authHeaders,
          publicKey: fs.readFileSync(path.join(__dirname, '..', 'config/ima_media_public_key.pem'), 'utf8'),
          sourceKb: job.kb_id, outputRoot: job.output_root,
          allowedMediaIds: manifest.jobs.map(item => item.media_id) });
        for (const item of manifest.jobs) {
          const result = await exporter.exportPdf(item);
          fs.appendFileSync(job.ledger, JSON.stringify({ media_id: item.media_id, title: item.title, ...result }) + '\n');
          emit({ progress: 'export', success: result.success });
          if (!result.success) break;
        }
        emit({ done: 'export_batch' });
      } else throw Error('Unknown action');
    } catch (error) { emit({ error: error.message.replace(/https?:\/\/[^\s"']+/g, '[REDACTED_URL]') }); }
  }
  await browser.close();
  process.exit(0);
}
main().catch(error => { emit({ error: error.message }); process.exitCode = 1; });
