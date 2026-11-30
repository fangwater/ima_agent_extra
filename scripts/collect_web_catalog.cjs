// Uses the user's already authenticated, normal ima website session.
const fs = require('fs');
const path = require('path');
const { randomUUID } = require('crypto');
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const PAGE_SIZE = 50;
const TMP = path.join(__dirname, '..', 'tmp');
const TIME_FIELDS = ['update_time', 'create_time', 'last_modify_time', 'last_open_time', 'is_top',
  'updateTime', 'createTime', 'lastModifyTime', 'lastOpenTime', 'isTop'];

function scalar(value, length) {
  return typeof value === 'boolean' || Number.isFinite(value) ||
    typeof value === 'string' && value.length <= length && !/https?:/i.test(value);
}

function safeText(value) {
  return typeof value === 'string' ? value.replace(/https?:\/\/\S*\?\S*/gi, '[链接已隐藏]') : '';
}

function catalogItem(item, fallbackParent) {
  if (typeof item.media_id !== 'string' || !item.media_id || /https?:/i.test(item.media_id)) {
    throw Error('Invalid media identity');
  }
  return {
    media_id: item.media_id, title: safeText(item.title),
    media_type: Number.isInteger(item.media_type) ? item.media_type : undefined,
    parent_folder_id: scalar(item.parent_folder_id, 256) && item.parent_folder_id || fallbackParent,
    file_size: scalar(item.file_size, 80) ? item.file_size : undefined,
    md5_sum: scalar(item.md5_sum, 80) ? item.md5_sum : undefined, introduction: safeText(item.introduction),
    ...Object.fromEntries(TIME_FIELDS.filter(key => scalar(item[key], 80)).map(key => [key, item[key]])),
  };
}

function toMs(value) {
  const n = typeof value === 'string' && /^[0-9]+$/.test(value) ? Number(value) : value;
  return Number.isFinite(n) && n > 0 ? n < 1e11 ? n * 1000 : n : 0;
}

function writeJsonAtomic(output, json) {
  const temporary = path.join(TMP, 'catalog-' + randomUUID() + '.tmp');
  try {
    fs.writeFileSync(temporary, json, { mode: 0o600, flag: 'wx' });
    fs.renameSync(temporary, output);
  } finally {
    fs.rmSync(temporary, { force: true });
  }
}

