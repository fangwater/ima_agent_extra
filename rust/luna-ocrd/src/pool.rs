//! Shared-weight multi-threaded ONNXRuntime OCR session pool & runtime metrics.
//!
//! Architecture:
//! - All Det, Cls, and Rec sessions share `PrepackedWeights` containers so model weights
//!   are stored once in memory.
//! - Det sessions are bounded to `det_workers` (e.g. min(workers, 8)) with higher intra-op
//!   threads and released immediately after Det completes, bounding peak Det activation RAM
//!   while feeding up to 32–64 concurrent Cls+Rec workers.
//! - ORT CPU memory arenas are enabled to eliminate multi-threaded `mmap`/`munmap` TLB
//!   shootdown storms on high-core-count Linux hosts.

use std::path::Path;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Instant;

#[cfg(feature = "cuda")]
use ort::ep::{cuda::ConvAlgorithmSearch, ArenaExtendStrategy, CUDA};
use ort::ep::CPU;
use ort::session::builder::{GraphOptimizationLevel, PrepackedWeights};
use ort::session::Session;
use serde::Serialize;
use tokio::sync::Semaphore;
use tracing::info;

use crate::config::DaemonConfig;
use crate::ocr_pipeline::{
    build_character_dict, load_rgb_from_bytes, load_rgb_from_path, recognize_rgb, DetRunner,
    PipelineParams, RecWorkerSessions, RecognizeResponse, RgbImageView,
};
use crate::sandbox::{PathSandbox, SandboxError};

#[derive(Debug, Clone, Serialize)]
pub struct HealthResponse {
    pub status: String,
    pub draining: bool,
    pub workers: usize,
    pub det_workers: usize,
    pub in_flight: usize,
    pub rss_mb: f64,
    pub models_loaded: bool,
    pub cuda_devices: Vec<i32>,
}

#[derive(Debug, Clone, Serialize)]
pub struct MetricsResponse {
    pub in_flight: usize,
    pub completed: u64,
    pub errors: u64,
    pub avg_ms: f64,
    pub rss_mb: f64,
    pub worker_threads: usize,
    pub cuda_devices: Vec<i32>,
}

#[derive(Debug)]
pub enum OcrPoolError {
    Draining(String),
    Sandbox(SandboxError),
    InvalidInput(String),
    Internal(String),
}

impl std::fmt::Display for OcrPoolError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Draining(m) | Self::InvalidInput(m) | Self::Internal(m) => write!(f, "{m}"),
            Self::Sandbox(e) => write!(f, "{e}"),
        }
    }
}

/// Read current process resident set size (RSS) in MiB from `/proc/self/statm`.
pub fn current_rss_mb() -> f64 {
    if let Ok(text) = std::fs::read_to_string("/proc/self/statm") {
        let mut parts = text.split_whitespace();
        let _size = parts.next();
        if let Some(res_pages_str) = parts.next() {
            if let Ok(res_pages) = res_pages_str.parse::<u64>() {
                let mb = (res_pages as f64 * 4096.0) / (1024.0 * 1024.0);
                return (mb * 100.0).round() / 100.0;
            }
        }
    }
    0.0
}

/// Blocking pool of Det sessions checked out only for the duration of `run_det`.
struct DetSessionPool {
    slots: Mutex<Vec<(Session, Option<i32>)>>,
    ready: Condvar,
}

impl DetSessionPool {
    fn new(sessions: Vec<(Session, Option<i32>)>) -> Self {
        Self {
            slots: Mutex::new(sessions),
            ready: Condvar::new(),
        }
    }
}

struct DetSessionGuard<'a> {
    pool: &'a DetSessionPool,
    slot: Option<(Session, Option<i32>)>,
}

impl Drop for DetSessionGuard<'_> {
    fn drop(&mut self) {
        if let Some(slot) = self.slot.take() {
            let mut guard = self.pool.slots.lock().unwrap_or_else(|e| e.into_inner());
            guard.push(slot);
            self.pool.ready.notify_one();
        }
    }
}

