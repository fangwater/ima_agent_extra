const test=require('node:test'),assert=require('node:assert/strict'),fs=require('fs'),path=require('path');const {plan}=require('./ima_catalog_policy.cjs');const ROOT=path.resolve(__dirname,'..');
test('default incremental falls back to full traversal without a trusted baseline',t=>{const root=fs.mkdtempSync(path.join(ROOT,'tmp/catalog-policy-test-'));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));const p=plan({root});assert.equal(p.effective_mode,'full_bootstrap');assert.equal(p.early_stop_enabled,false);assert.equal(p.directory_requests_saved_guaranteed,0)});
test('known IDs or timestamp field names never imply a safe early stop',t=>{const root=fs.mkdtempSync(path.join(ROOT,'tmp/catalog-policy-test-'));t.after(()=>fs.rmSync(root,{recursive:true,force:true}));fs.mkdirSync(path.join(root,'data/ima_catalog_index'),{recursive:true});fs.writeFileSync(path.join(root,'data/ima_catalog_index/latest.json'),JSON.stringify({baseline_at:'2026-11-12',summary:{metadata_time_fields_observed:['update_time']},known_ids:['a','b']}));const p=plan({root});assert.equal(p.effective_mode,'incremental_conservative');assert.equal(p.early_stop_enabled,false);assert.equal(p.scan_uncertain_folders_completely,true);assert.equal(plan({root,requestedMode:'full'}).effective_mode,'full_calibration');assert.throws(()=>plan({root,requestedMode:'arbitrary'}));});

const { createHash } = require('node:crypto');
const { loadBaseline } = require('./ima_catalog_policy.cjs');
const collect = require('./collect_web_catalog.cjs');
const DAY = 24 * 3600 * 1000;
const WATERMARK = 1_795_500_000_000;
const OLD_TIMESTAMP = String((WATERMARK - 3 * DAY) / 1000);

function tempRoot(t) {
  const root = fs.mkdtempSync(path.join(ROOT, 'tmp/catalog-m1-'));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  return root;
}

function seedIndex(root, snapshot, overrides = {}) {
  const raw = JSON.stringify(snapshot);
  const sha256 = createHash('sha256').update(raw).digest('hex');
  const base = path.join(root, 'data/ima_catalog_index');
  const filename = path.join(base, 'versions', sha256 + '.json');
  fs.mkdirSync(path.dirname(filename), { recursive: true });
  fs.writeFileSync(filename, raw);
  const pointer = { sha256, baseline_at: new Date().toISOString(),
    summary: { early_stop_ready: true, watermark_max_update_time_ms: WATERMARK }, ...overrides };
  fs.writeFileSync(path.join(base, 'latest.json'), JSON.stringify(pointer));
  return filename;
}

function item(id, extra = {}) {
  return { media_id: id, title: id + '.pdf', media_type: 1, file_size: 123,
    md5_sum: 'a'.repeat(32), update_time: OLD_TIMESTAMP, ...extra };
}

function folder(id, parent) {
  return item(id, { media_type: 99, parent_folder_id: parent });
}

function snapshot(items, folders = {}) {
  return { records: Object.fromEntries(items.map(metadata => [metadata.media_id, { metadata, visibility: 'visible' }])),
    folders: Object.fromEntries(Object.entries(folders).map(([id, folder_metadata]) => [id, { folder_metadata }])) };
}

function head(baseline) {
  return { early_stop_enabled: true, watermark_ms: WATERMARK, baseline_sha256: baseline };
}

function page(knowledge_list, next_cursor = '', extra = {}) {
  return { knowledge_list, is_end: !next_cursor, next_cursor, ...extra };
}

function readCatalog(output) {
  return JSON.parse(fs.readFileSync(output, 'utf8'));
}

