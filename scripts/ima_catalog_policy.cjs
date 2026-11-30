'use strict';
const fs = require('fs');
const path = require('path');
const { createHash } = require('crypto');

const DAY_MS = 24 * 3600 * 1000;

function snapshotPath(root, digest) {
  return typeof digest === 'string' && /^[a-f0-9]{64}$/.test(digest)
    ? path.join(root, 'data/ima_catalog_index/versions', digest + '.json') : null;
}

function loadBaseline(root, policyPlan) {
  const digest = policyPlan?.baseline_sha256;
  const filename = snapshotPath(root, digest);
  if (!filename) return null;
  try {
    const bytes = fs.readFileSync(filename);
    if (createHash('sha256').update(bytes).digest('hex') !== digest) return null;
    return JSON.parse(bytes);
  } catch {
    return null;
  }
}

function plan({ root, requestedMode = 'incremental' }) {
  if (!['incremental', 'full'].includes(requestedMode)) throw Error('Unsupported refresh mode');
  let pointer = null;
  try {
    pointer = JSON.parse(fs.readFileSync(path.join(root, 'data/ima_catalog_index/latest.json'), 'utf8'));
  } catch {}
  const observed = pointer?.summary?.metadata_time_fields_observed || [];
  const watermark = pointer?.summary?.watermark_max_update_time_ms;
  const baselineTime = Date.parse(pointer?.baseline_at);
  const filename = snapshotPath(root, pointer?.sha256);
  const result = {
    requested_mode: requestedMode,
    effective_mode: requestedMode === 'full' ? 'full_calibration' : pointer ? 'incremental_conservative' : 'full_bootstrap',
    local_index_available: !!pointer,
    index_baseline_at: pointer?.baseline_at || null,
    sort_type: 9,
    sort_semantics: 'official UpdateTsDescSortType; see data/ima_sync/index_research.json',
    early_stop_enabled: false,
    scan_uncertain_folders_completely: true,
    timestamp_fields_observed: observed,
    lookback_days: 2,
    reason: 'A verified local watermark and reconciliation date are required for bounded traversal',
    directory_requests_saved_guaranteed: 0,
    coverage: 'All currently visible folders are traversed',
    manual_full_calibration_available: true,
  };
  if (requestedMode !== 'incremental' || pointer?.summary?.early_stop_ready !== true ||
      !Number.isFinite(watermark) || !Number.isFinite(baselineTime) || !filename ||
      !loadBaseline(root, { baseline_sha256: pointer.sha256 })) return result;
  if (Date.now() - baselineTime > 7 * DAY_MS) {
    return { ...result, effective_mode: 'full_periodic_reconcile', reason: 'Full reconciliation is more than seven days old' };
  }
  return {
    ...result,
    effective_mode: 'incremental_head',
    early_stop_enabled: true,
    watermark_ms: watermark,
    lookback_ms: 2 * DAY_MS,
    min_known_streak: 100,
    baseline_sha256: pointer.sha256,
    reason: 'A recent baseline has sufficient document update timestamps',
    coverage: 'Live pages merged with visible baseline entries in skipped directory tails',
  };
}

module.exports = { plan, loadBaseline };