struct InFlightGuard(Arc<AtomicUsize>);

impl Drop for InFlightGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

struct RecSessionGuard {
    slots: Arc<Mutex<Vec<RecWorkerSessions>>>,
    session: Option<RecWorkerSessions>,
}

impl Drop for RecSessionGuard {
    fn drop(&mut self) {
        if let Some(session) = self.session.take() {
            let mut guard = self.slots.lock().unwrap_or_else(|e| e.into_inner());
            guard.push(session);
        }
    }
}

impl DetRunner for Arc<DetSessionPool> {
    fn run_det_with<F, R>(&self, f: F) -> Result<R, String>
    where
        F: FnOnce(&mut Session, Option<i32>) -> Result<R, String>,
    {
        let slot = {
            let mut guard = self.slots.lock().unwrap_or_else(|e| e.into_inner());
            while guard.is_empty() {
                guard = self.ready.wait(guard).unwrap_or_else(|e| e.into_inner());
            }
            guard.pop().unwrap()
        };
        let mut guard = DetSessionGuard {
            pool: self,
            slot: Some(slot),
        };
        let (session, cuda_dev) = guard.slot.as_mut().unwrap();
        f(session, *cuda_dev)
    }
}

/// Thread-safe pool of shared-weight ONNXRuntime OCR workers.
pub struct OcrPool {
    sandbox: PathSandbox,
    params: PipelineParams,
    vocab: Arc<Vec<String>>,
    det_pool: Arc<DetSessionPool>,
    rec_slots: Arc<Mutex<Vec<RecWorkerSessions>>>,
    permits: Arc<Semaphore>,
    workers: usize,
    det_workers: usize,
    cuda_devices: Vec<i32>,
    draining: AtomicBool,
    in_flight: Arc<AtomicUsize>,
    completed: AtomicU64,
    errors: AtomicU64,
    total_latency_us: AtomicU64,
}

