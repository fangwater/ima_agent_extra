// Coordinate upload processes by receipt; an unresolved write is never retried.
const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

async function withReceiptGuard({ file, knowledgeBaseId, receiptFile, title, pauseFile, waitMs = 360000 }, upload) {
  fs.mkdirSync(path.dirname(receiptFile), { recursive: true });
  const lock = receiptFile + '.lock';
  const deadline = Date.now() + waitMs;
  while (true) {
    try { fs.mkdirSync(lock); break; }
    catch (error) {
      if (error.code !== 'EEXIST') throw error;
      if (Date.now() >= deadline) throw Error('Upload receipt is still locked; no second upload performed');
      await pause(200);
    }
  }
  try {
    if (fs.existsSync(receiptFile)) {
      const previous = JSON.parse(fs.readFileSync(receiptFile, 'utf8'));
      if (!previous.committed) throw Error(previous.error || 'An earlier upload has an unresolved receipt; no retry performed');
      const sha256 = crypto.createHash('sha256').update(fs.readFileSync(file)).digest('hex');
      if (previous.knowledge_base_id !== knowledgeBaseId || previous.title !== title || previous.sha256 !== sha256 || !previous.media_id) {
        throw Error('Committed receipt does not match this file and destination');
      }
      return { reused: true };
    }
    if (pauseFile && fs.existsSync(pauseFile)) throw Error('Batch uploads paused after an unresolved failure');
    await upload();
    if (process.exitCode) {
      const receipt = fs.existsSync(receiptFile) ? JSON.parse(fs.readFileSync(receiptFile, 'utf8')) : {};
      throw Error(receipt.error || 'Upload failed');
    }
    return { reused: false };
  } catch (error) {
    if (pauseFile) {
      try { fs.writeFileSync(pauseFile, JSON.stringify({ error: error.message, at: new Date().toISOString() }), { flag: 'wx' }); }
      catch (writeError) { if (writeError.code !== 'EEXIST') throw writeError; }
    }
    throw error;
  } finally { fs.rmdirSync(lock); }
}
module.exports = { withReceiptGuard };
