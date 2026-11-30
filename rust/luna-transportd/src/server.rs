use std::sync::Arc;

use axum::extract::{DefaultBodyLimit, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::json;

use crate::diagnostic::TransportDiagnostic;
use crate::payload::StructuredRequest;
use crate::scheduler::TransportPool;

pub fn build_router(pool: Arc<TransportPool>) -> Router {
    Router::new()
        .route("/health", get(handle_health))
        .route("/metrics", get(handle_metrics))
        .route(
            "/v1/structured",
            post(handle_structured).layer(DefaultBodyLimit::max(16 * 1024 * 1024)),
        )
        .with_state(pool)
}

async fn handle_health(State(pool): State<Arc<TransportPool>>) -> Response {
    let status = pool.health();
    let code = if status.draining {
        StatusCode::SERVICE_UNAVAILABLE
    } else {
        StatusCode::OK
    };
    (code, Json(status)).into_response()
}

async fn handle_metrics(State(pool): State<Arc<TransportPool>>) -> Response {
    (StatusCode::OK, Json(pool.metrics())).into_response()
}

async fn handle_structured(
    State(pool): State<Arc<TransportPool>>,
    Json(req): Json<StructuredRequest>,
) -> Response {
    if pool.is_draining() {
        let diag = TransportDiagnostic::transport_error(req.forbid_tools, "server_error");
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({
                "ok": false,
                "draining": true,
                "attempts": 0,
                "latency_ms": 0,
                "diagnostic": diag,
            })),
        )
            .into_response();
    }

    match pool.execute_structured(req).await {
        Ok(resp) => {
            let code = if resp.ok {
                StatusCode::OK
            } else {
                match resp.diagnostic.category.as_str() {
                    "timeout" => StatusCode::GATEWAY_TIMEOUT,
                    "rate_or_quota_rejected" => StatusCode::TOO_MANY_REQUESTS,
                    "schema_rejected" | "model_rejected" | "context_limit_rejected" => {
                        StatusCode::BAD_REQUEST
                    }
                    "authentication_rejected" => StatusCode::UNAUTHORIZED,
                    _ => StatusCode::BAD_GATEWAY,
                }
            };
            (code, Json(resp)).into_response()
        }
        Err((status_u16, err_json)) => {
            let code = StatusCode::from_u16(status_u16).unwrap_or(StatusCode::BAD_REQUEST);
            (code, Json(err_json)).into_response()
        }
    }
}