test('verified snapshots enable the 48-hour head policy and reconcile after seven days', t => {
  const root = tempRoot(t);
  const baseline = snapshot([item('known')]);
  seedIndex(root, baseline);
  const p = plan({ root });
  assert.equal(p.effective_mode, 'incremental_head');
  assert.equal(p.early_stop_enabled, true);
  assert.equal(p.lookback_ms, 2 * DAY);
  assert.equal(p.min_known_streak, 100);
  assert.equal(p.watermark_ms, WATERMARK);
  assert.deepEqual(loadBaseline(root, p), baseline);
  assert.equal(plan({ root, requestedMode: 'full' }).early_stop_enabled, false);
  seedIndex(root, baseline, { baseline_at: new Date(Date.now() - 8 * DAY).toISOString() });
  assert.equal(plan({ root }).effective_mode, 'full_periodic_reconcile');
  assert.equal(plan({ root }).early_stop_enabled, false);
});

test('missing, corrupt and non-finite watermark baselines remain conservative', t => {
  const root = tempRoot(t);
  const baseline = snapshot([item('known')]);
  const filename = seedIndex(root, baseline);
  const p = plan({ root });
  fs.appendFileSync(filename, ' ');
  assert.equal(loadBaseline(root, p), null);
  assert.equal(plan({ root }).effective_mode, 'incremental_conservative');
  assert.equal(loadBaseline(root, { baseline_sha256: '../latest' }), null);
  fs.unlinkSync(filename);
  assert.equal(plan({ root }).effective_mode, 'incremental_conservative');
  seedIndex(root, baseline, { summary: { early_stop_ready: true, watermark_max_update_time_ms: '123' } });
  assert.equal(plan({ root }).early_stop_enabled, false);
});

test('100 known old items across pages merge the tail and child version shortcuts traverse nested folders', async t => {
  const output = path.join(tempRoot(t), 'catalog.json');
  const old = Array.from({ length: 100 }, (_, i) => item('known-' + i));
  const child = folder('child', 'root');
  const nested = folder('nested', 'child');
  const firstScreenItem = item('live', { update_time: WATERMARK });
  const tail = item('tail');
  const copy = item('child-doc', { parent_folder_id: 'child' });
  const baseline = snapshot([...old, child, nested, tail, copy, item('hidden'), item('page-folder-doc', {
    parent_folder_id: 'page-folder',
  })], { root: { version: 'root-v' }, child: { version: 'child-v', total_size: 120 }, nested: { version: 'nested-v' } });
  baseline.records.hidden.visibility = 'not_visible';
  baseline.records.tail.introduction = 'Previously reviewed catalog introduction';
  const responses = [
    page([firstScreenItem, ...old.slice(0, 49)], 'second', { is_update: false }),
    page([...old.slice(49, 96), item('pinned', { is_top: true, update_time: WATERMARK }),
      folder('page-folder', 'root'), item('camel-pin', { isTop: true })], 'third'),
    page(old.slice(96), 'never-requested'),
    page([item('page-folder-live', { parent_folder_id: 'page-folder' })]),
    { isUpdate: false, totalSize: '120' },
    page([item('nested-doc', { parent_folder_id: 'nested' })]),
  ];
  const requests = [];
  const result = await collect({ knowledgeBaseId: 'root', output, policy: head('baseline'), baseline, delayMs: 0,
    post: async (_, body) => { requests.push([body.folder_id, body.cursor, body.version]); return responses.shift(); } });
  assert.equal(result.complete, true);
  assert.deepEqual(requests, [['root', '', 'root-v'], ['root', 'second', ''], ['root', 'third', ''],
    ['page-folder', '', ''], ['child', '', 'child-v'], ['nested', '', 'nested-v']]);
  const catalog = readCatalog(output);
  assert.equal(catalog.collection_mode, 'incremental_merged');
  assert.deepEqual(catalog.early_stopped_folders, ['root']);
  assert.deepEqual(catalog.skipped_unchanged_folders, ['child']);
  assert(catalog.pages_saved_estimate > 0);
  const rows = new Map(catalog.knowledge_list.map(row => [row.media_id, row]));
  for (const id of ['live', 'tail', 'nested', 'nested-doc', 'child-doc', 'page-folder-live', 'pinned']) assert(rows.has(id), id);
  assert.equal(rows.get('tail').introduction, baseline.records.tail.introduction);
  assert(!rows.has('hidden'));
  assert(!rows.has('page-folder-doc'));
  assert.deepEqual(catalog.folder_metadata.child, { version: 'child-v', is_update: false, total_size: '120' });
});

