pub mod analysts;
pub mod json_map;
pub mod matrix;
pub mod overview;
pub mod reports;
pub mod views_facts;

use crate::config::ServerConfig;
use crate::pb::v1::StatusScope;
use deadpool_postgres::{Config as PoolConfig, ManagerConfig, Pool, RecyclingMethod, Runtime};
use tokio_postgres::NoTls;

pub type PgPool = Pool;

pub fn create_pool(cfg: &ServerConfig) -> Result<PgPool, Box<dyn std::error::Error>> {
    let mut pc = PoolConfig::new();
    pc.host = Some(cfg.pg_socket_dir.clone());
    pc.port = Some(cfg.pg_port);
    pc.dbname = Some(cfg.pg_dbname.clone());
    pc.user = Some(cfg.pg_user.clone());
    pc.manager = Some(ManagerConfig {
        recycling_method: RecyclingMethod::Fast,
    });
    pc.pool = Some(deadpool_postgres::PoolConfig::new(cfg.pg_pool_size));
    let pool = pc.create_pool(Some(Runtime::Tokio1), NoTls)?;
    Ok(pool)
}

pub fn scope_str(scope: i32) -> &'static str {
    match StatusScope::try_from(scope).unwrap_or(StatusScope::All) {
        StatusScope::Verified => "verified",
        _ => "all",
    }
}
