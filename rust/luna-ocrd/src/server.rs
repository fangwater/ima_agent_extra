//! Axum HTTP router over Unix Domain Socket for `luna-ocrd`.

use std::sync::Arc;

use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::Deserialize;
use serde_json::json;

use crate::pool::{OcrPool, OcrPoolError};
use crate::sandbox::SandboxError;

/// Maximum raw image body accepted by `POST /recognize-bytes` (64 MiB).
pub const MAX_IMAGE_BYTES_BODY: usize = 64 * 1024 * 1024;

#[derive(Debug, Deserialize)]
pub struct RecognizePathRequest {
    pub path: String,
    #[serde(default)]
    pub region: Option<[f64; 4]>,
}

#[derive(Debug, Deserialize, Default)]
pub struct RecognizeBytesQuery {
    /// Optional comma-separated normalized box `x0,y0,x1,y1`.
    pub region: Option<String>,
}

pub fn build_router(pool: Arc<OcrPool>) -> Router {
    Router::new()
        .route("/health", get(handle_health))
        .route("/metrics", get(handle_metrics))
        .route(
            "/recognize",
            post(handle_recognize_path).layer(DefaultBodyLimit::max(1024 * 1024)),
        )
        .route(
            "/recognize-bytes",
            post(handle_recognize_bytes).layer(DefaultBodyLimit::max(MAX_IMAGE_BYTES_BODY)),
        )
        .with_state(pool)
}

async fn handle_health(State(pool): State<Arc<OcrPool>>) -> Response {
    let status = pool.health();
    let code = if status.draining {
        StatusCode::SERVICE_UNAVAILABLE
    } else {
        StatusCode::OK
    };
    (code, Json(status)).into_response()
}

async fn handle_metrics(State(pool): State<Arc<OcrPool>>) -> Response {
    (StatusCode::OK, Json(pool.metrics())).into_response()
}

fn error_response(err: OcrPoolError) -> Response {
    let code = match &err {
        OcrPoolError::Draining(_) => StatusCode::SERVICE_UNAVAILABLE,
        OcrPoolError::Sandbox(SandboxError::OutsideAllowedRoots(_)) => StatusCode::FORBIDDEN,
        OcrPoolError::Sandbox(SandboxError::NotFound(_)) => StatusCode::NOT_FOUND,
        OcrPoolError::Sandbox(SandboxError::InvalidPath(_))
        | OcrPoolError::Sandbox(SandboxError::NotAFile(_))
        | OcrPoolError::InvalidInput(_) => StatusCode::BAD_REQUEST,
        OcrPoolError::Internal(_) => StatusCode::INTERNAL_SERVER_ERROR,
    };
    (code, Json(json!({ "error": err.to_string() }))).into_response()
}

async fn handle_recognize_path(
    State(pool): State<Arc<OcrPool>>,
    Json(req): Json<RecognizePathRequest>,
) -> Response {
    match pool.recognize_path(req.path, req.region).await {
        Ok(resp) => (StatusCode::OK, Json(resp)).into_response(),
        Err(err) => error_response(err),
    }
}

fn parse_region_query(raw: &str) -> Result<[f64; 4], String> {
    let parts: Vec<&str> = raw.split(',').map(str::trim).collect();
    if parts.len() != 4 {
        return Err("region query must have 4 comma-separated numbers: x0,y0,x1,y1".to_string());
    }
    let mut vals = [0.0f64; 4];
    for (i, part) in parts.iter().enumerate() {
        vals[i] = part
            .parse::<f64>()
            .map_err(|_| format!("invalid float in region query: {part}"))?;
    }
    Ok(vals)
}

async fn handle_recognize_bytes(
    State(pool): State<Arc<OcrPool>>,
    Query(query): Query<RecognizeBytesQuery>,
    body: Bytes,
) -> Response {
    let region = match query.region {
        Some(ref raw) if !raw.is_empty() => match parse_region_query(raw) {
            Ok(r) => Some(r),
            Err(msg) => {
                return (StatusCode::BAD_REQUEST, Json(json!({ "error": msg }))).into_response();
            }
        },
        _ => None,
    };
    match pool.recognize_bytes(body.to_vec(), region).await {
        Ok(resp) => (StatusCode::OK, Json(resp)).into_response(),
        Err(err) => error_response(err),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_valid_and_rejects_bad_region_query() {
        assert_eq!(
            parse_region_query("0.1,0.2,0.8,0.9").unwrap(),
            [0.1, 0.2, 0.8, 0.9]
        );
        assert!(parse_region_query("0.1,0.2,0.8").is_err());
        assert!(parse_region_query("0.1,bad,0.8,0.9").is_err());
    }
}
