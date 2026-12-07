use crate::config::ServerConfig;
use crate::pb::v1::GetNhciBacktestResponse;
use chrono::Utc;
use std::collections::HashMap;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::process::Command;
use tokio::io::AsyncWriteExt;
use tokio::sync::{RwLock, Semaphore};
use tonic::Status;

struct CachedNhci {
    computed_at: String,
    payload_json: String,
    fetched_at: Instant,
}

pub struct PythonHelperBridge {
    project_root: PathBuf,
    python_bin: PathBuf,
    helper_script: PathBuf,
    render_sem: Arc<Semaphore>,
    nhci_cache: Arc<RwLock<HashMap<i32, CachedNhci>>>,
    member_query_sem: Semaphore,
    member_query_pg: [(String, String); 4],
}

impl PythonHelperBridge {
    pub fn new(cfg: &ServerConfig) -> Self {
        Self {
            project_root: cfg.project_root.clone(),
            python_bin: cfg.resolved_python_bin(),
            helper_script: cfg.project_root.join("scripts/analyst_db_media_helper.py"),
            render_sem: Arc::new(Semaphore::new(6)),
            nhci_cache: Arc::new(RwLock::new(HashMap::new())),
            member_query_sem: Semaphore::new(4),
            member_query_pg: [
                ("PGHOST".into(), cfg.pg_socket_dir.clone()),
                ("PGPORT".into(), cfg.pg_port.to_string()),
                ("PGDATABASE".into(), cfg.pg_dbname.clone()),
                ("PGUSER".into(), cfg.pg_user.clone()),
            ],
        }
    }

