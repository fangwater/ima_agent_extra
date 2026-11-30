use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use clap::Parser;
use tokio::net::UnixListener;
use tokio_util::sync::CancellationToken;
use tracing::{error, info, warn};

use luna_transportd::config::DaemonConfig;
use luna_transportd::scheduler::TransportPool;
use luna_transportd::server::build_router;

#[derive(Parser, Debug)]
#[command(name = "luna-transportd", about = "Local Unix-socket HTTP/2 /v1/responses multi-gateway transport daemon")]
struct Cli {
    /// Path to JSON configuration file (must be chmod 0600, gitignored)
    #[arg(long, default_value = "config/luna_transportd.json")]
    config: PathBuf,

    /// Optional override for Unix domain socket path
    #[arg(long)]
    socket: Option<PathBuf>,

    /// Base directory for resolving relative paths in config (defaults to current directory)
    #[arg(long)]
    base_dir: Option<PathBuf>,

    /// Graceful shutdown drain timeout in seconds on SIGTERM/SIGINT
    #[arg(long, default_value_t = 30.0)]
    stop_grace: f64,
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

async fn shutdown_signal(cancel: CancellationToken, pool: Arc<TransportPool>) {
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

#[tokio::main]
async fn main() {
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

    let mut cfg = match DaemonConfig::load_from_file(&cli.config, &base_dir) {
        Ok(c) => c,
        Err(e) => {
            error!("{e}");
            std::process::exit(2);
        }
    };
    if let Some(sock_override) = cli.socket {
        cfg.socket_path = if sock_override.is_absolute() {
            sock_override
        } else {
            base_dir.join(sock_override)
        };
    }

    let socket_path = cfg.socket_path.clone();
    let gw_ids: Vec<String> = cfg.gateways.iter().map(|g| g.id.clone()).collect();

    let pool = match TransportPool::new(cfg) {
        Ok(p) => Arc::new(p),
        Err(e) => {
            error!("{e}");
            std::process::exit(2);
        }
    };

    let listener = match prepare_unix_socket(&socket_path) {
        Ok(l) => l,
        Err(e) => {
            error!("{e}");
            std::process::exit(2);
        }
    };

    info!(
        socket = %socket_path.display(),
        gateways = ?gw_ids,
        stop_grace_s = cli.stop_grace,
        "luna-transportd listening"
    );

    let cancel = CancellationToken::new();
    let signal_cancel = cancel.clone();
    let signal_pool = Arc::clone(&pool);
    tokio::spawn(async move {
        shutdown_signal(signal_cancel, signal_pool).await;
    });

    let app = build_router(Arc::clone(&pool));
    let serve_cancel = cancel.clone();
    let server_fut = std::future::IntoFuture::into_future(
        axum::serve(listener, app).with_graceful_shutdown(async move {
            serve_cancel.cancelled().await;
        }),
    );

    let grace = Duration::from_secs_f64(cli.stop_grace.max(0.1));
    tokio::pin!(server_fut);

    let exit_code = tokio::select! {
        res = &mut server_fut => {
            match res {
                Ok(()) => 0,
                Err(e) => {
                    error!("server error: {e}");
                    1
                }
            }
        }
        _ = cancel.cancelled() => {
            match tokio::time::timeout(grace, &mut server_fut).await {
                Ok(Ok(())) => {
                    info!("graceful drain complete; exiting cleanly");
                    0
                }
                Ok(Err(e)) => {
                    error!("server error during drain: {e}");
                    1
                }
                Err(_) => {
                    warn!(in_flight = pool.in_flight_total(), "stop grace elapsed before all in-flight requests finished");
                    0
                }
            }
        }
    };

    if socket_path.exists() {
        let _ = fs::remove_file(&socket_path);
    }
    std::process::exit(exit_code);
}
