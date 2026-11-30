const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const os = require('os');
const path = require('path');
const crypto = require('crypto');
const { withReceiptGuard } = require('./upload_receipt_guard.cjs');

test('simultaneous attempts commit only once, validate receipt and preserve failures', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'ima-upload-guard-test-'));
  try {
    const file = path.join(dir, 'a.pdf');
    fs.writeFileSync(file, '%PDF-test');
    const options = { file, knowledgeBaseId: 'test-kb', receiptFile: path.join(dir, 'receipt.json'), title: 'a.pdf', pauseFile: path.join(dir, 'pause.json') };
    let writes = 0;
    const upload = async () => {
      writes++;
      await new Promise(resolve => setTimeout(resolve, 50));
      fs.writeFileSync(options.receiptFile, JSON.stringify({ committed: true, knowledge_base_id: 'test-kb', title: 'a.pdf', media_id: 'test-media', sha256: crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex') }));
    };
    const result = await Promise.all([withReceiptGuard(options, upload), withReceiptGuard(options, upload), withReceiptGuard(options, upload)]);
    assert.equal(writes, 1);
    assert.equal(result.filter(item => item.reused).length, 2);
    fs.writeFileSync(file, '%PDF-changed');
    await assert.rejects(withReceiptGuard(options, upload), /does not match/);
    assert.equal(writes, 1);
    assert.ok(fs.existsSync(options.pauseFile));
    const pending = { ...options, receiptFile: path.join(dir, 'pending.json') };
    fs.writeFileSync(pending.receiptFile, '{"committed":false,"error":"uncertain write"}');
    await assert.rejects(withReceiptGuard(pending, upload), /uncertain write/);
    assert.deepEqual(JSON.parse(fs.readFileSync(pending.receiptFile)), { committed: false, error: 'uncertain write' });
    await assert.rejects(withReceiptGuard({ ...options, receiptFile: path.join(dir, 'new.json') }, upload), /paused/);
    assert.equal(writes, 1);
  } finally { fs.rmSync(dir, { recursive: true, force: true }); }
});