impl OcrPool {
    pub fn new(cfg: &DaemonConfig) -> Result<Self, String> {
        cfg.validate()?;
        let sandbox = PathSandbox::new(&cfg.allowed_roots)?;

        let env = ort::init_from(&cfg.ort_dylib_path)
            .map_err(|e| {
                format!(
                    "failed to load ORT dylib {}: {e}",
                    cfg.ort_dylib_path.display()
                )
            })?
            .with_name("luna-ocrd")
            .with_telemetry(false)
            .build()
            .map_err(|e| format!("failed to initialize ORT environment: {e}"))?;

        let det_path = cfg.det_model_path();
        let cls_path = cfg.cls_model_path();
        let rec_path = cfg.rec_model_path();

        // Shared prepacked weight containers across all worker sessions -> 1x weight RAM.
        let det_weights = PrepackedWeights::new();
        let cls_weights = PrepackedWeights::new();
        let rec_weights = PrepackedWeights::new();

        let det_workers = cfg.det_workers.clamp(1, cfg.workers);
        // When Det is bounded smaller than total workers, give each Det session 2..4 intra threads
        // so Det completes rapidly while capping peak Det activation RSS.
        let det_intra = if cfg.workers > det_workers {
            (cfg.intra_threads * 2).clamp(2, 4)
        } else {
            cfg.intra_threads
        };

        #[cfg(not(feature = "cuda"))]
        if !cfg.cuda_devices.is_empty() {
            return Err(
                "cuda_devices requested, but luna-ocrd was built without --features cuda"
                    .to_string(),
            );
        }

        let cuda_mem_limit_bytes = cfg.cuda_mem_limit_mb.saturating_mul(1024 * 1024);

        let mut det_sessions = Vec::with_capacity(det_workers);
        for idx in 0..det_workers {
            let cuda_dev = if cfg.cuda_devices.is_empty() {
                None
            } else {
                Some(cfg.cuda_devices[idx % cfg.cuda_devices.len()])
            };
            let sess = build_session(
                &env,
                &det_path,
                &det_weights,
                det_intra,
                cfg.inter_threads,
                cuda_dev,
                cuda_mem_limit_bytes,
            )?;
            det_sessions.push((sess, cuda_dev));
        }

        let mut rec_slots = Vec::with_capacity(cfg.workers);
        let mut vocab: Option<Vec<String>> = None;

        for idx in 0..cfg.workers {
            let cuda_dev = if cfg.cuda_devices.is_empty() {
                None
            } else {
                Some(cfg.cuda_devices[idx % cfg.cuda_devices.len()])
            };
            let cls = build_session(
                &env,
                &cls_path,
                &cls_weights,
                cfg.intra_threads,
                cfg.inter_threads,
                cuda_dev,
                cuda_mem_limit_bytes,
            )?;
            let rec = build_session(
                &env,
                &rec_path,
                &rec_weights,
                cfg.intra_threads,
                cfg.inter_threads,
                cuda_dev,
                cuda_mem_limit_bytes,
            )?;

            if idx == 0 {
                let meta = rec
                    .metadata()
                    .map_err(|e| format!("failed to read rec model metadata: {e}"))?;
                let raw_chars = meta.custom("character").ok_or_else(|| {
                    "ch_PP-OCRv4_rec_infer.onnx missing 'character' custom metadata".to_string()
                })?;
                vocab = Some(build_character_dict(&raw_chars));
            }
            rec_slots.push(RecWorkerSessions {
                cls,
                rec,
                cuda_device: cuda_dev,
            });
        }

        let vocab = vocab.ok_or_else(|| "failed to load character dictionary".to_string())?;
        info!(
            workers = cfg.workers,
            det_workers = det_workers,
            cuda_devices = ?cfg.cuda_devices,
            cuda_mem_limit_mb = cfg.cuda_mem_limit_mb,
            intra_threads = cfg.intra_threads,
            det_intra_threads = det_intra,
            inter_threads = cfg.inter_threads,
            vocab_len = vocab.len(),
            rss_mb = current_rss_mb(),
            "initialized ORT OCR session pool"
        );

        let params = PipelineParams {
            max_side_len: cfg.max_side_len,
            det_max_candidates: cfg.det_max_candidates,
            max_pixels: cfg.max_pixels,
            ..PipelineParams::default()
        };

        Ok(Self {
            sandbox,
            params,
            vocab: Arc::new(vocab),
            det_pool: Arc::new(DetSessionPool::new(det_sessions)),
            rec_slots: Arc::new(Mutex::new(rec_slots)),
            permits: Arc::new(Semaphore::new(cfg.workers)),
            workers: cfg.workers,
            det_workers,
            cuda_devices: cfg.cuda_devices.clone(),
            draining: AtomicBool::new(false),
            in_flight: Arc::new(AtomicUsize::new(0)),
            completed: AtomicU64::new(0),
            errors: AtomicU64::new(0),
            total_latency_us: AtomicU64::new(0),
        })
    }

    pub fn set_draining(&self) {
        self.draining.store(true, Ordering::SeqCst);
    }

    pub fn is_draining(&self) -> bool {
        self.draining.load(Ordering::SeqCst)
    }

    pub fn in_flight(&self) -> usize {
        self.in_flight.load(Ordering::Relaxed)
    }

    pub fn health(&self) -> HealthResponse {
        let draining = self.is_draining();
        HealthResponse {
            status: if draining { "draining" } else { "ok" }.to_string(),
            draining,
            workers: self.workers,
            det_workers: self.det_workers,
            in_flight: self.in_flight(),
            rss_mb: current_rss_mb(),
            models_loaded: true,
            cuda_devices: self.cuda_devices.clone(),
        }
    }

    pub fn metrics(&self) -> MetricsResponse {
        let completed = self.completed.load(Ordering::Relaxed);
        let total_us = self.total_latency_us.load(Ordering::Relaxed);
        let avg_ms = if completed == 0 {
            0.0
        } else {
            ((total_us as f64 / completed as f64) / 1000.0 * 100.0).round() / 100.0
        };
        MetricsResponse {
            in_flight: self.in_flight(),
            completed,
            errors: self.errors.load(Ordering::Relaxed),
            avg_ms,
            rss_mb: current_rss_mb(),
            worker_threads: self.workers,
            cuda_devices: self.cuda_devices.clone(),
        }
    }

