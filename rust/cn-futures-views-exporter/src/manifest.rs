use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::Write;
use std::path::Path;

use anyhow::{Context, Result};
use chrono::{DateTime, Utc};
use serde::{Deserialize, Serialize};

use crate::schema::{
    ANALYSTS_CATALOG_REL_PATH, CATALOG_REL_PATH, DATASET_NAME, MANIFEST_REL_PATH, SCHEMA_NAME,
};
use crate::sync::fetch_remote_manifest_bytes;

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct Watermarks {
    pub wm_pds: Option<DateTime<Utc>>,
    pub wm_runs: Option<DateTime<Utc>>,
    pub wm_ident: Option<DateTime<Utc>>,
    pub wm_hv4: Option<DateTime<Utc>>,
    /// Global count+XOR hash over `digest_v2_usage_v1` for fast no-op short-circuit.
    #[serde(default)]
    pub usage_global_fp: Option<String>,
    /// Per-`dt` count+XOR hash over `digest_v2_usage_v1` (sorted by `dt`).
    #[serde(default)]
    pub usage_dt_fingerprints: BTreeMap<String, String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct PartitionEntry {
    pub product_code: String,
    pub dt: String,
    /// Relative path from dataset root, e.g. `subjective_views/product=rb/dt=2026-12-08/part-000.parquet`.
    pub rel_path: String,
    pub row_count: u64,
    pub byte_size: u64,
    pub sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct CatalogEntry {
    pub rel_path: String,
    pub row_count: u64,
    pub byte_size: u64,
    pub sha256: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct DeletedPartition {
    pub product_code: String,
    pub dt: String,
    pub rel_path: String,
    pub deleted_at: DateTime<Utc>,
    pub reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Manifest {
    pub dataset_name: String,
    #[serde(alias = "schema_version", default = "default_schema_name")]
    pub schema: String,
    pub export_run_id: String,
    pub generated_at: DateTime<Utc>,
    pub watermark_run_updated_at: Option<DateTime<Utc>>,
    pub watermarks: Watermarks,
    pub total_rows: u64,
    pub partition_count: usize,
    pub catalog: Option<CatalogEntry>,
    #[serde(default)]
    pub analysts_catalog: Option<CatalogEntry>,
    pub partitions: Vec<PartitionEntry>,
    #[serde(default)]
    pub deleted_partitions: Vec<DeletedPartition>,
}

fn default_schema_name() -> String {
    SCHEMA_NAME.to_owned()
}

impl Manifest {
    pub fn empty(run_id: String) -> Self {
        Self {
            dataset_name: DATASET_NAME.to_owned(),
            schema: SCHEMA_NAME.to_owned(),
            export_run_id: run_id,
            generated_at: Utc::now(),
            watermark_run_updated_at: None,
            watermarks: Watermarks::default(),
            total_rows: 0,
            partition_count: 0,
            catalog: None,
            analysts_catalog: None,
            partitions: Vec::new(),
            deleted_partitions: Vec::new(),
        }
    }

    pub fn load_if_exists(staging_dir: &Path) -> Result<Option<Self>> {
        let path = staging_dir.join(MANIFEST_REL_PATH);
        if !path.exists() {
            return Ok(None);
        }
        let data = fs::read_to_string(&path)
            .with_context(|| format!("failed to read manifest at {}", path.display()))?;
        let manifest: Self = serde_json::from_str(&data)
            .with_context(|| format!("failed to parse manifest JSON at {}", path.display()))?;
        Ok(Some(manifest))
    }

    pub fn from_json_bytes(bytes: &[u8], source_label: &str) -> Result<Self> {
        serde_json::from_slice(bytes)
            .with_context(|| format!("failed to parse manifest JSON from {source_label}"))
    }

    /// Fetch and parse `_manifest.json` directly from `host:remote_root/_manifest.json` over SSH.
    /// Returns `Ok(None)` if the remote manifest does not exist yet (cold start).
    pub fn load_from_remote_if_exists(host: &str, remote_root: &str) -> Result<Option<Self>> {
        let Some(bytes) = fetch_remote_manifest_bytes(host, remote_root)? else {
            return Ok(None);
        };
        let label = format!("{host}:{remote_root}/{MANIFEST_REL_PATH}");
        let manifest = Self::from_json_bytes(&bytes, &label)?;
        Ok(Some(manifest))
    }

    /// Return all `product_code`s currently recorded for a given `dt`.
    pub fn products_for_dt(&self, dt: &str) -> BTreeSet<String> {
        self.partitions
            .iter()
            .filter(|p| p.dt == dt)
            .map(|p| p.product_code.clone())
            .collect()
    }

    /// Merge newly built partitions for `rebuilt_dts` into this manifest,
    /// returning the list of partitions that vanished (became empty) for those `dt`s.
    pub fn apply_rebuilt_dts(
        &mut self,
        rebuilt_dts: &BTreeSet<String>,
        new_partitions: Vec<PartitionEntry>,
        catalog: CatalogEntry,
        analysts_catalog: CatalogEntry,
        watermarks: Watermarks,
        run_id: String,
    ) -> Vec<DeletedPartition> {
        let now = Utc::now();

        let mut new_by_key: BTreeMap<(String, String), PartitionEntry> = BTreeMap::new();
        for p in new_partitions {
            new_by_key.insert((p.product_code.clone(), p.dt.clone()), p);
        }

        let mut newly_deleted = Vec::new();
        let mut retained = Vec::with_capacity(self.partitions.len() + new_by_key.len());

        for old in std::mem::take(&mut self.partitions) {
            if rebuilt_dts.contains(&old.dt) {
                let key = (old.product_code.clone(), old.dt.clone());
                if !new_by_key.contains_key(&key) {
                    newly_deleted.push(DeletedPartition {
                        product_code: old.product_code,
                        dt: old.dt,
                        rel_path: old.rel_path,
                        deleted_at: now,
                        reason: "empty_after_rebuild".to_owned(),
                    });
                }
            } else {
                retained.push(old);
            }
        }

        retained.extend(new_by_key.into_values());
        retained.sort_by(|a, b| {
            a.product_code
                .cmp(&b.product_code)
                .then_with(|| a.dt.cmp(&b.dt))
        });

        let total_rows: u64 = retained.iter().map(|p| p.row_count).sum();
        let partition_count = retained.len();

        // Keep most recent 5,000 deletion tombstones so manifest stays bounded.
        self.deleted_partitions.extend(newly_deleted.iter().cloned());
        if self.deleted_partitions.len() > 5_000 {
            let drain_count = self.deleted_partitions.len() - 5_000;
            self.deleted_partitions.drain(0..drain_count);
        }

        self.dataset_name = DATASET_NAME.to_owned();
        self.schema = SCHEMA_NAME.to_owned();
        self.export_run_id = run_id;
        self.generated_at = now;
        self.watermark_run_updated_at = watermarks.wm_runs;
        self.watermarks = watermarks;
        self.total_rows = total_rows;
        self.partition_count = partition_count;
        self.catalog = Some(catalog);
        self.analysts_catalog = Some(analysts_catalog);
        self.partitions = retained;

        newly_deleted
    }

    /// Atomically write `_manifest.json` via `_manifest.json.tmp` + sync + rename.
    pub fn write_atomic(&self, staging_dir: &Path) -> Result<()> {
        fs::create_dir_all(staging_dir)
            .with_context(|| format!("failed to create staging dir {}", staging_dir.display()))?;
        let final_path = staging_dir.join(MANIFEST_REL_PATH);
        let tmp_path = staging_dir.join(format!("{MANIFEST_REL_PATH}.tmp"));
        let json = serde_json::to_vec_pretty(self).context("failed to serialize manifest")?;
        {
            let mut f = File::create(&tmp_path)
                .with_context(|| format!("failed to create {}", tmp_path.display()))?;
            f.write_all(&json)?;
            f.write_all(b"\n")?;
            f.sync_all()?;
        }
        fs::rename(&tmp_path, &final_path).with_context(|| {
            format!(
                "failed to atomically rename {} -> {}",
                tmp_path.display(),
                final_path.display()
            )
        })?;
        Ok(())
    }

    pub fn catalog_rel_path(&self) -> &str {
        self.catalog
            .as_ref()
            .map(|c| c.rel_path.as_str())
            .unwrap_or(CATALOG_REL_PATH)
    }

    pub fn analysts_catalog_rel_path(&self) -> &str {
        self.analysts_catalog
            .as_ref()
            .map(|c| c.rel_path.as_str())
            .unwrap_or(ANALYSTS_CATALOG_REL_PATH)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn manifest_apply_rebuilt_dts_tracks_deletions_and_sorts() {
        let mut m = Manifest::empty("run-1".to_owned());
        let cat = CatalogEntry {
            rel_path: CATALOG_REL_PATH.to_owned(),
            row_count: 83,
            byte_size: 1024,
            sha256: "abc".to_owned(),
        };
        let acat = CatalogEntry {
            rel_path: ANALYSTS_CATALOG_REL_PATH.to_owned(),
            row_count: 1500,
            byte_size: 4096,
            sha256: "def".to_owned(),
        };
        let mut dts1 = BTreeSet::new();
        dts1.insert("2026-12-08".to_owned());
        dts1.insert("2026-12-07".to_owned());
        let del1 = m.apply_rebuilt_dts(
            &dts1,
            vec![
                PartitionEntry {
                    product_code: "rb".to_owned(),
                    dt: "2026-12-08".to_owned(),
                    rel_path: "subjective_views/product=rb/dt=2026-12-08/part-000.parquet".to_owned(),
                    row_count: 10,
                    byte_size: 500,
                    sha256: "h1".to_owned(),
                },
                PartitionEntry {
                    product_code: "cu".to_owned(),
                    dt: "2026-12-08".to_owned(),
                    rel_path: "subjective_views/product=cu/dt=2026-12-08/part-000.parquet".to_owned(),
                    row_count: 5,
                    byte_size: 300,
                    sha256: "h2".to_owned(),
                },
                PartitionEntry {
                    product_code: "rb".to_owned(),
                    dt: "2026-12-07".to_owned(),
                    rel_path: "subjective_views/product=rb/dt=2026-12-07/part-000.parquet".to_owned(),
                    row_count: 7,
                    byte_size: 400,
                    sha256: "h3".to_owned(),
                },
            ],
            cat.clone(),
            acat.clone(),
            Watermarks::default(),
            "run-1".to_owned(),
        );
        assert!(del1.is_empty());
        assert_eq!(m.total_rows, 22);
        assert_eq!(m.partition_count, 3);
        assert_eq!(m.partitions[0].product_code, "cu");

        // Rebuild 2026-12-08 where `cu` vanished, `rb` updated, `2026-12-07` untouched
        let mut dts2 = BTreeSet::new();
        dts2.insert("2026-12-08".to_owned());
        let del2 = m.apply_rebuilt_dts(
            &dts2,
            vec![PartitionEntry {
                product_code: "rb".to_owned(),
                dt: "2026-12-08".to_owned(),
                rel_path: "subjective_views/product=rb/dt=2026-12-08/part-000.parquet".to_owned(),
                row_count: 12,
                byte_size: 600,
                sha256: "h1b".to_owned(),
            }],
            cat,
            acat,
            Watermarks::default(),
            "run-2".to_owned(),
        );
        assert_eq!(del2.len(), 1);
        assert_eq!(del2[0].product_code, "cu");
        assert_eq!(del2[0].dt, "2026-12-08");
        assert_eq!(m.total_rows, 19);
        assert_eq!(m.partition_count, 2);
        assert_eq!(m.deleted_partitions.len(), 1);

        let dir = tempdir().unwrap();
        m.write_atomic(dir.path()).unwrap();
        let loaded = Manifest::load_if_exists(dir.path()).unwrap().unwrap();
        assert_eq!(loaded.total_rows, 19);
        assert_eq!(loaded.export_run_id, "run-2");

        // Verify from_json_bytes roundtrip & invalid JSON rejection (remote manifest parsing path)
        let bytes = serde_json::to_vec(&loaded).unwrap();
        let parsed = Manifest::from_json_bytes(&bytes, "agent_dev:/remote/_manifest.json").unwrap();
        assert_eq!(parsed.total_rows, 19);
        assert_eq!(parsed.partition_count, 2);
        assert!(Manifest::from_json_bytes(b"{not-json", "agent_dev:/remote/_manifest.json").is_err());
    }
}
