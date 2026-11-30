use std::fs;
use std::net::SocketAddr;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use clap::Parser;
use tokio::net::UnixListener;
use tokio_util::sync::CancellationToken;
use tracing::{error, info, warn};

use luna_ocrd::config::DaemonConfig;
use luna_ocrd::grpc_server::GrpcOcrService;
use luna_ocrd::pool::OcrPool;
use luna_ocrd::server::build_router;

#[derive(Parser, Debug)]
#[command(
    name = "luna-ocrd",
    about = "Single-process multi-threaded Rust ONNXRuntime PP-OCRv4 + grid detection Unix-socket daemon"
)]
struct Cli {
    /// Unix domain socket path (chmod 0600)
    #[arg(long, default_value = "run/luna-ocrd.sock")]
    socket: PathBuf,

    /// Base directory for resolving relative paths (defaults to current working directory)
    #[arg(long)]
    base_dir: Option<PathBuf>,

    /// Allowed image root directories (repeatable; defaults to base_dir and its canonical target)
    #[arg(long = "allowed-root")]
    allowed_roots: Vec<PathBuf>,

    /// Path to libonnxruntime.so shared library (overrides ORT_DYLIB_PATH / default .venv-ocr)
    #[arg(long)]
    ort_dylib: Option<PathBuf>,

    /// Directory containing ch_PP-OCRv4_{det,rec}_infer.onnx and ch_ppocr_mobile_v2.0_cls_infer.onnx
    #[arg(long)]
    models_dir: Option<PathBuf>,

    /// Number of concurrent shared-weight OCR worker slots (Cls+Rec)
    #[arg(long, default_value_t = 16)]
    workers: usize,

    /// Number of bounded Det sessions feeding the worker pool (defaults to min(workers, 6))
    #[arg(long)]
    det_workers: Option<usize>,

    /// ORT intra-op threads per Cls+Rec session
    #[arg(long, default_value_t = 3)]
    intra_threads: usize,

    /// ORT inter-op threads per session
    #[arg(long, default_value_t = 1)]
    inter_threads: usize,

    /// Maximum pixels allowed per image (decompression bomb guard)
    #[arg(long, default_value_t = 178_956_970)]
    max_pixels: u64,

    /// RapidOCR max_side_len parameter (matches ocr_worker.py default 3200)
    #[arg(long, default_value_t = 3200)]
    max_side_len: usize,

    /// RapidOCR det_max_candidates parameter (matches ocr_worker.py default 2000)
    #[arg(long, default_value_t = 2000)]
    det_max_candidates: usize,

    /// Graceful shutdown drain timeout in seconds on SIGTERM/SIGINT
    #[arg(long, default_value_t = 30.0)]
    stop_grace: f64,

    /// Optional gRPC TCP listen address (e.g. 127.0.0.1:50051) for cross-machine RPC
    #[arg(long)]
    grpc_listen: Option<String>,

    /// Optional 0600 shared-secret token file required on gRPC metadata `x-luna-ocr-token`
    #[arg(long)]
    auth_token_file: Option<PathBuf>,

    /// Optional comma-separated CUDA device IDs (e.g. `0,1`); requires `--features cuda`
    #[arg(long)]
    cuda_devices: Option<String>,

    /// Per-session CUDA BFC arena memory cap in MiB when `--cuda-devices` is set (0 = unlimited)
    #[arg(long, default_value_t = 3072)]
    cuda_mem_limit_mb: usize,
}

fn prepare_unix_socket(socket_path: &Path) -> Result<UnixListener, String> {
    if let Some(parent) = socket_path.parent() {
        fs::create_dir_all(parent)
            .map_err(|e| format!("failed to create socket dir {}: {e}", parent.display()))?;
    }
    if socket_path.exists() {
        fs::remove_file(socket_path)
            .map_err(|e| format!("failed to remove stale socket {}: {e}", socket_path.display()))?;
    }
    let listener = UnixListener::bind(socket_path)
        .map_err(|e| format!("failed to bind Unix socket {}: {e}", socket_path.display()))?;
    fs::set_permissions(socket_path, fs::Permissions::from_mode(0o600)).map_err(|e| {
        let _ = fs::remove_file(socket_path);
        format!("failed to chmod 0600 {}: {e}", socket_path.display())
    })?;
    Ok(listener)
}

