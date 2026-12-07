"""Native gRPC + Protobuf Python client for the IMA Commodity Analyst Database.

Example:
    from sdk.python.ima_analyst_db import AnalystDbClient

    with AnalystDbClient("127.0.0.1:50055") as client:
        ov = client.get_overview()
        print(ov.stats.runs, len(ov.products))
        for pt in client.iter_factor_series(products=["铜"], date_from="2026-01-01"):
            print(pt.report_date, pt.rating_ewm_20, pt.gate_long)
"""
from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
import sys
from typing import Any

import grpc

_PB_ROOT = str((Path(__file__).resolve().parent / "pb"))
if _PB_ROOT not in sys.path:
    sys.path.insert(0, _PB_ROOT)

from analyst_db.v1 import analyst_db_pb2 as pb  # noqa: E402
from analyst_db.v1 import analyst_db_pb2_grpc as pb_grpc  # noqa: E402


def _parse_scope(status_scope: str | int) -> int:
    if isinstance(status_scope, int):
        return status_scope
    low = (status_scope or "all").strip().lower()
    if low in {"verified", "admitted"}:
        return pb.STATUS_SCOPE_VERIFIED
    return pb.STATUS_SCOPE_ALL


class AnalystDbClient:
    """Thin, zero-overhead gRPC client wrapping `ima.analyst_db.v1.AnalystDbService`."""

    def __init__(
        self,
        target: str = "127.0.0.1:50055",
        *,
        timeout: float = 30.0,
        max_message_mb: int = 64,
        compression: grpc.Compression = grpc.Compression.Gzip,
    ) -> None:
        max_bytes = max(4, int(max_message_mb)) * 1024 * 1024
        options = [
            ("grpc.max_receive_message_length", max_bytes),
            ("grpc.max_send_message_length", 16 * 1024 * 1024),
        ]
        self.target = target
        self.timeout = timeout
        self.channel = grpc.insecure_channel(
            target, options=options, compression=compression
        )
        self.stub = pb_grpc.AnalystDbServiceStub(self.channel)

    def close(self) -> None:
        self.channel.close()

    def __enter__(self) -> "AnalystDbClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # -- 1. Overview -----------------------------------------------------------

    def get_overview(self, *, timeout: float | None = None) -> pb.GetOverviewResponse:
        return self.stub.GetOverview(
            pb.GetOverviewRequest(), timeout=timeout or self.timeout
        )

    # -- 2. Product Matrix & Daily Factor Series -------------------------------

    def get_product_grid(
        self,
        *,
        status_scope: str | int = "all",
        date_from: str = "",
        date_to: str = "",
        products: list[str] | None = None,
        as_of_available_at: str = "",
        timeout: float | None = None,
    ) -> pb.GetProductGridResponse:
        req = pb.GetProductGridRequest(
            status_scope=_parse_scope(status_scope),
            date_from=date_from,
            date_to=date_to,
            products=products or [],
            as_of_available_at=as_of_available_at,
        )
        return self.stub.GetProductGrid(req, timeout=timeout or self.timeout)

    def get_product_series(
        self,
        product: str,
        *,
        status_scope: str | int = "all",
        date_from: str = "",
        date_to: str = "",
        as_of_available_at: str = "",
        timeout: float | None = None,
    ) -> pb.GetProductSeriesResponse:
        req = pb.GetProductSeriesRequest(
            product=product,
            status_scope=_parse_scope(status_scope),
            date_from=date_from,
            date_to=date_to,
            as_of_available_at=as_of_available_at,
        )
        return self.stub.GetProductSeries(req, timeout=timeout or self.timeout)

    def get_product_day_detail(
        self,
        product: str,
        report_date: str,
        *,
        status_scope: str | int = "all",
        include_raw_views: bool = False,
        timeout: float | None = None,
    ) -> pb.GetProductDayDetailResponse:
        req = pb.GetProductDayDetailRequest(
            product=product,
            report_date=report_date,
            status_scope=_parse_scope(status_scope),
            include_raw_views=include_raw_views,
        )
        return self.stub.GetProductDayDetail(req, timeout=timeout or self.timeout)

    def iter_factor_series(
        self,
        *,
        status_scope: str | int = "all",
        products: list[str] | None = None,
        date_from: str = "",
        date_to: str = "",
        as_of_available_at: str = "",
        timeout: float | None = None,
    ) -> Iterator[pb.FactorSeriesPoint]:
        req = pb.StreamFactorSeriesRequest(
            status_scope=_parse_scope(status_scope),
            products=products or [],
            date_from=date_from,
            date_to=date_to,
            as_of_available_at=as_of_available_at,
        )
        yield from self.stub.StreamFactorSeries(req, timeout=timeout or max(self.timeout, 120.0))

    # -- 3. Institutions & Analysts --------------------------------------------

    def list_institutions(
        self,
        *,
        query: str = "",
        product: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 50,
        offset: int = 0,
        timeout: float | None = None,
    ) -> pb.ListInstitutionsResponse:
        req = pb.ListInstitutionsRequest(
            query=query,
            product=product,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        return self.stub.ListInstitutions(req, timeout=timeout or self.timeout)

    def list_analysts(
        self,
        *,
        query: str = "",
        institution: str = "",
        product: str = "",
        date_from: str = "",
        date_to: str = "",
        limit: int = 50,
        offset: int = 0,
        timeout: float | None = None,
    ) -> pb.ListAnalystsResponse:
        req = pb.ListAnalystsRequest(
            query=query,
            institution=institution,
            product=product,
            date_from=date_from,
            date_to=date_to,
            limit=limit,
            offset=offset,
        )
        return self.stub.ListAnalysts(req, timeout=timeout or self.timeout)

    def get_analyst_profile(
        self,
        *,
        institution: str = "",
        analyst_name: str = "",
        analyst_cert: str = "",
        product: str = "",
        date_from: str = "",
        date_to: str = "",
        recent_reports_limit: int = 30,
        recent_views_limit: int = 60,
        timeout: float | None = None,
    ) -> pb.GetAnalystProfileResponse:
        req = pb.GetAnalystProfileRequest(
            institution=institution,
            analyst_name=analyst_name,
            analyst_cert=analyst_cert,
            product=product,
            date_from=date_from,
            date_to=date_to,
            recent_reports_limit=recent_reports_limit,
            recent_views_limit=recent_views_limit,
        )
        return self.stub.GetAnalystProfile(req, timeout=timeout or self.timeout)

    # -- 4. Reports, Views & Facts (PIT-Safe) ----------------------------------

    def list_reports(
        self,
        *,
        product: str = "",
        institution: str = "",
        analyst_name: str = "",
        date_from: str = "",
        date_to: str = "",
        as_of_available_at: str = "",
        query: str = "",
        has_views: bool = False,
        has_facts: bool = False,
        sort: str = "date_desc",
        limit: int = 50,
        offset: int = 0,
        timeout: float | None = None,
    ) -> pb.ListReportsResponse:
        req = pb.ListReportsRequest(
            product=product,
            institution=institution,
            analyst_name=analyst_name,
            date_from=date_from,
            date_to=date_to,
            as_of_available_at=as_of_available_at,
            query=query,
            has_views=has_views,
            has_facts=has_facts,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        return self.stub.ListReports(req, timeout=timeout or self.timeout)

    def get_report_detail(
        self,
        *,
        pdf_sha256: str = "",
        run_id: str = "",
        timeout: float | None = None,
    ) -> pb.GetReportDetailResponse:
        req = pb.GetReportDetailRequest(pdf_sha256=pdf_sha256, run_id=run_id)
        return self.stub.GetReportDetail(req, timeout=timeout or self.timeout)

    def query_views(
        self,
        *,
        product: str = "",
        institution: str = "",
        analyst_name: str = "",
        price_implication: str = "",
        horizon_bucket: str = "",
        horizon_group: str = "",
        time_reference_role: str = "",
        time_granularity: str = "",
        report_product: str = "",
        conviction: str = "",
        strategy_action: str = "",
        review_status: str = "",
        date_from: str = "",
        date_to: str = "",
        as_of_available_at: str = "",
        query: str = "",
        limit: int = 100,
        offset: int = 0,
        timeout: float | None = None,
    ) -> pb.QueryViewsResponse:
        req = pb.QueryViewsRequest(
            product=product,
            institution=institution,
            analyst_name=analyst_name,
            price_implication=price_implication,
            horizon_bucket=horizon_bucket,
            horizon_group=horizon_group,
            time_reference_role=time_reference_role,
            time_granularity=time_granularity,
            report_product=report_product,
            conviction=conviction,
            strategy_action=strategy_action,
            review_status=review_status,
            date_from=date_from,
            date_to=date_to,
            as_of_available_at=as_of_available_at,
            query=query,
            limit=limit,
            offset=offset,
        )
        return self.stub.QueryViews(req, timeout=timeout or self.timeout)

    def iter_views(
        self,
        *,
        product: str = "",
        institution: str = "",
        analyst_name: str = "",
        price_implication: str = "",
        horizon_bucket: str = "",
        horizon_group: str = "",
        time_reference_role: str = "",
        time_granularity: str = "",
        report_product: str = "",
        conviction: str = "",
        strategy_action: str = "",
        review_status: str = "",
        date_from: str = "",
        date_to: str = "",
        as_of_available_at: str = "",
        query: str = "",
        limit: int = 50_000,
        offset: int = 0,
        timeout: float | None = None,
    ) -> Iterator[pb.ViewItem]:
        req = pb.QueryViewsRequest(
            product=product,
            institution=institution,
            analyst_name=analyst_name,
            price_implication=price_implication,
            horizon_bucket=horizon_bucket,
            horizon_group=horizon_group,
            time_reference_role=time_reference_role,
            time_granularity=time_granularity,
            report_product=report_product,
            conviction=conviction,
            strategy_action=strategy_action,
            review_status=review_status,
            date_from=date_from,
            date_to=date_to,
            as_of_available_at=as_of_available_at,
            query=query,
            limit=limit,
            offset=offset,
        )
        yield from self.stub.StreamViews(req, timeout=timeout or max(self.timeout, 120.0))

    def query_facts(
        self,
        *,
        canonical_product: str = "",
        canonical_metric: str = "",
        metric_category: str = "",
        institution: str = "",
        review_status: str = "",
        date_from: str = "",
        date_to: str = "",
        as_of_available_at: str = "",
        query: str = "",
        limit: int = 100,
        offset: int = 0,
        timeout: float | None = None,
    ) -> pb.QueryFactsResponse:
        req = pb.QueryFactsRequest(
            canonical_product=canonical_product,
            canonical_metric=canonical_metric,
            metric_category=metric_category,
            institution=institution,
            review_status=review_status,
            date_from=date_from,
            date_to=date_to,
            as_of_available_at=as_of_available_at,
            query=query,
            limit=limit,
            offset=offset,
        )
        return self.stub.QueryFacts(req, timeout=timeout or self.timeout)

    def iter_facts(
        self,
        *,
        canonical_product: str = "",
        canonical_metric: str = "",
        metric_category: str = "",
        institution: str = "",
        review_status: str = "",
        date_from: str = "",
        date_to: str = "",
        as_of_available_at: str = "",
        query: str = "",
        limit: int = 50_000,
        offset: int = 0,
        timeout: float | None = None,
    ) -> Iterator[pb.FactItem]:
        req = pb.QueryFactsRequest(
            canonical_product=canonical_product,
            canonical_metric=canonical_metric,
            metric_category=metric_category,
            institution=institution,
            review_status=review_status,
            date_from=date_from,
            date_to=date_to,
            as_of_available_at=as_of_available_at,
            query=query,
            limit=limit,
            offset=offset,
        )
        yield from self.stub.StreamFacts(req, timeout=timeout or max(self.timeout, 120.0))

    # -- 5. NHCI & IMA Ops -----------------------------------------------------

    def get_nhci_backtest(
        self, window_days: int = 20, *, timeout: float | None = None
    ) -> pb.GetNhciBacktestResponse:
        return self.stub.GetNhciBacktest(
            pb.GetNhciBacktestRequest(window_days=window_days),
            timeout=timeout or max(self.timeout, 60.0),
        )

    def get_ima_session_status(
        self, *, timeout: float | None = None
    ) -> pb.GetImaSessionStatusResponse:
        return self.stub.GetImaSessionStatus(
            pb.GetImaSessionStatusRequest(), timeout=timeout or self.timeout
        )