    /// Recognize an image from disk path (enforcing `PathSandbox`).
    pub async fn recognize_path(
        self: &Arc<Self>,
        raw_path: String,
        region: Option<[f64; 4]>,
    ) -> Result<RecognizeResponse, OcrPoolError> {
        if self.is_draining() {
            return Err(OcrPoolError::Draining(
                "luna-ocrd is draining; rejecting new requests".to_string(),
            ));
        }
        let canonical = self
            .sandbox
            .resolve_image_path(&raw_path)
            .map_err(OcrPoolError::Sandbox)?;
        if let Some(reg) = region {
            crate::ocr_pipeline::validate_region(reg).map_err(OcrPoolError::InvalidInput)?;
        }

        self.run_in_slot(move |det_pool, sessions, vocab, params| {
            let (rgb, width, height) = load_rgb_from_path(&canonical, params.max_pixels)?;
            recognize_rgb(
                det_pool,
                sessions,
                vocab,
                params,
                RgbImageView {
                    data: &rgb,
                    width,
                    height,
                },
                region,
            )
        })
        .await
    }

    /// Recognize an image directly from raw in-memory bytes (zero disk I/O).
    pub async fn recognize_bytes(
        self: &Arc<Self>,
        bytes: Vec<u8>,
        region: Option<[f64; 4]>,
    ) -> Result<RecognizeResponse, OcrPoolError> {
        if self.is_draining() {
            return Err(OcrPoolError::Draining(
                "luna-ocrd is draining; rejecting new requests".to_string(),
            ));
        }
        if bytes.is_empty() {
            return Err(OcrPoolError::InvalidInput(
                "image bytes body must not be empty".to_string(),
            ));
        }
        if let Some(reg) = region {
            crate::ocr_pipeline::validate_region(reg).map_err(OcrPoolError::InvalidInput)?;
        }

        self.run_in_slot(move |det_pool, sessions, vocab, params| {
            let (rgb, width, height) = load_rgb_from_bytes(&bytes, params.max_pixels)?;
            recognize_rgb(
                det_pool,
                sessions,
                vocab,
                params,
                RgbImageView {
                    data: &rgb,
                    width,
                    height,
                },
                region,
            )
        })
        .await
    }

    async fn run_in_slot<F>(
        self: &Arc<Self>,
        work: F,
    ) -> Result<RecognizeResponse, OcrPoolError>
    where
        F: FnOnce(
                &Arc<DetSessionPool>,
                &mut RecWorkerSessions,
                &[String],
                &PipelineParams,
            ) -> Result<RecognizeResponse, String>
            + Send
            + 'static,
    {
        let start = Instant::now();
        let permit = self
            .permits
            .clone()
            .acquire_owned()
            .await
            .map_err(|_| OcrPoolError::Draining("worker pool closed".to_string()))?;

        self.in_flight.fetch_add(1, Ordering::AcqRel);
        let in_flight_guard = InFlightGuard(Arc::clone(&self.in_flight));
        let det_pool = Arc::clone(&self.det_pool);
        let rec_slots = Arc::clone(&self.rec_slots);
        let vocab = Arc::clone(&self.vocab);
        let params = self.params.clone();

        // Move both `permit` and `in_flight_guard` into the blocking task so client
        // disconnect / future cancellation cannot release the semaphore permit before
        // the worker session is returned, nor leak `in_flight`.
        let join_res = tokio::task::spawn_blocking(move || {
            // Declaration order guarantees reverse drop order:
            // 1. `session_guard` returns the session to `rec_slots`
            // 2. `_in_flight` decrements `in_flight`
            // 3. `_permit` releases the semaphore permit
            let _permit = permit;
            let _in_flight = in_flight_guard;
            let session = {
                let mut guard = rec_slots.lock().unwrap_or_else(|e| e.into_inner());
                guard
                    .pop()
                    .ok_or_else(|| "no OCR worker session available".to_string())?
            };
            let mut session_guard = RecSessionGuard {
                slots: rec_slots,
                session: Some(session),
            };
            work(&det_pool, session_guard.session.as_mut().unwrap(), &vocab, &params)
        })
        .await;

        let elapsed_us = start.elapsed().as_micros() as u64;

        match join_res {
            Ok(Ok(resp)) => {
                self.completed.fetch_add(1, Ordering::Relaxed);
                self.total_latency_us.fetch_add(elapsed_us, Ordering::Relaxed);
                Ok(resp)
            }
            Ok(Err(msg)) => {
                self.errors.fetch_add(1, Ordering::Relaxed);
                if msg.contains("DecompressionBombError")
                    || msg.contains("unsupported")
                    || msg.contains("region")
                {
                    Err(OcrPoolError::InvalidInput(msg))
                } else {
                    Err(OcrPoolError::Internal(msg))
                }
            }
            Err(join_err) => {
                self.errors.fetch_add(1, Ordering::Relaxed);
                Err(OcrPoolError::Internal(format!(
                    "OCR worker task panicked: {join_err}"
                )))
            }
        }
    }
}