async fn shutdown_signal(cancel: CancellationToken, pool: Arc<OcrPool>) {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };

    #[cfg(unix)]
    let terminate = async {
        match tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()) {
            Ok(mut sig) => {
                sig.recv().await;
            }
            Err(_) => std::future::pending::<()>().await,
        }
    };

    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        _ = ctrl_c => { info!("received SIGINT; starting graceful drain"); }
        _ = terminate => { info!("received SIGTERM; starting graceful drain"); }
    }

    pool.set_draining();
    cancel.cancel();
}

fn resolve_path(base_dir: &Path, path: PathBuf) -> PathBuf {
    if path.is_absolute() {
        path
    } else {
        base_dir.join(path)
    }
}

fn main() {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| tracing_subscriber::EnvFilter::new("info")),
        )
        .with_target(false)
        .init();

    let cli = Cli::parse();
    let base_dir = cli
        .base_dir
        .unwrap_or_else(|| std::env::current_dir().expect("current_dir"));

    let socket_path = resolve_path(&base_dir, cli.socket);
    let ort_dylib_path = match cli.ort_dylib {
        Some(p) => resolve_path(&base_dir, p),
        None => DaemonConfig::resolve_default_ort_dylib(&base_dir),
    };
    let models_dir = match cli.models_dir {
        Some(p) => resolve_path(&base_dir, p),
        None => DaemonConfig::resolve_default_models_dir(&base_dir),
    };
    let allowed_roots = if cli.allowed_roots.is_empty() {
        vec![base_dir.clone()]
    } else {
        cli.allowed_roots
            .into_iter()
            .map(|p| resolve_path(&base_dir, p))
            .collect()
    };
    let det_workers = cli.det_workers.unwrap_or_else(|| cli.workers.clamp(1, 6));
    let auth_token = match cli.auth_token_file {
        Some(p) => {
            let resolved = resolve_path(&base_dir, p);
            match fs::read_to_string(&resolved) {
                Ok(raw) => {
                    let trimmed = raw.trim().to_string();
                    if trimmed.is_empty() {
                        error!("auth_token_file is empty: {}", resolved.display());
                        std::process::exit(2);
                    }
                    Some(trimmed)
                }
                Err(e) => {
                    error!("failed to read auth_token_file {}: {e}", resolved.display());
                    std::process::exit(2);
                }
            }
        }
        None => None,
    };

    let grpc_addr: Option<SocketAddr> = match cli.grpc_listen.as_deref() {
        Some(raw) => match raw.parse::<SocketAddr>() {
            Ok(addr) => {
                if !addr.ip().is_loopback() && auth_token.is_none() {
                    error!("refusing to bind non-loopback gRPC address {addr} without --auth-token-file");
                    std::process::exit(2);
                }
                Some(addr)
            }
            Err(e) => {
                error!("invalid --grpc-listen address '{raw}': {e}");
                std::process::exit(2);
            }
        },
        None => None,
    };

    let cuda_devices: Vec<i32> = match cli.cuda_devices.as_deref() {
        Some(raw) if !raw.trim().is_empty() => {
            let mut devs = Vec::new();
            for part in raw.split(',') {
                let s = part.trim();
                if s.is_empty() {
                    continue;
                }
                match s.parse::<i32>() {
                    Ok(id) if id >= 0 => devs.push(id),
                    _ => {
                        error!("invalid CUDA device id '{s}' in --cuda-devices");
                        std::process::exit(2);
                    }
                }
            }
            devs
        }
        _ => Vec::new(),
    };

    let cfg = DaemonConfig {
        socket_path: socket_path.clone(),
        base_dir,
        allowed_roots,
        ort_dylib_path,
        models_dir,
        workers: cli.workers,
        det_workers,
        intra_threads: cli.intra_threads,
        inter_threads: cli.inter_threads,
        max_pixels: cli.max_pixels,
        stop_grace_secs: cli.stop_grace,
        max_side_len: cli.max_side_len,
        det_max_candidates: cli.det_max_candidates,
        grpc_listen: cli.grpc_listen.clone(),
        auth_token: auth_token.clone(),
        cuda_devices,
        cuda_mem_limit_mb: cli.cuda_mem_limit_mb,
    };

    // Keep the async I/O runtime lean (4 threads instead of 192 on high-core hosts) so
    // HTTP framing does not bloat thread stacks or amplify cross-core TLB traffic.
    let rt = tokio::runtime::Builder::new_multi_thread()
        .worker_threads(4)
        .max_blocking_threads(cfg.workers + 16)
        .enable_all()
        .build()
        .expect("build tokio runtime");

    let exit_code = rt.block_on(async move {
        let pool = match OcrPool::new(&cfg) {
            Ok(p) => Arc::new(p),
            Err(e) => {
                error!("{e}");
                return 2;
            }
        };

        let listener = match prepare_unix_socket(&socket_path) {
            Ok(l) => l,
            Err(e) => {
                error!("{e}");
                return 2;
            }
        };

        info!(
            socket = %socket_path.display(),
            grpc_listen = ?grpc_addr,
            cuda_devices = ?cfg.cuda_devices,
            auth_enabled = auth_token.is_some(),
            workers = cfg.workers,
            det_workers = cfg.det_workers,
            intra_threads = cfg.intra_threads,
            inter_threads = cfg.inter_threads,
            stop_grace_s = cfg.stop_grace_secs,
            "luna-ocrd listening"
        );

        let cancel = CancellationToken::new();
        let signal_cancel = cancel.clone();
        let signal_pool = Arc::clone(&pool);
        tokio::spawn(async move {
            shutdown_signal(signal_cancel, signal_pool).await;
        });

        let app = build_router(Arc::clone(&pool));
        let serve_cancel = cancel.clone();
        let http_fut = async move {
            axum::serve(listener, app)
                .with_graceful_shutdown(async move {
                    serve_cancel.cancelled().await;
                })
                .await
                .map_err(|e| format!("unix http server error: {e}"))
        };

        let grpc_cancel = cancel.clone();
        let grpc_pool = Arc::clone(&pool);
        let grpc_token = auth_token.clone();
        let grpc_fut = async move {
            let Some(addr) = grpc_addr else {
                grpc_cancel.cancelled().await;
                return Ok::<(), String>(());
            };
            let svc = GrpcOcrService::new(grpc_pool, grpc_token).into_server();
            tonic::transport::Server::builder()
                .tcp_nodelay(true)
                .http2_keepalive_interval(Some(Duration::from_secs(30)))
                .http2_keepalive_timeout(Some(Duration::from_secs(10)))
                .add_service(svc)
                .serve_with_shutdown(addr, async move {
                    grpc_cancel.cancelled().await;
                })
                .await
                .map_err(|e| format!("grpc server error: {e}"))
        };

        let servers_fut = async move {
            let (r1, r2) = tokio::join!(http_fut, grpc_fut);
            r1.and(r2)
        };

        let grace = Duration::from_secs_f64(cfg.stop_grace_secs.max(0.1));
        tokio::pin!(servers_fut);

        let code = tokio::select! {
            res = &mut servers_fut => {
                match res {
                    Ok(()) => 0,
                    Err(e) => {
                        error!("{e}");
                        1
                    }
                }
            }
            _ = cancel.cancelled() => {
                match tokio::time::timeout(grace, &mut servers_fut).await {
                    Ok(Ok(())) => {
                        info!("graceful drain complete; exiting cleanly");
                        0
                    }
                    Ok(Err(e)) => {
                        error!("server error during drain: {e}");
                        1
                    }
                    Err(_) => {
                        warn!(in_flight = pool.in_flight(), "stop grace elapsed before all in-flight requests finished");
                        0
                    }
                }
            }
        };

        if socket_path.exists() {
            let _ = fs::remove_file(&socket_path);
        }
        code
    });

    std::process::exit(exit_code);
}
