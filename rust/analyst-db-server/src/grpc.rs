use crate::bridge::ima::call_ima_controller;
use crate::bridge::python_helper::PythonHelperBridge;
use crate::config::ServerConfig;
use crate::db::{analysts, matrix, overview, reports, views_facts, PgPool};
use crate::pb::v1::analyst_db_service_server::AnalystDbService;
use crate::pb::v1::{
    FactItem, FactorSeriesPoint, GetAnalystProfileRequest, GetAnalystProfileResponse,
    GetImaSessionStatusRequest, GetImaSessionStatusResponse, GetNhciBacktestRequest,
    GetNhciBacktestResponse, GetOverviewRequest, GetOverviewResponse, GetProductDayDetailRequest,
    GetProductDayDetailResponse, GetProductGridRequest, GetProductGridResponse,
    GetProductSeriesRequest, GetProductSeriesResponse, GetReportDetailRequest,
    GetReportDetailResponse, ListAnalystsRequest, ListAnalystsResponse, ListInstitutionsRequest,
    ListInstitutionsResponse, ListReportsRequest, ListReportsResponse, QueryFactsRequest,
    QueryFactsResponse, QueryViewsRequest, QueryViewsResponse, StreamFactorSeriesRequest,
    TriggerImaActionRequest, ViewItem,
};
use std::pin::Pin;
use std::sync::Arc;
use tokio::sync::mpsc;
use tokio_stream::wrappers::ReceiverStream;
use tokio_stream::Stream;
use tonic::{Request, Response, Status};

#[derive(Clone)]
pub struct AnalystDbServiceImpl {
    pub pool: PgPool,
    pub helper: Arc<PythonHelperBridge>,
    pub config: Arc<ServerConfig>,
}

type BoxStream<T> = Pin<Box<dyn Stream<Item = Result<T, Status>> + Send + 'static>>;

#[tonic::async_trait]
impl AnalystDbService for AnalystDbServiceImpl {
    type StreamFactorSeriesStream = BoxStream<FactorSeriesPoint>;
    type StreamViewsStream = BoxStream<ViewItem>;
    type StreamFactsStream = BoxStream<FactItem>;

    async fn get_overview(
        &self,
        _request: Request<GetOverviewRequest>,
    ) -> Result<Response<GetOverviewResponse>, Status> {
        let resp = overview::fetch_overview(&self.pool).await?;
        Ok(Response::new(resp))
    }