test('unknown, changed, moved, recent and invisible items each reset the known streak', async t => {
  const root = tempRoot(t);
  const a = item('a'), b = item('b');
  const changed = item('changed'), wrongSize = item('wrong-size');
  const moved = item('moved', { parent_folder_id: 'elsewhere' });
  const recent = item('recent', { update_time: WATERMARK - 2 * DAY });
  const hidden = item('hidden'), invalid = item('invalid', { update_time: '-300' });
  const baseline = snapshot([a, b, changed, wrongSize, moved, recent, hidden, invalid]);
  baseline.records.hidden.visibility = 'not_visible';
  for (const row of [item('unknown'), { ...changed, md5_sum: 'b'.repeat(32) }, { ...wrongSize, file_size: 10 },
    { ...moved, parent_folder_id: 'root' }, recent, hidden, invalid]) {
    const output = path.join(root, row.media_id + '.json');
    const responses = [page([a, row, b], 'tail'), page([])];
    const result = await collect({ knowledgeBaseId: 'root', output, baseline, delayMs: 0,
      policy: { ...head('baseline'), min_known_streak: 2 }, post: async () => responses.shift() });
    assert.equal(result.pages, 2, row.media_id);
    assert.equal(readCatalog(output).collection_mode, 'full_scan', row.media_id);
  }
});

test('changed child totals and a missing version require full pagination', async t => {
  const output = path.join(tempRoot(t), 'catalog.json');
  const child = folder('child', 'root');
  const other = folder('other', 'root');
  const baseline = snapshot([child, other], { child: { version: 'v', total_size: 6 }, other: { total_size: 6 } });
  const responses = [page([child, other]), page([], 'more', { is_update: false, total_size: 5 }), page([]),
    page([], 'more', { is_update: false, total_size: 6 }), page([])];
  const result = await collect({ knowledgeBaseId: 'root', output, baseline, policy: head('baseline'), delayMs: 0,
    post: async () => responses.shift() });
  assert.equal(result.pages, 5);
  assert.equal(readCatalog(output).collection_mode, 'full_scan');
});

test('resuming a checkpoint restores merged entries and skips previously visited folders', async t => {
  const output = path.join(tempRoot(t), 'catalog.json');
  const a = item('a');
  const child = folder('child', 'root');
  const baseline = snapshot([a, child]);
  const options = { knowledgeBaseId: 'root', output, baseline, policy: { ...head('baseline'), min_known_streak: 1 }, delayMs: 0 };
  const incomplete = await collect({ ...options, post: async (_, body) => {
    if (body.folder_id === 'root') return page([a], 'skipped');
    throw Error('test-only upstream failure detail');
  } });
  assert.equal(incomplete.complete, false);
  assert(!JSON.stringify(incomplete).includes('test-only'));
  const resumed = await collect({ ...options, post: async (_, body) => {
    assert.equal(body.folder_id, 'child');
    return page([item('child-doc', { parent_folder_id: 'child' })]);
  } });
  assert.equal(resumed.complete, true);
  const catalog = readCatalog(output);
  assert.equal(catalog.pages, 2);
  assert.deepEqual(catalog.early_stopped_folders, ['root']);
  assert.deepEqual(catalog.knowledge_list.map(row => row.media_id), ['a', 'child', 'child-doc']);
});

test('root conditional responses with no page are retried without a version', async t => {
  const output = path.join(tempRoot(t), 'catalog.json');
  const live = item('live');
  const baseline = snapshot([live], { root: { version: 'root-v', total_size: 1 } });
  const versions = [];
  await collect({ knowledgeBaseId: 'root', output, baseline, policy: head('baseline'), delayMs: 0, post: async (_, body) => {
    versions.push(body.version);
    return body.version ? { is_update: false, total_size: 1 } : page([live]);
  } });
  assert.deepEqual(versions, ['root-v', '']);
  assert.equal(readCatalog(output).collection_mode, 'full_scan');
  assert.equal(readCatalog(output).knowledge_list[0].media_id, 'live');
});
