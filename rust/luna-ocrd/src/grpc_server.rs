//! Tonic gRPC server for cross-machine GPU/CPU OCR (`luna.ocr.v1.OcrService`).
#![allow(clippy::result_large_err)]

use std::sync::Arc;

use tonic::{Request, Response, Status};

use crate::pool::{OcrPool, OcrPoolError};
use crate::sandbox::SandboxError;

pub mod pb {
    tonic::include_proto!("luna.ocr.v1");
}

use pb::ocr_service_server::{OcrService, OcrServiceServer};
use pb::{
    GridTable as PbGridTable, HealthRequest, HealthResponse as PbHealthResponse,
    HorizontalTable as PbHorizontalTable, MetricsRequest, MetricsResponse as PbMetricsResponse,
    OcrLine as PbOcrLine, Point2D, RecognizeBytesRequest, RecognizeResponse as PbRecognizeResponse,
};

/// Maximum gRPC message size (64 MiB) matching HTTP `/recognize-bytes`.
pub const MAX_GRPC_MESSAGE_BYTES: usize = 64 * 1024 * 1024;
pub const AUTH_HEADER: &str = "x-luna-ocr-token";

pub struct GrpcOcrService {
    pool: Arc<OcrPool>,
    auth_token: Option<String>,
}

impl GrpcOcrService {
    pub fn new(pool: Arc<OcrPool>, auth_token: Option<String>) -> Self {
        Self { pool, auth_token }
    }

    pub fn into_server(self) -> OcrServiceServer<Self> {
        OcrServiceServer::new(self)
            .max_decoding_message_size(MAX_GRPC_MESSAGE_BYTES)
            .max_encoding_message_size(MAX_GRPC_MESSAGE_BYTES)
    }

    fn check_auth<T>(&self, req: &Request<T>) -> Result<(), Status> {
        let Some(ref expected) = self.auth_token else {
            return Ok(());
        };
        let Some(got) = req.metadata().get(AUTH_HEADER).and_then(|v| v.to_str().ok()) else {
            return Err(Status::unauthenticated("missing x-luna-ocr-token metadata"));
        };
        if constant_time_eq(got.as_bytes(), expected.as_bytes()) {
            Ok(())
        } else {
            Err(Status::unauthenticated("invalid x-luna-ocr-token metadata"))
        }
    }
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn map_pool_err(err: OcrPoolError) -> Status {
    match err {
        OcrPoolError::Draining(m) => Status::unavailable(m),
        OcrPoolError::Sandbox(SandboxError::OutsideAllowedRoots(m)) => Status::permission_denied(m),
        OcrPoolError::Sandbox(SandboxError::NotFound(m)) => Status::not_found(m),
        OcrPoolError::Sandbox(SandboxError::InvalidPath(m))
        | OcrPoolError::Sandbox(SandboxError::NotAFile(m))
        | OcrPoolError::InvalidInput(m) => Status::invalid_argument(m),
        OcrPoolError::Internal(m) => Status::internal(m),
    }
}

#[tonic::async_trait]
impl OcrService for GrpcOcrService {
    async fn health(
        &self,
        _request: Request<HealthRequest>,
    ) -> Result<Response<PbHealthResponse>, Status> {
        let h = self.pool.health();
        Ok(Response::new(PbHealthResponse {
            status: h.status,
            draining: h.draining,
            workers: h.workers as u32,
            det_workers: h.det_workers as u32,
            in_flight: h.in_flight as u32,
            rss_mb: h.rss_mb,
            models_loaded: h.models_loaded,
            cuda_devices: h.cuda_devices,
        }))
    }

    async fn metrics(
        &self,
        request: Request<MetricsRequest>,
    ) -> Result<Response<PbMetricsResponse>, Status> {
        self.check_auth(&request)?;
        let m = self.pool.metrics();
        Ok(Response::new(PbMetricsResponse {
            in_flight: m.in_flight as u32,
            completed: m.completed,
            errors: m.errors,
            avg_ms: m.avg_ms,
            rss_mb: m.rss_mb,
            worker_threads: m.worker_threads as u32,
            cuda_devices: m.cuda_devices,
        }))
    }

    async fn recognize_bytes(
        &self,
        request: Request<RecognizeBytesRequest>,
    ) -> Result<Response<PbRecognizeResponse>, Status> {
        self.check_auth(&request)?;
        let req = request.into_inner();
        let region = req.region.map(|r| [r.x0, r.y0, r.x1, r.y1]);
        let resp = self
            .pool
            .recognize_bytes(req.image_bytes, region)
            .await
            .map_err(map_pool_err)?;

        let lines = resp
            .lines
            .into_iter()
            .map(|l| PbOcrLine {
                points: l
                    .points
                    .into_iter()
                    .map(|p| Point2D { x: p[0], y: p[1] })
                    .collect(),
                text: l.text,
                confidence: l.confidence,
            })
            .collect();

        let grids = resp
            .grids
            .into_iter()
            .map(|g| PbGridTable {
                bbox: g.bbox.to_vec(),
                xs: g.xs,
                ys: g.ys,
            })
            .collect();

        let h_tables = resp
            .h_tables
            .into_iter()
            .map(|h| PbHorizontalTable {
                bbox: h.bbox.to_vec(),
                ys: h.ys,
            })
            .collect();

        Ok(Response::new(PbRecognizeResponse {
            width: resp.width.unwrap_or(0) as u32,
            height: resp.height.unwrap_or(0) as u32,
            lines,
            grids,
            h_tables,
        }))
    }
}