    async fn get_product_grid(
        &self,
        request: Request<GetProductGridRequest>,
    ) -> Result<Response<GetProductGridResponse>, Status> {
        let resp = matrix::fetch_product_grid(&self.pool, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn get_product_series(
        &self,
        request: Request<GetProductSeriesRequest>,
    ) -> Result<Response<GetProductSeriesResponse>, Status> {
        let resp = matrix::fetch_product_series(&self.pool, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn get_product_day_detail(
        &self,
        request: Request<GetProductDayDetailRequest>,
    ) -> Result<Response<GetProductDayDetailResponse>, Status> {
        let resp = matrix::fetch_product_day_detail(&self.pool, &self.helper, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn stream_factor_series(
        &self,
        request: Request<StreamFactorSeriesRequest>,
    ) -> Result<Response<Self::StreamFactorSeriesStream>, Status> {
        let req = request.into_inner();
        let pool = self.pool.clone();
        let (tx, rx) = mpsc::channel(256);

        tokio::spawn(async move {
            match matrix::fetch_stream_factor_points(&pool, &req).await {
                Ok(points) => {
                    for pt in points {
                        if tx.send(Ok(pt)).await.is_err() {
                            break;
                        }
                    }
                }
                Err(status) => {
                    let _ = tx.send(Err(status)).await;
                }
            }
        });

        Ok(Response::new(Box::pin(ReceiverStream::new(rx))))
    }

    async fn list_institutions(
        &self,
        request: Request<ListInstitutionsRequest>,
    ) -> Result<Response<ListInstitutionsResponse>, Status> {
        let resp = analysts::fetch_institutions(&self.pool, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn list_analysts(
        &self,
        request: Request<ListAnalystsRequest>,
    ) -> Result<Response<ListAnalystsResponse>, Status> {
        let resp = analysts::fetch_analysts(&self.pool, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn get_analyst_profile(
        &self,
        request: Request<GetAnalystProfileRequest>,
    ) -> Result<Response<GetAnalystProfileResponse>, Status> {
        let resp = analysts::fetch_analyst_profile(&self.pool, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn list_reports(
        &self,
        request: Request<ListReportsRequest>,
    ) -> Result<Response<ListReportsResponse>, Status> {
        let resp = reports::fetch_reports(&self.pool, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn get_report_detail(
        &self,
        request: Request<GetReportDetailRequest>,
    ) -> Result<Response<GetReportDetailResponse>, Status> {
        let resp = reports::fetch_report_detail(&self.pool, request.get_ref()).await?;
        Ok(Response::new(resp))
    }

    async fn query_views(
        &self,
        request: Request<QueryViewsRequest>,
    ) -> Result<Response<QueryViewsResponse>, Status> {
        let resp = views_facts::query_views_batch(&self.pool, request.get_ref(), 500).await?;
        Ok(Response::new(resp))
    }

    async fn stream_views(
        &self,
        request: Request<QueryViewsRequest>,
    ) -> Result<Response<Self::StreamViewsStream>, Status> {
        let mut req = request.into_inner();
        let max_total = if req.limit <= 0 {
            50_000
        } else {
            (req.limit as i64).min(200_000)
        };
        let pool = self.pool.clone();
        let (tx, rx) = mpsc::channel(256);

        tokio::spawn(async move {
            let mut sent = 0i64;
            let mut offset = req.offset.max(0);
            let page_size = 1000i32;

            while sent < max_total {
                let remaining = (max_total - sent).min(page_size as i64) as i32;
                req.limit = remaining;
                req.offset = offset;
                match views_facts::query_views_batch(&pool, &req, 2000).await {
                    Ok(batch) => {
                        let count = batch.views.len() as i64;
                        for item in batch.views {
                            if tx.send(Ok(item)).await.is_err() {
                                return;
                            }
                            sent += 1;
                        }
                        if !batch.has_more || count == 0 {
                            break;
                        }
                        offset += count as i32;
                    }
                    Err(st) => {
                        let _ = tx.send(Err(st)).await;
                        return;
                    }
                }
            }
        });

        Ok(Response::new(Box::pin(ReceiverStream::new(rx))))
    }

    async fn query_facts(
        &self,
        request: Request<QueryFactsRequest>,
    ) -> Result<Response<QueryFactsResponse>, Status> {
        let resp = views_facts::query_facts_batch(&self.pool, request.get_ref(), 500).await?;
        Ok(Response::new(resp))
    }

    async fn stream_facts(
        &self,
        request: Request<QueryFactsRequest>,
    ) -> Result<Response<Self::StreamFactsStream>, Status> {
        let mut req = request.into_inner();
        let max_total = if req.limit <= 0 {
            50_000
        } else {
            (req.limit as i64).min(200_000)
        };
        let pool = self.pool.clone();
        let (tx, rx) = mpsc::channel(256);

        tokio::spawn(async move {
            let mut sent = 0i64;
            let mut offset = req.offset.max(0);
            let page_size = 1000i32;

            while sent < max_total {
                let remaining = (max_total - sent).min(page_size as i64) as i32;
                req.limit = remaining;
                req.offset = offset;
                match views_facts::query_facts_batch(&pool, &req, 2000).await {
                    Ok(batch) => {
                        let count = batch.facts.len() as i64;
                        for item in batch.facts {
                            if tx.send(Ok(item)).await.is_err() {
                                return;
                            }
                            sent += 1;
                        }
                        if !batch.has_more || count == 0 {
                            break;
                        }
                        offset += count as i32;
                    }
                    Err(st) => {
                        let _ = tx.send(Err(st)).await;
                        return;
                    }
                }
            }
        });

        Ok(Response::new(Box::pin(ReceiverStream::new(rx))))
    }

    async fn get_nhci_backtest(
        &self,
        request: Request<GetNhciBacktestRequest>,
    ) -> Result<Response<GetNhciBacktestResponse>, Status> {
        let w = request.get_ref().window_days;
        let resp = self.helper.compute_nhci_backtest(w).await?;
        Ok(Response::new(resp))
    }

    async fn get_ima_session_status(
        &self,
        _request: Request<GetImaSessionStatusRequest>,
    ) -> Result<Response<GetImaSessionStatusResponse>, Status> {
        let sock = self.config.resolved_ima_socket();
        let resp = call_ima_controller(&sock, "sync_status", false).await?;
        Ok(Response::new(resp))
    }

    async fn trigger_ima_action(
        &self,
        request: Request<TriggerImaActionRequest>,
    ) -> Result<Response<GetImaSessionStatusResponse>, Status> {
        let req = request.into_inner();
        let sock = self.config.resolved_ima_socket();
        let resp = call_ima_controller(&sock, req.action.trim(), req.refresh).await?;
        Ok(Response::new(resp))
    }
}