    pub async fn day_members(
        &self,
        product: &str,
        date: &str,
        shas: &[String],
        admitted_only: bool,
    ) -> Result<Vec<(String, String)>, Status> {
        let request = serde_json::to_vec(&serde_json::json!({
            "shas": shas,
            "admitted_only": admitted_only,
        }))
        .map_err(|e| Status::internal(format!("day member request: {e}")))?;
        tokio::time::timeout(Duration::from_secs(10), async {
            let _permit = self.member_query_sem.acquire().await
                .map_err(|e| Status::internal(format!("day member semaphore: {e}")))?;
            let mut child = Command::new(&self.python_bin)
                .arg(&self.helper_script)
                .args(["day-members", &format!("--product={product}"), &format!("--date={date}")])
                .env_remove("PGSERVICE")
                .env_remove("PGHOSTADDR")
                .envs(self.member_query_pg.iter().map(|(key, value)| (key, value)))
                .env("TMPDIR", self.project_root.join("tmp"))
                .env("PIP_CACHE_DIR", self.project_root.join(".cache/pip"))
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped())
                .kill_on_drop(true)
                .spawn()
                .map_err(|e| Status::internal(format!("spawn day member helper: {e}")))?;
            child.stdin.take().ok_or_else(|| Status::internal("missing day member stdin"))?
                .write_all(&request).await
                .map_err(|e| Status::internal(format!("write day member request: {e}")))?;
            let output = child.wait_with_output().await
                .map_err(|e| Status::internal(format!("day member helper: {e}")))?;
            if !output.status.success() {
                return Err(Status::internal("day member helper failed"));
            }
            serde_json::from_slice(&output.stdout)
                .map_err(|e| Status::internal(format!("decode day members: {e}")))
        })
        .await
        .map_err(|_| Status::deadline_exceeded("day member lookup timed out"))?
    }

    pub async fn render_page_png(
        &self,
        sha: &str,
        pdf_path: &str,
        page: i32,
        dpi: i32,
    ) -> Result<Vec<u8>, String> {
        let clamped_dpi = dpi.clamp(72, 240);
        let clamped_page = page.max(1);
        let cache_file = self
            .project_root
            .join("tmp/web_pages")
            .join(format!("{sha}_p{clamped_page}_d{clamped_dpi}.png"));
        if cache_file.is_file() {
            if let Ok(bytes) = tokio::fs::read(&cache_file).await {
                return Ok(bytes);
            }
        }

        let _permit = self
            .render_sem
            .acquire()
            .await
            .map_err(|e| format!("render semaphore: {e}"))?;

        let output = Command::new(&self.python_bin)
            .arg(&self.helper_script)
            .arg("render-page")
            .arg("--sha")
            .arg(sha)
            .arg("--pdf-path")
            .arg(pdf_path)
            .arg("--page")
            .arg(clamped_page.to_string())
            .arg("--dpi")
            .arg(clamped_dpi.to_string())
            .env("TMPDIR", self.project_root.join("tmp"))
            .output()
            .await
            .map_err(|e| format!("spawn render-page helper: {e}"))?;

        if !output.status.success() {
            let err = String::from_utf8_lossy(&output.stderr);
            return Err(format!("render-page failed: {}", err.trim()));
        }
        let path_str = String::from_utf8_lossy(&output.stdout).trim().to_string();
        tokio::fs::read(&path_str)
            .await
            .map_err(|e| format!("read rendered page {path_str}: {e}"))
    }

    #[allow(clippy::too_many_arguments)]
    pub async fn render_crop_png(
        &self,
        sha: &str,
        pdf_path: &str,
        page: i32,
        x0: f32,
        y0: f32,
        x1: f32,
        y1: f32,
        dpi: i32,
    ) -> Result<Vec<u8>, String> {
        let _permit = self
            .render_sem
            .acquire()
            .await
            .map_err(|e| format!("render semaphore: {e}"))?;

        let output = Command::new(&self.python_bin)
            .arg(&self.helper_script)
            .arg("render-crop")
            .arg("--sha")
            .arg(sha)
            .arg("--pdf-path")
            .arg(pdf_path)
            .arg("--page")
            .arg(page.max(1).to_string())
            .arg("--x0")
            .arg(format!("{x0:.5}"))
            .arg("--y0")
            .arg(format!("{y0:.5}"))
            .arg("--x1")
            .arg(format!("{x1:.5}"))
            .arg("--y1")
            .arg(format!("{y1:.5}"))
            .arg("--dpi")
            .arg(dpi.clamp(96, 260).to_string())
            .env("TMPDIR", self.project_root.join("tmp"))
            .output()
            .await
            .map_err(|e| format!("spawn render-crop helper: {e}"))?;

        if !output.status.success() {
            let err = String::from_utf8_lossy(&output.stderr);
            return Err(format!("render-crop failed: {}", err.trim()));
        }
        let path_str = String::from_utf8_lossy(&output.stdout).trim().to_string();
        tokio::fs::read(&path_str)
            .await
            .map_err(|e| format!("read rendered crop {path_str}: {e}"))
    }

    pub async fn compute_nhci_backtest(
        &self,
        window_days: i32,
    ) -> Result<GetNhciBacktestResponse, Status> {
        let w = if window_days == 0 { 20 } else { window_days };
        if !(5..=60).contains(&w) {
            return Err(Status::invalid_argument("window_days must be in [5, 60]"));
        }

        // 5-minute in-memory cache per window_days
        {
            let guard = self.nhci_cache.read().await;
            if let Some(hit) = guard.get(&w) {
                if hit.fetched_at.elapsed() < Duration::from_secs(300) {
                    return Ok(GetNhciBacktestResponse {
                        window_days: w,
                        computed_at: hit.computed_at.clone(),
                        payload_json: hit.payload_json.clone(),
                    });
                }
            }
        }

        let _permit = self
            .render_sem
            .acquire()
            .await
            .map_err(|e| Status::internal(format!("nhci sem: {e}")))?;

        let output = Command::new(&self.python_bin)
            .arg(&self.helper_script)
            .arg("nhci")
            .arg("--window")
            .arg(w.to_string())
            .env("TMPDIR", self.project_root.join("tmp"))
            .env(
                "PGSERVICEFILE",
                self.project_root.join("postgresql/pg_service.conf"),
            )
            .env("PGSERVICE", "ima_reports")
            .output()
            .await
            .map_err(|e| Status::internal(format!("spawn nhci helper: {e}")))?;

        if !output.status.success() {
            let err = String::from_utf8_lossy(&output.stderr);
            return Err(Status::internal(format!("nhci backtest failed: {}", err.trim())));
        }

        let payload_json = String::from_utf8(output.stdout)
            .map_err(|e| Status::internal(format!("nhci utf8: {e}")))?;
        let computed_at = Utc::now().to_rfc3339();

        {
            let mut guard = self.nhci_cache.write().await;
            guard.insert(
                w,
                CachedNhci {
                    computed_at: computed_at.clone(),
                    payload_json: payload_json.clone(),
                    fetched_at: Instant::now(),
                },
            );
        }

        Ok(GetNhciBacktestResponse {
            window_days: w,
            computed_at,
            payload_json,
        })
    }
}