fn build_session(
    env: &ort::environment::Environment,
    model_path: &Path,
    prepacked: &PrepackedWeights,
    intra_threads: usize,
    inter_threads: usize,
    cuda_device_id: Option<i32>,
    _cuda_mem_limit_bytes: usize,
) -> Result<Session, String> {
    let cpu_ep = CPU::default().with_arena_allocator(true).build();
    let builder = Session::builder(env)
        .map_err(|e| format!("failed to create SessionBuilder: {e}"))?
        .with_optimization_level(GraphOptimizationLevel::All)
        .map_err(|e| format!("failed to set opt level: {e}"))?
        .with_intra_threads(intra_threads)
        .map_err(|e| format!("failed to set intra_threads: {e}"))?
        .with_inter_threads(inter_threads)
        .map_err(|e| format!("failed to set inter_threads: {e}"))?
        .with_intra_op_spinning(false)
        .map_err(|e| format!("failed to disable intra_op spinning: {e}"))?
        .with_inter_op_spinning(false)
        .map_err(|e| format!("failed to disable inter_op spinning: {e}"))?
        .with_memory_pattern(false)
        .map_err(|e| format!("failed to disable memory pattern: {e}"))?;

    if let Some(_dev_id) = cuda_device_id {
        #[cfg(feature = "cuda")]
        {
            let mut cuda_builder = CUDA::default()
                .with_device_id(_dev_id)
                .with_arena_extend_strategy(ArenaExtendStrategy::SameAsRequested)
                .with_conv_algorithm_search(ConvAlgorithmSearch::Heuristic);
            if _cuda_mem_limit_bytes > 0 {
                cuda_builder = cuda_builder.with_memory_limit(_cuda_mem_limit_bytes);
            }
            let cuda_ep = cuda_builder.build().error_on_failure();
            return builder
                .with_execution_providers([cuda_ep, cpu_ep])
                .map_err(|e| format!("failed to set CUDA EP (device {_dev_id}): {e}"))?
                .commit_from_file(model_path)
                .map_err(|e| {
                    format!(
                        "failed to load model {} on CUDA device {_dev_id}: {e}",
                        model_path.display()
                    )
                });
        }
        #[cfg(not(feature = "cuda"))]
        {
            return Err("CUDA EP requested without --features cuda".to_string());
        }
    }

    builder
        .with_prepacked_weights(prepacked)
        .map_err(|e| format!("failed to attach prepacked weights: {e}"))?
        .with_execution_providers([cpu_ep])
        .map_err(|e| format!("failed to set CPU EP: {e}"))?
        .commit_from_file(model_path)
        .map_err(|e| format!("failed to load model {}: {e}", model_path.display()))
}
