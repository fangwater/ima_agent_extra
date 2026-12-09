mod bridge;
mod config;
mod db;
mod factor;
mod fact_geometry;
mod grpc;
mod pb;
mod web;

use crate::bridge::python_helper::PythonHelperBridge;
use crate::config::ServerConfig;
use crate::grpc::AnalystDbServiceImpl;
use crate::pb::v1::analyst_db_service_server::AnalystDbServiceServer;
use crate::pb::FILE_DESCRIPTOR_SET;
use clap::Parser;
use std::sync::Arc;
use tokio::net::TcpListener;
use tonic::codec::CompressionEncoding;
use tonic::transport::Server as TonicServer;
use tracing::{error, info};

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        if let Ok(mut sig) =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            sig.recv().await;
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();

    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
    info!("shutdown signal received");
}

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "analyst_db_server=info,tower_http=info".into()),
        )
        .init();

    let cfg = Arc::new(ServerConfig::parse());
    info!(
        grpc_addr = %cfg.grpc_addr,
        web_addr = %cfg.web_addr,
        pg_socket = %cfg.pg_socket_dir,
        pg_port = cfg.pg_port,
        static_dir = %cfg.resolved_static_dir().display(),
        "starting analyst-db-server"
    );

    let pool = db::create_pool(&cfg)?;
    // Verify PG connectivity on startup
    {
        let client = pool.get().await?;
        let row = client
            .query_one("SELECT current_database()::text, current_schema()::text", &[])
            .await?;
        let dbname: String = row.get(0);
        let schema: String = row.get(1);
        info!(dbname = %dbname, schema = %schema, "connected to PostgreSQL via Unix socket");
    }

    let helper = Arc::new(PythonHelperBridge::new(&cfg));
    let svc_impl = AnalystDbServiceImpl {
        pool,
        helper,
        config: cfg.clone(),
    };

    // 1. Native HTTP/2 gRPC server (:50055) with Reflection + Gzip
    let reflection_svc = tonic_reflection::server::Builder::configure()
        .register_encoded_file_descriptor_set(FILE_DESCRIPTOR_SET)
        .build_v1()?;

    let native_grpc_svc = AnalystDbServiceServer::new(svc_impl.clone())
        .max_encoding_message_size(64 * 1024 * 1024)
        .max_decoding_message_size(16 * 1024 * 1024)
        .accept_compressed(CompressionEncoding::Gzip)
        .send_compressed(CompressionEncoding::Gzip);

    let grpc_addr = cfg.grpc_addr;
    let grpc_handle = tokio::spawn(async move {
        info!(addr = %grpc_addr, "native gRPC server listening");
        if let Err(e) = TonicServer::builder()
            .add_service(reflection_svc)
            .add_service(native_grpc_svc)
            .serve_with_shutdown(grpc_addr, shutdown_signal())
            .await
        {
            error!(error = %e, "native gRPC server failed");
        }
    });

    // 2. HTTP Web + gRPC-Web + Media gateway (:8791 / :8790)
    let web_router = web::build_web_router(svc_impl);
    let web_listener = TcpListener::bind(cfg.web_addr).await?;
    info!(addr = %cfg.web_addr, "Web + gRPC-Web gateway listening");

    let web_handle = tokio::spawn(async move {
        if let Err(e) = axum::serve(web_listener, web_router)
            .with_graceful_shutdown(shutdown_signal())
            .await
        {
            error!(error = %e, "Web + gRPC-Web gateway failed");
        }
    });

    let _ = tokio::join!(grpc_handle, web_handle);
    info!("analyst-db-server stopped cleanly");
    Ok(())
}
