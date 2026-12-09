use crate::bridge::python_helper::PythonHelperBridge;
use crate::config::ServerConfig;
use crate::db::{reports, PgPool};
use crate::grpc::AnalystDbServiceImpl;
use crate::pb::v1::analyst_db_service_server::AnalystDbServiceServer;
use axum::extract::{Query, State};
use axum::http::{header, HeaderName, HeaderValue, Method, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::Router;
use serde::Deserialize;
use std::path::PathBuf;
use std::sync::Arc;
use tonic::codec::CompressionEncoding;
use tower::ServiceBuilder;
use tower_http::compression::CompressionLayer;
use tower_http::cors::{Any, CorsLayer};
use tower_http::services::{ServeDir, ServeFile};

#[derive(Clone)]
pub struct WebState {
    pub pool: PgPool,
    pub helper: Arc<PythonHelperBridge>,
    pub config: Arc<ServerConfig>,
}

fn is_valid_sha256(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_hexdigit())
}

#[derive(Deserialize)]
struct PdfQuery {
    sha: String,
}

#[derive(Deserialize)]
struct PageImageQuery {
    sha: String,
    page: Option<i32>,
    dpi: Option<i32>,
}

#[derive(Deserialize)]
struct CropImageQuery {
    sha: String,
    page: Option<i32>,
    x0: f32,
    y0: f32,
    x1: f32,
    y1: f32,
    dpi: Option<i32>,
}

async fn healthz() -> impl IntoResponse {
    (StatusCode::OK, "ok\n")
}

async fn serve_proto_schema(State(state): State<WebState>) -> Response {
    let proto_path = state
        .config
        .project_root
        .join("proto/analyst_db/v1/analyst_db.proto");
    match tokio::fs::read(&proto_path).await {
        Ok(bytes) => (
            StatusCode::OK,
            [(header::CONTENT_TYPE, "text/plain; charset=utf-8")],
            bytes,
        )
            .into_response(),
        Err(_) => (StatusCode::NOT_FOUND, "proto schema not found").into_response(),
    }
}

async fn serve_pdf(State(state): State<WebState>, Query(q): Query<PdfQuery>) -> Response {
    if !is_valid_sha256(&q.sha) {
        return (StatusCode::BAD_REQUEST, "invalid sha256").into_response();
    }
    let Ok(Some(rel_or_abs)) = reports::lookup_pdf_path(&state.pool, &q.sha).await else {
        return (StatusCode::NOT_FOUND, "pdf not found").into_response();
    };
    let root = match state.config.project_root.canonicalize() {
        Ok(r) => r,
        Err(_) => return (StatusCode::INTERNAL_SERVER_ERROR, "root error").into_response(),
    };
    let raw_path = PathBuf::from(&rel_or_abs);
    let candidate = if raw_path.is_absolute() {
        raw_path
    } else {
        root.join(raw_path)
    };
    let Ok(resolved) = candidate.canonicalize() else {
        return (StatusCode::NOT_FOUND, "pdf file missing").into_response();
    };
    if !resolved.starts_with(&root) || !resolved.is_file() {
        return (StatusCode::FORBIDDEN, "path out of scope").into_response();
    }

    match tokio::fs::read(&resolved).await {
        Ok(bytes) => (
            StatusCode::OK,
            [
                (header::CONTENT_TYPE, "application/pdf"),
                (header::CACHE_CONTROL, "public, max-age=86400"),
                (header::CONTENT_DISPOSITION, "inline"),
            ],
            bytes,
        )
            .into_response(),
        Err(_) => (StatusCode::INTERNAL_SERVER_ERROR, "pdf read failed").into_response(),
    }
}

async fn serve_page_image(
    State(state): State<WebState>,
    Query(q): Query<PageImageQuery>,
) -> Response {
    if !is_valid_sha256(&q.sha) {
        return (StatusCode::BAD_REQUEST, "invalid sha256").into_response();
    }
    let Ok(Some(pdf_path)) = reports::lookup_pdf_path(&state.pool, &q.sha).await else {
        return (StatusCode::NOT_FOUND, "pdf not found").into_response();
    };
    let page = q.page.unwrap_or(1);
    let dpi = q.dpi.unwrap_or(144);
    match state
        .helper
        .render_page_png(&q.sha, &pdf_path, page, dpi)
        .await
    {
        Ok(bytes) => (
            StatusCode::OK,
            [
                (header::CONTENT_TYPE, "image/png"),
                (header::CACHE_CONTROL, "public, max-age=86400"),
            ],
            bytes,
        )
            .into_response(),
        Err(e) => (StatusCode::BAD_GATEWAY, e).into_response(),
    }
}

