//! Separate, opt-in supplemental evidence on the report gateway.

use crate::config::ServerConfig;
use crate::db::PgPool;
use axum::extract::{Query, State};
use axum::http::{header, HeaderValue, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::os::unix::fs::MetadataExt;
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::OnceCell;

const INDEX_ENV: &str = "ANALYST_DB_FACT_GEOMETRY_INDEX";
const SHA_ENV: &str = "ANALYST_DB_FACT_GEOMETRY_INDEX_SHA256";

#[derive(Clone)]
struct GeometryState {
    pool: PgPool,
    config: Arc<ServerConfig>,
    settings: Option<(String, String)>,
    snapshot: Arc<OnceCell<Result<Arc<Snapshot>, ()>>>,
}

#[derive(Deserialize)]
struct FactIdentity {
    pdf_sha256: String,
    run_id: String,
    item_id: String,
}

fn lowercase_hex(value: &str, length: usize) -> bool {
    value.len() == length
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

impl FactIdentity {
    fn valid(&self) -> bool {
        lowercase_hex(&self.pdf_sha256, 64)
            && self
                .run_id
                .strip_prefix("v2-")
                .is_some_and(|id| lowercase_hex(id, 32))
            && self.item_id.len() <= 96
            && self.item_id.starts_with("v2-fact-")
            && self
                .item_id
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || byte == b'-')
    }
}

#[derive(Deserialize)]
struct FileStamp {
    path: PathBuf,
    device: u64,
    inode: u64,
    size: u64,
    mtime_ns: i64,
    ctime_ns: i64,
    sha256: Option<String>,
}

fn sha256_matches(bytes: &[u8], expected: &str) -> bool {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    expected.len() == 64
        && Sha256::digest(bytes)
            .iter()
            .zip(expected.as_bytes().chunks_exact(2))
            .all(|(&b, pair)| pair == [HEX[(b >> 4) as usize], HEX[(b & 15) as usize]])
}

impl FileStamp {
    fn current(&self) -> bool {
        let Ok(meta) = std::fs::metadata(&self.path) else {
            return false;
        };
        let mtime = i128::from(meta.mtime()) * 1_000_000_000 + i128::from(meta.mtime_nsec());
        let ctime = i128::from(meta.ctime()) * 1_000_000_000 + i128::from(meta.ctime_nsec());
        meta.is_file()
            && meta.dev() == self.device
            && meta.ino() == self.inode
            && meta.len() == self.size
            && mtime == i128::from(self.mtime_ns)
            && ctime == i128::from(self.ctime_ns)
            && self.sha256.as_ref().is_none_or(|expected| {
                std::fs::read(&self.path).is_ok_and(|bytes| sha256_matches(&bytes, expected))
            })
    }
}

#[derive(Deserialize)]
struct SnapshotEntry {
    #[serde(flatten)]
    identity: FactIdentity,
    original_claim: serde_json::Map<String, Value>,
    response: Value,
}

impl SnapshotEntry {
    fn matches_current(&self, row: &Value) -> bool {
        self.original_claim
            .iter()
            .all(|(key, value)| row.get(key) == Some(value))
    }
}

#[derive(Deserialize)]
struct SnapshotOutput {
    files: Vec<FileStamp>,
    entries: Vec<SnapshotEntry>,
}

struct Snapshot {
    files: Vec<FileStamp>,
    entries: HashMap<(String, String, String), SnapshotEntry>,
}

impl TryFrom<SnapshotOutput> for Snapshot {
    type Error = ();

    fn try_from(output: SnapshotOutput) -> Result<Self, Self::Error> {
        if output.entries.is_empty() || output.files.is_empty() {
            return Err(());
        }
        let mut entries = HashMap::new();
        for entry in output.entries {
            if !entry.identity.valid() || entry.original_claim.is_empty() {
                return Err(());
            }
            let id = &entry.identity;
            let key = (id.pdf_sha256.clone(), id.run_id.clone(), id.item_id.clone());
            if entries.insert(key, entry).is_some() {
                return Err(());
            }
        }
        Ok(Self {
            files: output.files,
            entries,
        })
    }
}

async fn load_snapshot(
    config: &ServerConfig,
    index: &str,
    expected_sha256: &str,
) -> Result<Arc<Snapshot>, ()> {
    if index.is_empty() || !lowercase_hex(expected_sha256, 64) {
        return Err(());
    }
    let mut child = tokio::process::Command::new(config.resolved_python_bin());
    child
        .current_dir(&config.project_root)
        .kill_on_drop(true)
        .args([
            "-m",
            "agent.admitted_fact_geometry_service_snapshot",
            index,
            expected_sha256,
        ]);
    let output = tokio::time::timeout(Duration::from_secs(20), child.output())
        .await
        .map_err(|_| ())?
        .map_err(|_| ())?;
    if !output.status.success() {
        return Err(());
    }
    let snapshot: SnapshotOutput = serde_json::from_slice(&output.stdout).map_err(|_| ())?;
    Ok(Arc::new(snapshot.try_into()?))
}

async fn fresh(snapshot: Arc<Snapshot>) -> bool {
    tokio::task::spawn_blocking(move || snapshot.files.iter().all(FileStamp::current))
        .await
        .unwrap_or(false)
}

fn error(status: StatusCode, label: &'static str) -> Response {
    (status, label).into_response()
}

async fn fact_geometry(
    State(state): State<GeometryState>,
    Query(identity): Query<FactIdentity>,
) -> Response {
    if !identity.valid() {
        return error(StatusCode::BAD_REQUEST, "invalid fact identity");
    }
    let Some((index, checksum)) = &state.settings else {
        return error(
            StatusCode::NOT_FOUND,
            "fact geometry supplement unavailable",
        );
    };
    let checked = state
        .snapshot
        .get_or_init(|| async {
            load_snapshot(&state.config, index, checksum)
                .await
                .inspect_err(|_| {
                    tracing::warn!("Unable to verify configured fact geometry supplements")
                })
        })
        .await;
    let Ok(snapshot) = checked else {
        return error(
            StatusCode::SERVICE_UNAVAILABLE,
            "fact geometry verification failed",
        );
    };
    let key = (identity.pdf_sha256, identity.run_id, identity.item_id);
    let Some(entry) = snapshot.entries.get(&key) else {
        return error(StatusCode::NOT_FOUND, "fact geometry supplement not found");
    };
    if !fresh(snapshot.clone()).await {
        return error(
            StatusCode::SERVICE_UNAVAILABLE,
            "fact geometry source changed",
        );
    }
    let Ok(client) = state.pool.get().await else {
        return error(
            StatusCode::SERVICE_UNAVAILABLE,
            "fact geometry lookup unavailable",
        );
    };
    let Ok(found) = client
        .query_opt(
            "SELECT to_jsonb(f) || jsonb_build_object('value', f.value::text) AS original_claim
             FROM ima_reports.digest_v2_latest_runs l
             JOIN ima_reports.digest_v2_facts f ON f.run_id = l.run_id AND f.pdf_sha256 = l.pdf_sha256
             WHERE l.pdf_sha256 = $1 AND l.run_id = $2 AND f.item_id = $3",
            &[&key.0, &key.1, &key.2],
        )
        .await
    else {
        return error(StatusCode::SERVICE_UNAVAILABLE, "fact geometry lookup unavailable");
    };
    let Some(row) = found else {
        return error(
            StatusCode::NOT_FOUND,
            "fact is not in the latest report run",
        );
    };
    let original: Value = row.get("original_claim");
    if !entry.matches_current(&original) {
        return error(StatusCode::CONFLICT, "original fact or review changed");
    }
    if !fresh(snapshot.clone()).await {
        return error(
            StatusCode::SERVICE_UNAVAILABLE,
            "fact geometry source changed",
        );
    }
    Json(entry.response.clone()).into_response()
}

pub(crate) fn router(pool: PgPool, config: Arc<ServerConfig>) -> Router {
    let index = std::env::var_os(INDEX_ENV);
    let sha = std::env::var_os(SHA_ENV);
    let settings = if index.is_none() && sha.is_none() {
        None
    } else {
        Some((
            index
                .and_then(|path| path.into_string().ok())
                .unwrap_or_default(),
            sha.and_then(|hash| hash.into_string().ok())
                .unwrap_or_default(),
        ))
    };
    Router::new()
        .route("/api/report-fact-geometry", get(fact_geometry))
        .with_state(GeometryState {
            pool,
            config,
            settings,
            snapshot: Arc::new(OnceCell::new()),
        })
        .layer(axum::middleware::map_response(
            |mut response: Response| async move {
                response
                    .headers_mut()
                    .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
                response
            },
        ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn same_length_edit_and_replacement_invalidate_file_stamp() {
        let dir = tempfile::tempdir().expect("local temporary directory");
        let path = dir.path().join("sidecar.json");
        std::fs::write(&path, "original").unwrap();
        let meta = std::fs::metadata(&path).unwrap();
        let stamp = FileStamp {
            path: path.clone(),
            device: meta.dev(),
            inode: meta.ino(),
            size: meta.len(),
            mtime_ns: meta.mtime() * 1_000_000_000 + meta.mtime_nsec(),
            ctime_ns: meta.ctime() * 1_000_000_000 + meta.ctime_nsec(),
            sha256: Some("0682c5f2076f099c34cfdd15a9e063849ed437a49677e6fcc5b4198c76575be5".into()),
        };
        assert!(stamp.current());
        std::fs::write(&path, "tampered").unwrap();
        assert!(!stamp.current());
        let replacement = dir.path().join("replacement");
        std::fs::write(&replacement, "original").unwrap();
        std::fs::rename(replacement, &path).unwrap();
        assert!(!stamp.current());
    }

    #[test]
    fn exact_fact_and_review_must_still_match() {
        let entry: SnapshotEntry = serde_json::from_value(json!({
            "pdf_sha256": "1".repeat(64),
            "run_id": format!("v2-{}", "e".repeat(32)),
            "item_id": "v2-fact-1-58818bf6",
            "original_claim": {"value": "3002", "review_status": "verified", "evidence": {"bboxes": []}},
            "response": {}
        }))
        .unwrap();
        assert!(entry.identity.valid());
        assert!(entry.matches_current(&json!({
            "value": "3002", "review_status": "verified", "evidence": {"bboxes": []}, "ignored": null
        })));
        assert!(!entry.matches_current(&json!({
            "value": "3002", "review_status": "code_validated", "evidence": {"bboxes": []}
        })));
        assert!(!entry.matches_current(&json!({
            "value": "3002", "review_status": "verified", "evidence": {"bboxes": [[0,0,1,1]]}
        })));
    }
}
