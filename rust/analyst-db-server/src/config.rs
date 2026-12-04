use clap::Parser;
use std::net::SocketAddr;
use std::path::PathBuf;

#[derive(Debug, Clone, Parser)]
#[command(name = "analyst-db-server")]
#[command(about = "Unified Rust gRPC + gRPC-Web + Web server for the IMA commodity analyst database")]
pub struct ServerConfig {
    /// Native HTTP/2 gRPC bind address (for Python/Rust quant clients & streaming)
    #[arg(long, env = "ANALYST_DB_GRPC_ADDR", default_value = "0.0.0.0:50055")]
    pub grpc_addr: SocketAddr,

    /// HTTP Web + gRPC-Web + Media gateway bind address
    #[arg(long, env = "ANALYST_DB_WEB_ADDR", default_value = "0.0.0.0:8791")]
    pub web_addr: SocketAddr,

    /// PostgreSQL local Unix socket directory (never exposed over TCP)
    #[arg(
        long,
        env = "ANALYST_DB_PG_SOCKET_DIR",
        default_value = "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/postgresql/run"
    )]
    pub pg_socket_dir: String,

    /// PostgreSQL port identifier for the local Unix socket
    #[arg(long, env = "ANALYST_DB_PG_PORT", default_value_t = 5435)]
    pub pg_port: u16,

    /// PostgreSQL database name
    #[arg(long, env = "ANALYST_DB_PG_DBNAME", default_value = "ima_reports")]
    pub pg_dbname: String,

    /// PostgreSQL operating-system peer user
    #[arg(long, env = "ANALYST_DB_PG_USER", default_value = "fanghaizhou")]
    pub pg_user: String,

    /// PostgreSQL connection pool size
    #[arg(long, env = "ANALYST_DB_PG_POOL_SIZE", default_value_t = 24)]
    pub pg_pool_size: usize,

    /// Physical NVMe project root
    #[arg(
        long,
        env = "ANALYST_DB_PROJECT_ROOT",
        default_value = "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra"
    )]
    pub project_root: PathBuf,

    /// Built React SPA static directory (relative to project_root or absolute)
    #[arg(
        long,
        env = "ANALYST_DB_STATIC_DIR",
        default_value = "frontend-v2/dist"
    )]
    pub static_dir: PathBuf,

    /// Python interpreter for on-demand PDF rendering & NHCI backtest bridge
    #[arg(
        long,
        env = "ANALYST_DB_PYTHON_BIN",
        default_value = ".venv-agent/bin/python"
    )]
    pub python_bin: PathBuf,

    /// IMA session controller local Unix socket path
    #[arg(
        long,
        env = "ANALYST_DB_IMA_SOCKET",
        default_value = "run/ima-session.sock"
    )]
    pub ima_socket: PathBuf,
}

impl ServerConfig {
    pub fn resolved_static_dir(&self) -> PathBuf {
        if self.static_dir.is_absolute() {
            self.static_dir.clone()
        } else {
            self.project_root.join(&self.static_dir)
        }
    }

    pub fn resolved_python_bin(&self) -> PathBuf {
        if self.python_bin.is_absolute() {
            self.python_bin.clone()
        } else {
            self.project_root.join(&self.python_bin)
        }
    }

    pub fn resolved_ima_socket(&self) -> PathBuf {
        if self.ima_socket.is_absolute() {
            self.ima_socket.clone()
        } else {
            self.project_root.join(&self.ima_socket)
        }
    }
}