module.exports = async function collect({
  post, knowledgeBaseId, output, delayMs = 450, policy = null, baseline = null, onProgress = () => {},
}) {
  const journal = output + '.pages.jsonl';
  const stateFile = output + '.state.json';
  const records = new Map();
  const policyKey = policy?.early_stop_enabled && baseline?.records ? JSON.stringify([
    policy.baseline_sha256, policy.watermark_ms, policy.lookback_ms, policy.min_known_streak,
  ]) : null;
  let state = {
    pages: 0, queue: [{ id: knowledgeBaseId, cursor: '', seen: [] }], visited: [],
    complete: false, policy_key: policyKey,
  };
  if (fs.existsSync(stateFile)) {
    state = JSON.parse(fs.readFileSync(stateFile, 'utf8'));
    const lines = fs.existsSync(journal) ? fs.readFileSync(journal, 'utf8').split('\n').filter(Boolean) : [];
    if (lines.length < state.pages) throw Error('Missing committed catalog pages');
    for (const line of lines.slice(0, state.pages)) {
      for (const item of JSON.parse(line).items) records.set(item.media_id, item);
    }
    if (lines.length > state.pages) {
      fs.writeFileSync(journal, lines.slice(0, state.pages).map(line => line + '\n').join(''));
    }
  } else if (fs.existsSync(journal)) {
    // An interrupted first page may have reached the journal before its checkpoint.
    fs.truncateSync(journal, 0);
  }
  const saveState = () => {
    writeJsonAtomic(stateFile, JSON.stringify({ ...state, entries: records.size, updated_at: new Date().toISOString() }));
  };
  const earlyStop = policyKey !== null && policyKey === state.policy_key;
  if (!earlyStop) state.policy_key = null;
  const byFolder = new Map();
  if (earlyStop) {
    for (const record of Object.values(baseline.records)) {
      if (record.visibility !== 'visible' || !record.metadata) continue;
      const item = catalogItem({ ...record.metadata, introduction: record.introduction ?? record.metadata.introduction });
      const parent = item.parent_folder_id || knowledgeBaseId;
      if (!byFolder.has(parent)) byFolder.set(parent, []);
      byFolder.get(parent).push(item);
    }
  }
  const visited = new Set(state.visited);
  const queued = new Set(state.queue.map(folder => folder.id));
  const earlyStoppedFolders = state.early_stopped_folders ??= [];
  const skippedUnchangedFolders = state.skipped_unchanged_folders ??= [];
  state.pages_saved_estimate ??= 0;
  state.folder_metadata = Object.assign(Object.create(null), state.folder_metadata);

  try {
    while (state.queue.length) {
      const folder = state.queue[0];
      const first = folder.cursor === '';
      const baselineMeta = earlyStop && Object.hasOwn(baseline.folders || {}, folder.id)
        ? baseline.folders[folder.id].folder_metadata : null;
      const version = first && baselineMeta?.version || '';
      const endpoint = '/cgi-bin/knowledge_tab_reader/get_knowledge_list';
      const request = {
        knowledge_base_id: knowledgeBaseId, folder_id: folder.id, cursor: folder.cursor,
        limit: PAGE_SIZE, sort_type: 9, need_default_cover: false, version,
      };
      let data = await post(endpoint, request);
      const validPage = value => Array.isArray(value.knowledge_list) && typeof value.is_end === 'boolean';
      let total = data.total_size ?? data.totalSize;
      const unchanged = earlyStop && first && folder.id !== knowledgeBaseId && version &&
        (data.is_update === false || data.isUpdate === false) &&
        String(total ?? '') === String(baselineMeta.total_size ?? '');
      if (!unchanged && version && (data.is_update === false || data.isUpdate === false) &&
          (!validPage(data) || data.is_end && !data.knowledge_list.length)) {
        // A conditional response can omit the page. Traversal still requires the actual first page.
        await delay(delayMs);
        data = await post(endpoint, { ...request, version: '' });
        total = data.total_size ?? data.totalSize;
      }
      if (!unchanged && !validPage(data)) throw Error('Missing catalog or pagination fields');
      const fallbackParent = folder.id === knowledgeBaseId ? undefined : folder.id;
      const liveItems = unchanged ? [] : data.knowledge_list.map(item => catalogItem(item, fallbackParent));
      if (earlyStop && !unchanged) {
        folder.knownStreak ||= 0;
        const cutoff = policy.watermark_ms - (policy.lookback_ms || 48 * 3600 * 1000);
        for (const item of liveItems) {
          if (item.media_type === 99 || item.is_top === true || item.isTop === true) continue;
          const prior = Object.hasOwn(baseline.records, item.media_id) ? baseline.records[item.media_id] : null;
          const old = prior?.metadata;
          const ts = toMs(item.update_time ?? item.updateTime);
          const known = prior?.visibility === 'visible' && old &&
            (old.parent_folder_id || knowledgeBaseId) === folder.id &&
            (!item.md5_sum || item.md5_sum === old.md5_sum) &&
            item.file_size === old.file_size && ts > 0 && ts < cutoff;
          folder.knownStreak = known ? folder.knownStreak + 1 : 0;
        }
      }
      const earlyStopped = earlyStop && !unchanged && !data.is_end &&
        folder.knownStreak >= (policy.min_known_streak || 100);
      const finished = unchanged || earlyStopped || data.is_end;
      if (!finished && (typeof data.next_cursor !== 'string' || !data.next_cursor || /https?:/i.test(data.next_cursor) ||
          data.next_cursor === folder.cursor || folder.seen.includes(data.next_cursor))) {
        throw Error('Missing or repeated cursor');
      }
      const items = [...liveItems];
      if (unchanged || earlyStopped) {
        const liveIds = new Set(liveItems.map(item => item.media_id));
        const reused = (byFolder.get(folder.id) || []).filter(item => !records.has(item.media_id) && !liveIds.has(item.media_id));
        items.push(...reused);
        const saved = Math.ceil(reused.length / PAGE_SIZE) - Number(unchanged);
        state.pages_saved_estimate += Math.max(earlyStopped ? 1 : 0, saved);
        (unchanged ? skippedUnchangedFolders : earlyStoppedFolders).push(folder.id);
      }
      const metadata = { ...(state.folder_metadata[folder.id] || {}) };
      const fields = { version: data.version ?? (unchanged ? version : undefined),
        is_update: data.is_update ?? data.isUpdate, total_size: total };
      for (const [key, value] of Object.entries(fields)) {
        if (scalar(value, 256) && (typeof value !== 'number' || Number.isInteger(value))) {
          if (key !== 'version' || first || !metadata.version) metadata[key] = value;
        }
      }
      fs.appendFileSync(journal, JSON.stringify({ folder: folder.id, cursor: folder.cursor, items, metadata }) + '\n');
      for (const item of items) {
        records.set(item.media_id, item);
        if (item.media_type === 99 && !visited.has(item.media_id) && !queued.has(item.media_id)) {
          queued.add(item.media_id);
          state.queue.push({ id: item.media_id, label: item.title.replace(/https?:\/\/\S+/g, '[链接已隐藏]').slice(0, 220), cursor: '', seen: [] });
        }
      }
      state.folder_metadata[folder.id] = metadata;
      state.pages++;
      if (finished) {
        visited.add(folder.id);
        queued.delete(folder.id);
        state.queue.shift();
      } else {
        folder.seen.push(folder.cursor);
        folder.cursor = data.next_cursor;
      }
      state.visited = [...visited];
      saveState();
      onProgress({ pages: state.pages, entries: records.size, remaining_folders: state.queue.length,
        folders_completed: state.visited.length, folders_discovered: state.visited.length + state.queue.length,
        current_folder: folder.label || '智汇研（根目录）' });
      if (state.queue.length) await delay(delayMs);
    }
    state.complete = true;
    saveState();
    const result = {
      complete: true, recursive: true, knowledge_base_id: knowledgeBaseId, pages: state.pages,
      collected_at: new Date().toISOString(), knowledge_list: [...records.values()], folder_metadata: state.folder_metadata,
      collection_mode: earlyStoppedFolders.length || skippedUnchangedFolders.length ? 'incremental_merged' : 'full_scan',
      early_stopped_folders: earlyStoppedFolders, skipped_unchanged_folders: skippedUnchangedFolders,
      pages_saved_estimate: state.pages_saved_estimate,
    };
    writeJsonAtomic(output, JSON.stringify(result, null, 2));
    return { complete: true, entries: records.size, pages: state.pages,
      collection_mode: result.collection_mode, pages_saved_estimate: result.pages_saved_estimate };
  } catch {
    return { complete: false, entries: records.size, pages: state.pages, error: 'Catalog traversal did not complete' };
  }
};
