// Independent client for ima's authenticated media-envelope protocol.
// Protocol references and successful integration receipts are documented under docs/.
const fs = require('fs');
const http = require('http');
const https = require('https');
const path = require('path');
const crypto = require('crypto');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

const MAX_PDF_BYTES = 200 * 1024 * 1024;

function isAllowedFileHost(rawUrl) {
  const host = new URL(rawUrl).hostname;
  return host.endsWith('.myqcloud.com') || host === 'ima.qq.com';
}

function sanitizeCosHeaders(rawHeaders) {
  const out = {};
  for (const [k, v] of Object.entries(rawHeaders || {})) {
    const lk = k.toLowerCase();
    if (lk === 'cookie' || lk === 'authorization' || lk.startsWith('x-ima-')) continue;
    out[k] = v;
  }
  return out;
}

function hashFileStream(filePath) {
  return new Promise((resolve, reject) => {
    const hash = crypto.createHash('sha256');
    const rs = fs.createReadStream(filePath);
    rs.on('data', chunk => hash.update(chunk));
    rs.on('end', () => resolve(hash.digest('hex')));
    rs.on('error', reject);
  });
}

function streamDownloadToPart(rawUrl, headers, partPath, { expectedSize = 0, allowLocalhost = false, redirectsLeft = 3 } = {}) {
  return new Promise((resolve, reject) => {
    let parsed;
    try { parsed = new URL(rawUrl); } catch (err) { return reject(Object.assign(err, { stage: 'validate_file_host' })); }
    const isLocal = allowLocalhost && (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost');
    if (!isLocal && !isAllowedFileHost(rawUrl)) {
      return reject(Object.assign(Error('Unexpected file host'), { stage: 'validate_file_host' }));
    }
    const client = parsed.protocol === 'http:' ? http : https;
    const req = client.get(parsed, { headers: sanitizeCosHeaders(headers), timeout: 120000 }, res => {
      const status = res.statusCode || 0;
      if ([301, 302, 303, 307, 308].includes(status) && res.headers.location && redirectsLeft > 0) {
        res.resume();
        const nextUrl = new URL(res.headers.location, parsed).href;
        return resolve(streamDownloadToPart(nextUrl, {}, partPath, { expectedSize, allowLocalhost, redirectsLeft: redirectsLeft - 1 }));
      }
      if (status !== 200) {
        res.resume();
        return resolve({ httpStatus: status, ok: false });
      }
      fs.mkdirSync(path.dirname(partPath), { recursive: true });
      const ws = fs.createWriteStream(partPath);
      const hash = crypto.createHash('sha256');
      let total = 0;
      let headBuf = Buffer.alloc(0);
      let settled = false;
      const fail = (err, stage) => {
        if (settled) return;
        settled = true;
        res.destroy();
        ws.destroy();
        try { fs.unlinkSync(partPath); } catch {}
        reject(Object.assign(err, { stage }));
      };
      res.on('data', chunk => {
        if (settled) return;
        total += chunk.length;
        if (total > MAX_PDF_BYTES) return fail(Error('PDF exceeds size limit'), 'validate_pdf');
        if (headBuf.length < 5) {
          headBuf = Buffer.concat([headBuf, chunk.subarray(0, 5 - headBuf.length)]);
          if (headBuf.length === 5 && headBuf.toString() !== '%PDF-') {
            return fail(Error('Invalid PDF response'), 'validate_pdf');
          }
        }
        hash.update(chunk);
      });
      res.on('error', err => fail(err, 'read_file_bytes'));
      ws.on('error', err => fail(err, 'archive_file'));
      ws.on('finish', () => {
        if (settled) return;
        if (headBuf.length < 5 || headBuf.toString() !== '%PDF-') {
          return fail(Error('Invalid PDF response'), 'validate_pdf');
        }
        if (expectedSize && expectedSize !== total) {
          return fail(Error('PDF byte count differs from media response'), 'validate_pdf');
        }
        settled = true;
        resolve({ httpStatus: status, ok: true, bytes: total, sha256: hash.digest('hex') });
      });
      res.pipe(ws);
    });
    req.on('timeout', () => {
      req.destroy(Object.assign(Error('File download timeout'), { stage: 'file_request' }));
    });
    req.on('error', err => {
      try { fs.unlinkSync(partPath); } catch {}
      reject(Object.assign(err, { stage: err.stage || 'file_request' }));
    });
  });
}

module.exports = function install({ page, headers, publicKey, sourceKb, personalKb, outputRoot, allowedMediaIds, useNativeStream = false, allowLocalhostForTest = false }) {
  const root = path.resolve(outputRoot);
  const allowed = new Set(allowedMediaIds);
  const rsa = crypto.createPublicKey(publicKey);
  let nextRequestAt = 0;
  const extensionHeaders = { ...headers };
  extensionHeaders['x-ima-cookie'] = extensionHeaders['x-ima-cookie']
    .replace(/CLIENT-TYPE=[^;]+/, 'CLIENT-TYPE=256020')
    .replace(/WEB-VERSION=[^;]+/, 'WEB-VERSION=2.6.15');
  extensionHeaders.extension_version = '2.6.15';
  extensionHeaders['content-type'] = 'application/json';
  extensionHeaders.accept = 'application/json';

  async function exportPdf(job) {
    let stage = 'validate_job', httpStatus = null, businessCode = null;
    try {
      if (!allowed.has(job.media_id)) throw Error('Document is outside the selected report manifest');
      const target = path.resolve(job.target);
      if (!target.startsWith(root + path.sep)) throw Error('Invalid output path');
      const slot = Math.max(Date.now(), nextRequestAt);
      nextRequestAt = slot + 350;
      await pause(Math.max(0, slot - Date.now()));
      const key = crypto.randomBytes(16), nonce = crypto.randomBytes(12);
      const encoder = crypto.createCipheriv('aes-128-gcm', key, nonce);
      const body = JSON.stringify({ media_id: job.media_id, knowledge_base_id: sourceKb, knowledge_id: sourceKb });
      const packet = Buffer.concat([nonce, encoder.update(body, 'utf8'), encoder.final(), encoder.getAuthTag()]);
      const wrapped = crypto.publicEncrypt({ key: rsa, oaepHash: 'sha256', padding: crypto.constants.RSA_PKCS1_OAEP_PADDING }, key);
      const requestHeaders = { ...extensionHeaders, 'x-ima-cm': '1', 'x-ima-ckey': wrapped.toString('base64') };
      delete requestHeaders['x-ima-ctk'];
      stage = 'media_request';
      const response = await page.evaluate(async ({ headers, payload }) => {
        const result = await fetch('/cgi-bin/s/file_manager/get_media', {
          method: 'POST', credentials: 'include', headers, body: payload, signal: AbortSignal.timeout(90000),
        });
        return { status: result.status, text: await result.text() };
      }, { headers: requestHeaders, payload: packet.toString('base64') });
      httpStatus = response.status;
      if (response.status !== 200) return { success: false, error_stage: stage, error_kind: 'MEDIA_HTTP_ERROR', http_status: httpStatus, message: '官方媒体接口HTTP请求未成功' };
      stage = 'media_decode';
      let metadata;
      try { metadata = JSON.parse(response.text); } catch {
        const packet = Buffer.from(response.text, 'base64');
        if (packet.length < 29) throw Error('Invalid encrypted response');
        const decoder = crypto.createDecipheriv('aes-128-gcm', key, packet.subarray(0, 12));
        decoder.setAuthTag(packet.subarray(-16));
        metadata = JSON.parse(Buffer.concat([decoder.update(packet.subarray(12, -16)), decoder.final()]).toString());
      }
      stage = 'media_response';
      businessCode = Number.isFinite(Number(metadata.code)) ? Number(metadata.code) : null;
      const info = metadata.jump_url_info || {};
      const url = info.url || metadata.jump_url;
      if (businessCode !== 0 || !url) {
        return { success: false, code: businessCode, error_stage: stage, error_kind: businessCode === 0 ? 'MISSING_FILE_URL' : 'SOURCE_BUSINESS_ERROR', http_status: httpStatus, message: '官方媒体接口未提供可用文件' };
      }
      stage = 'validate_file_host';
      const parsedHost = new URL(url).hostname;
      const isLocal = allowLocalhostForTest && (parsedHost === '127.0.0.1' || parsedHost === 'localhost');
      if (!isLocal && !isAllowedFileHost(url)) throw Error('Unexpected file host');
      const expected = Number(metadata.file_size || 0);

      if (useNativeStream) {
        // Stream COS PDF directly to disk in Node; never buffer multi-MB PDFs in Chromium memory.
        stage = 'file_request';
        const partPath = target + '.part';
        let dl;
        try {
          dl = await streamDownloadToPart(url, info.headers || {}, partPath, { expectedSize: expected, allowLocalhost: allowLocalhostForTest });
        } catch (err) {
          if (err && err.stage) stage = err.stage;
          throw err;
        }
        httpStatus = dl.httpStatus;
        if (!dl.ok) return { success: false, error_stage: stage, error_kind: 'FILE_HTTP_ERROR', http_status: httpStatus, message: '原文件下载HTTP请求未成功' };
        stage = 'archive_file';
        if (fs.existsSync(target)) {
          const existingSha = await hashFileStream(target);
          try { fs.unlinkSync(partPath); } catch {}
          if (existingSha !== dl.sha256) {
            throw Error('Existing PDF bytes differ; refusing to replace archived file');
          }
        } else {
          fs.renameSync(partPath, target);
        }
        return { success: true, title: metadata.title || job.title, path: target, bytes: dl.bytes, sha256: dl.sha256, downloaded_at: new Date().toISOString() };
      }

      // Mock/fallback path (used by isolated unit tests supplying fake page.context().request.get).
      stage = 'file_request';
      const file = await page.context().request.get(url, { headers: sanitizeCosHeaders(info.headers || {}), timeout: 120000 });
      httpStatus = file.status();
      if (file.status() !== 200) return { success: false, error_stage: stage, error_kind: 'FILE_HTTP_ERROR', http_status: httpStatus, message: '原文件下载HTTP请求未成功' };
      stage = 'read_file_bytes';
      const bytes = await file.body();
      stage = 'validate_pdf';
      if (bytes.length > MAX_PDF_BYTES || bytes.subarray(0, 5).toString() !== '%PDF-') throw Error('Invalid PDF response');
      if (expected && expected !== bytes.length) throw Error('PDF byte count differs from media response');
      stage = 'archive_file';
      fs.mkdirSync(path.dirname(target), { recursive: true });
      if (fs.existsSync(target) && !fs.readFileSync(target).equals(bytes)) {
        throw Error('Existing PDF bytes differ; refusing to replace archived file');
      }
      if (!fs.existsSync(target)) {
        fs.writeFileSync(target + '.part', bytes);
        fs.renameSync(target + '.part', target);
      }
      return { success: true, title: metadata.title || job.title, path: target, bytes: bytes.length,
        sha256: crypto.createHash('sha256').update(bytes).digest('hex'), downloaded_at: new Date().toISOString() };
    } catch (error) {
      const kinds = { validate_job: 'JOB_CONTRACT_ERROR', media_request: 'MEDIA_REQUEST_ERROR', media_decode: 'MEDIA_DECODE_ERROR', media_response: 'MEDIA_RESPONSE_ERROR', validate_file_host: 'FILE_HOST_REJECTED', file_request: 'FILE_REQUEST_ERROR', read_file_bytes: 'FILE_READ_ERROR', validate_pdf: 'PDF_VALIDATION_ERROR', archive_file: 'ARCHIVE_WRITE_OR_CONFLICT' };
      return { success: false, error_stage: stage, error_kind: kinds[stage] || 'EXPORT_ERROR', http_status: httpStatus, code: businessCode, message: '报告导出或下载未完成；安全诊断字段已保留' };
    }
  }

  async function listPersonal(cursor = '') {
    const result = await page.evaluate(async ({ headers, kb, cursor }) => {
      const response = await fetch('/cgi-bin/knowledge_tab_reader/get_knowledge_list', {
        method: 'POST', credentials: 'include', headers: { ...headers, 'content-type': 'application/json' },
        body: JSON.stringify({ knowledge_base_id: kb, folder_id: kb, cursor, limit: 50, sort_type: 9, need_default_cover: false, version: '' }),
        signal: AbortSignal.timeout(60000),
      });
      return response.json();
    }, { headers, kb: personalKb, cursor });
    if (result.code !== 0) throw Error(`[${result.code}] ${result.msg}`);
    return { is_end: result.is_end, next_cursor: result.next_cursor, owner_role: result.knowledge_base_info?.user_permission_info?.role_type,
      items: result.knowledge_list.map(item => ({ media_id: item.media_id, title: item.title, file_size: item.file_size, is_creator: item.creator_info?.is_creator })) };
  }
  return { exportPdf, listPersonal };
};