async fn serve_crop_image(
    State(state): State<WebState>,
    Query(q): Query<CropImageQuery>,
) -> Response {
    if !is_valid_sha256(&q.sha) {
        return (StatusCode::BAD_REQUEST, "invalid sha256").into_response();
    }
    let Ok(Some(pdf_path)) = reports::lookup_pdf_path(&state.pool, &q.sha).await else {
        return (StatusCode::NOT_FOUND, "pdf not found").into_response();
    };
    let page = q.page.unwrap_or(1);
    let dpi = q.dpi.unwrap_or(180);
    match state
        .helper
        .render_crop_png(&q.sha, &pdf_path, page, q.x0, q.y0, q.x1, q.y1, dpi)
        .await
    {
        Ok(bytes) => (
            StatusCode::OK,
            [
                (header::CONTENT_TYPE, "image/png"),
                (header::CACHE_CONTROL, "public, max-age=86400"),
            ],
            bytes,
        )
            .into_response(),
        Err(e) => (StatusCode::BAD_GATEWAY, e).into_response(),
    }
}

pub fn build_web_router(svc_impl: AnalystDbServiceImpl) -> Router {
    let state = WebState {
        pool: svc_impl.pool.clone(),
        helper: svc_impl.helper.clone(),
        config: svc_impl.config.clone(),
    };

    let grpc_server = AnalystDbServiceServer::new(svc_impl)
        .max_encoding_message_size(64 * 1024 * 1024)
        .max_decoding_message_size(16 * 1024 * 1024)
        .accept_compressed(CompressionEncoding::Gzip)
        .send_compressed(CompressionEncoding::Gzip);

    let grpc_web_svc = ServiceBuilder::new()
        .layer(tonic_web::GrpcWebLayer::new())
        .service(grpc_server);

    let cors = CorsLayer::new()
        .allow_origin(Any)
        .allow_methods([Method::GET, Method::POST, Method::OPTIONS])
        .allow_headers([
            header::CONTENT_TYPE,
            header::ACCEPT,
            HeaderName::from_static("x-grpc-web"),
            HeaderName::from_static("x-user-agent"),
            HeaderName::from_static("grpc-timeout"),
            HeaderName::from_static("connect-protocol-version"),
            HeaderName::from_static("connect-timeout-ms"),
        ])
        .expose_headers([
            HeaderName::from_static("grpc-status"),
            HeaderName::from_static("grpc-message"),
            HeaderName::from_static("grpc-status-details-bin"),
            HeaderName::from_static("grpc-encoding"),
        ])
        .max_age(std::time::Duration::from_secs(3600));

    let media_router = Router::new()
        .route("/healthz", get(healthz))
        .route("/schema/analyst_db.proto", get(serve_proto_schema))
        .route("/media/pdf", get(serve_pdf))
        .route("/media/page-image", get(serve_page_image))
        .route("/media/crop-image", get(serve_crop_image))
        .with_state(state.clone());

    let static_dir = state.config.resolved_static_dir();
    let index_file = static_dir.join("index.html");
    let spa_service = ServeDir::new(&static_dir).fallback(ServeFile::new(index_file));

    Router::new()
        .route_service("/ima.analyst_db.v1.AnalystDbService/{*method}", grpc_web_svc)
        .merge(media_router)
        .merge(crate::fact_geometry::router(state.pool.clone(), state.config.clone()))
        .fallback_service(spa_service)
        .layer(CompressionLayer::new())
        .layer(cors)
        .layer(axum::middleware::map_response(
            |mut resp: axum::response::Response| async move {
                resp.headers_mut().insert(
                    header::X_CONTENT_TYPE_OPTIONS,
                    HeaderValue::from_static("nosniff"),
                );
                resp
            },
        ))
}
