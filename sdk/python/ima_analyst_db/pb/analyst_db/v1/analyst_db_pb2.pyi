from google.protobuf.internal import containers as _containers
from google.protobuf.internal import enum_type_wrapper as _enum_type_wrapper
from google.protobuf import descriptor as _descriptor
from google.protobuf import message as _message
from collections.abc import Iterable as _Iterable, Mapping as _Mapping
from typing import ClassVar as _ClassVar, Optional as _Optional, Union as _Union

DESCRIPTOR: _descriptor.FileDescriptor

class StatusScope(int, metaclass=_enum_type_wrapper.EnumTypeWrapper):
    __slots__ = ()
    STATUS_SCOPE_UNSPECIFIED: _ClassVar[StatusScope]
    STATUS_SCOPE_ALL: _ClassVar[StatusScope]
    STATUS_SCOPE_VERIFIED: _ClassVar[StatusScope]
STATUS_SCOPE_UNSPECIFIED: StatusScope
STATUS_SCOPE_ALL: StatusScope
STATUS_SCOPE_VERIFIED: StatusScope

class BBox(_message.Message):
    __slots__ = ("x0", "y0", "x1", "y1")
    X0_FIELD_NUMBER: _ClassVar[int]
    Y0_FIELD_NUMBER: _ClassVar[int]
    X1_FIELD_NUMBER: _ClassVar[int]
    Y1_FIELD_NUMBER: _ClassVar[int]
    x0: float
    y0: float
    x1: float
    y1: float
    def __init__(self, x0: _Optional[float] = ..., y0: _Optional[float] = ..., x1: _Optional[float] = ..., y1: _Optional[float] = ...) -> None: ...

class Evidence(_message.Message):
    __slots__ = ("source_kind", "block_ids", "bboxes", "option_order")
    SOURCE_KIND_FIELD_NUMBER: _ClassVar[int]
    BLOCK_IDS_FIELD_NUMBER: _ClassVar[int]
    BBOXES_FIELD_NUMBER: _ClassVar[int]
    OPTION_ORDER_FIELD_NUMBER: _ClassVar[int]
    source_kind: str
    block_ids: _containers.RepeatedScalarFieldContainer[str]
    bboxes: _containers.RepeatedCompositeFieldContainer[BBox]
    option_order: OptionOrder
    def __init__(self, source_kind: _Optional[str] = ..., block_ids: _Optional[_Iterable[str]] = ..., bboxes: _Optional[_Iterable[_Union[BBox, _Mapping]]] = ..., option_order: _Optional[_Union[OptionOrder, _Mapping]] = ...) -> None: ...

class OptionOrder(_message.Message):
    __slots__ = ("symbol", "delivery", "right", "strike_text", "order_side", "exchange", "printed_token", "printed_order_verb", "normalized_contract", "rule_version")
    SYMBOL_FIELD_NUMBER: _ClassVar[int]
    DELIVERY_FIELD_NUMBER: _ClassVar[int]
    RIGHT_FIELD_NUMBER: _ClassVar[int]
    STRIKE_TEXT_FIELD_NUMBER: _ClassVar[int]
    ORDER_SIDE_FIELD_NUMBER: _ClassVar[int]
    EXCHANGE_FIELD_NUMBER: _ClassVar[int]
    PRINTED_TOKEN_FIELD_NUMBER: _ClassVar[int]
    PRINTED_ORDER_VERB_FIELD_NUMBER: _ClassVar[int]
    NORMALIZED_CONTRACT_FIELD_NUMBER: _ClassVar[int]
    RULE_VERSION_FIELD_NUMBER: _ClassVar[int]
    symbol: str
    delivery: str
    right: str
    strike_text: str
    order_side: str
    exchange: str
    printed_token: str
    printed_order_verb: str
    normalized_contract: str
    rule_version: str
    def __init__(self, symbol: _Optional[str] = ..., delivery: _Optional[str] = ..., right: _Optional[str] = ..., strike_text: _Optional[str] = ..., order_side: _Optional[str] = ..., exchange: _Optional[str] = ..., printed_token: _Optional[str] = ..., printed_order_verb: _Optional[str] = ..., normalized_contract: _Optional[str] = ..., rule_version: _Optional[str] = ...) -> None: ...

class GetOverviewRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class OverviewStats(_message.Message):
    __slots__ = ("runs", "facts_total", "facts_verified", "facts_code_validated", "facts_admitted", "views_total", "views_verified", "views_code_validated", "views_admitted", "total_calls", "total_input_tokens", "total_cached_tokens", "institutions_count", "analysts_count", "min_report_date", "max_report_date", "latest_run_updated_at", "stats_updated_at", "live_runs")
    RUNS_FIELD_NUMBER: _ClassVar[int]
    FACTS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    FACTS_VERIFIED_FIELD_NUMBER: _ClassVar[int]
    FACTS_CODE_VALIDATED_FIELD_NUMBER: _ClassVar[int]
    FACTS_ADMITTED_FIELD_NUMBER: _ClassVar[int]
    VIEWS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    VIEWS_VERIFIED_FIELD_NUMBER: _ClassVar[int]
    VIEWS_CODE_VALIDATED_FIELD_NUMBER: _ClassVar[int]
    VIEWS_ADMITTED_FIELD_NUMBER: _ClassVar[int]
    TOTAL_CALLS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_INPUT_TOKENS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_CACHED_TOKENS_FIELD_NUMBER: _ClassVar[int]
    INSTITUTIONS_COUNT_FIELD_NUMBER: _ClassVar[int]
    ANALYSTS_COUNT_FIELD_NUMBER: _ClassVar[int]
    MIN_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    MAX_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    LATEST_RUN_UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    STATS_UPDATED_AT_FIELD_NUMBER: _ClassVar[int]
    LIVE_RUNS_FIELD_NUMBER: _ClassVar[int]
    runs: int
    facts_total: int
    facts_verified: int
    facts_code_validated: int
    facts_admitted: int
    views_total: int
    views_verified: int
    views_code_validated: int
    views_admitted: int
    total_calls: int
    total_input_tokens: int
    total_cached_tokens: int
    institutions_count: int
    analysts_count: int
    min_report_date: str
    max_report_date: str
    latest_run_updated_at: str
    stats_updated_at: str
    live_runs: int
    def __init__(self, runs: _Optional[int] = ..., facts_total: _Optional[int] = ..., facts_verified: _Optional[int] = ..., facts_code_validated: _Optional[int] = ..., facts_admitted: _Optional[int] = ..., views_total: _Optional[int] = ..., views_verified: _Optional[int] = ..., views_code_validated: _Optional[int] = ..., views_admitted: _Optional[int] = ..., total_calls: _Optional[int] = ..., total_input_tokens: _Optional[int] = ..., total_cached_tokens: _Optional[int] = ..., institutions_count: _Optional[int] = ..., analysts_count: _Optional[int] = ..., min_report_date: _Optional[str] = ..., max_report_date: _Optional[str] = ..., latest_run_updated_at: _Optional[str] = ..., stats_updated_at: _Optional[str] = ..., live_runs: _Optional[int] = ...) -> None: ...

class ProductCoverageItem(_message.Message):
    __slots__ = ("product", "catalog_total", "processed_count", "institution_count", "catalog_institution_count", "institutions", "run_count")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    CATALOG_TOTAL_FIELD_NUMBER: _ClassVar[int]
    PROCESSED_COUNT_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_COUNT_FIELD_NUMBER: _ClassVar[int]
    CATALOG_INSTITUTION_COUNT_FIELD_NUMBER: _ClassVar[int]
    INSTITUTIONS_FIELD_NUMBER: _ClassVar[int]
    RUN_COUNT_FIELD_NUMBER: _ClassVar[int]
    product: str
    catalog_total: int
    processed_count: int
    institution_count: int
    catalog_institution_count: int
    institutions: _containers.RepeatedScalarFieldContainer[str]
    run_count: int
    def __init__(self, product: _Optional[str] = ..., catalog_total: _Optional[int] = ..., processed_count: _Optional[int] = ..., institution_count: _Optional[int] = ..., catalog_institution_count: _Optional[int] = ..., institutions: _Optional[_Iterable[str]] = ..., run_count: _Optional[int] = ...) -> None: ...

class DimCount(_message.Message):
    __slots__ = ("value", "run_count")
    VALUE_FIELD_NUMBER: _ClassVar[int]
    RUN_COUNT_FIELD_NUMBER: _ClassVar[int]
    value: str
    run_count: int
    def __init__(self, value: _Optional[str] = ..., run_count: _Optional[int] = ...) -> None: ...

class GetOverviewResponse(_message.Message):
    __slots__ = ("stats", "products", "publishers", "available_years")
    STATS_FIELD_NUMBER: _ClassVar[int]
    PRODUCTS_FIELD_NUMBER: _ClassVar[int]
    PUBLISHERS_FIELD_NUMBER: _ClassVar[int]
    AVAILABLE_YEARS_FIELD_NUMBER: _ClassVar[int]
    stats: OverviewStats
    products: _containers.RepeatedCompositeFieldContainer[ProductCoverageItem]
    publishers: _containers.RepeatedCompositeFieldContainer[DimCount]
    available_years: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, stats: _Optional[_Union[OverviewStats, _Mapping]] = ..., products: _Optional[_Iterable[_Union[ProductCoverageItem, _Mapping]]] = ..., publishers: _Optional[_Iterable[_Union[DimCount, _Mapping]]] = ..., available_years: _Optional[_Iterable[str]] = ...) -> None: ...

class CoverageStats(_message.Message):
    __slots__ = ("catalog_total", "processed_count", "view_report_count", "institution_count", "catalog_institution_count", "institutions")
    CATALOG_TOTAL_FIELD_NUMBER: _ClassVar[int]
    PROCESSED_COUNT_FIELD_NUMBER: _ClassVar[int]
    VIEW_REPORT_COUNT_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_COUNT_FIELD_NUMBER: _ClassVar[int]
    CATALOG_INSTITUTION_COUNT_FIELD_NUMBER: _ClassVar[int]
    INSTITUTIONS_FIELD_NUMBER: _ClassVar[int]
    catalog_total: int
    processed_count: int
    view_report_count: int
    institution_count: int
    catalog_institution_count: int
    institutions: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, catalog_total: _Optional[int] = ..., processed_count: _Optional[int] = ..., view_report_count: _Optional[int] = ..., institution_count: _Optional[int] = ..., catalog_institution_count: _Optional[int] = ..., institutions: _Optional[_Iterable[str]] = ...) -> None: ...

class BucketCounts(_message.Message):
    __slots__ = ("total", "verified", "bullish", "bearish", "range", "neutral", "two_sided", "unknown", "code_validated", "model_verified", "not_admitted")
    TOTAL_FIELD_NUMBER: _ClassVar[int]
    VERIFIED_FIELD_NUMBER: _ClassVar[int]
    BULLISH_FIELD_NUMBER: _ClassVar[int]
    BEARISH_FIELD_NUMBER: _ClassVar[int]
    RANGE_FIELD_NUMBER: _ClassVar[int]
    NEUTRAL_FIELD_NUMBER: _ClassVar[int]
    TWO_SIDED_FIELD_NUMBER: _ClassVar[int]
    UNKNOWN_FIELD_NUMBER: _ClassVar[int]
    CODE_VALIDATED_FIELD_NUMBER: _ClassVar[int]
    MODEL_VERIFIED_FIELD_NUMBER: _ClassVar[int]
    NOT_ADMITTED_FIELD_NUMBER: _ClassVar[int]
    total: int
    verified: int
    bullish: int
    bearish: int
    range: int
    neutral: int
    two_sided: int
    unknown: int
    code_validated: int
    model_verified: int
    not_admitted: int
    def __init__(self, total: _Optional[int] = ..., verified: _Optional[int] = ..., bullish: _Optional[int] = ..., bearish: _Optional[int] = ..., range: _Optional[int] = ..., neutral: _Optional[int] = ..., two_sided: _Optional[int] = ..., unknown: _Optional[int] = ..., code_validated: _Optional[int] = ..., model_verified: _Optional[int] = ..., not_admitted: _Optional[int] = ...) -> None: ...

class BucketQuantSummary(_message.Message):
    __slots__ = ("conclusion_score", "conclusion_score_incl_pending", "rating_mean", "rating_mean_shrunk", "shrink_factor", "composite_mean", "driver_balance_score", "rating_std", "n_events", "n_reports_total", "n_reports_with_conclusion", "n_raw_conclusions", "n_conclusions", "n_conclusions_verified", "n_dup_collapsed", "n_actionable", "n_drivers", "bull_drivers", "bear_drivers", "neutral_drivers", "has_two_sided_drivers", "n_brokers", "n_institutions_voting", "n_institutions_effective", "authors", "breadth", "agreement", "available_at_max", "source_available_at_max", "decision_ts_max", "effective_trading_day_max", "n_upgrades", "n_downgrades", "mean_score_delta", "turning_signal")
    CONCLUSION_SCORE_FIELD_NUMBER: _ClassVar[int]
    CONCLUSION_SCORE_INCL_PENDING_FIELD_NUMBER: _ClassVar[int]
    RATING_MEAN_FIELD_NUMBER: _ClassVar[int]
    RATING_MEAN_SHRUNK_FIELD_NUMBER: _ClassVar[int]
    SHRINK_FACTOR_FIELD_NUMBER: _ClassVar[int]
    COMPOSITE_MEAN_FIELD_NUMBER: _ClassVar[int]
    DRIVER_BALANCE_SCORE_FIELD_NUMBER: _ClassVar[int]
    RATING_STD_FIELD_NUMBER: _ClassVar[int]
    N_EVENTS_FIELD_NUMBER: _ClassVar[int]
    N_REPORTS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    N_REPORTS_WITH_CONCLUSION_FIELD_NUMBER: _ClassVar[int]
    N_RAW_CONCLUSIONS_FIELD_NUMBER: _ClassVar[int]
    N_CONCLUSIONS_FIELD_NUMBER: _ClassVar[int]
    N_CONCLUSIONS_VERIFIED_FIELD_NUMBER: _ClassVar[int]
    N_DUP_COLLAPSED_FIELD_NUMBER: _ClassVar[int]
    N_ACTIONABLE_FIELD_NUMBER: _ClassVar[int]
    N_DRIVERS_FIELD_NUMBER: _ClassVar[int]
    BULL_DRIVERS_FIELD_NUMBER: _ClassVar[int]
    BEAR_DRIVERS_FIELD_NUMBER: _ClassVar[int]
    NEUTRAL_DRIVERS_FIELD_NUMBER: _ClassVar[int]
    HAS_TWO_SIDED_DRIVERS_FIELD_NUMBER: _ClassVar[int]
    N_BROKERS_FIELD_NUMBER: _ClassVar[int]
    N_INSTITUTIONS_VOTING_FIELD_NUMBER: _ClassVar[int]
    N_INSTITUTIONS_EFFECTIVE_FIELD_NUMBER: _ClassVar[int]
    AUTHORS_FIELD_NUMBER: _ClassVar[int]
    BREADTH_FIELD_NUMBER: _ClassVar[int]
    AGREEMENT_FIELD_NUMBER: _ClassVar[int]
    AVAILABLE_AT_MAX_FIELD_NUMBER: _ClassVar[int]
    SOURCE_AVAILABLE_AT_MAX_FIELD_NUMBER: _ClassVar[int]
    DECISION_TS_MAX_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_TRADING_DAY_MAX_FIELD_NUMBER: _ClassVar[int]
    N_UPGRADES_FIELD_NUMBER: _ClassVar[int]
    N_DOWNGRADES_FIELD_NUMBER: _ClassVar[int]
    MEAN_SCORE_DELTA_FIELD_NUMBER: _ClassVar[int]
    TURNING_SIGNAL_FIELD_NUMBER: _ClassVar[int]
    conclusion_score: float
    conclusion_score_incl_pending: float
    rating_mean: float
    rating_mean_shrunk: float
    shrink_factor: float
    composite_mean: float
    driver_balance_score: float
    rating_std: float
    n_events: int
    n_reports_total: int
    n_reports_with_conclusion: int
    n_raw_conclusions: int
    n_conclusions: int
    n_conclusions_verified: int
    n_dup_collapsed: int
    n_actionable: int
    n_drivers: int
    bull_drivers: int
    bear_drivers: int
    neutral_drivers: int
    has_two_sided_drivers: bool
    n_brokers: int
    n_institutions_voting: int
    n_institutions_effective: float
    authors: _containers.RepeatedScalarFieldContainer[str]
    breadth: float
    agreement: float
    available_at_max: str
    source_available_at_max: str
    decision_ts_max: str
    effective_trading_day_max: str
    n_upgrades: int
    n_downgrades: int
    mean_score_delta: float
    turning_signal: float
    def __init__(self, conclusion_score: _Optional[float] = ..., conclusion_score_incl_pending: _Optional[float] = ..., rating_mean: _Optional[float] = ..., rating_mean_shrunk: _Optional[float] = ..., shrink_factor: _Optional[float] = ..., composite_mean: _Optional[float] = ..., driver_balance_score: _Optional[float] = ..., rating_std: _Optional[float] = ..., n_events: _Optional[int] = ..., n_reports_total: _Optional[int] = ..., n_reports_with_conclusion: _Optional[int] = ..., n_raw_conclusions: _Optional[int] = ..., n_conclusions: _Optional[int] = ..., n_conclusions_verified: _Optional[int] = ..., n_dup_collapsed: _Optional[int] = ..., n_actionable: _Optional[int] = ..., n_drivers: _Optional[int] = ..., bull_drivers: _Optional[int] = ..., bear_drivers: _Optional[int] = ..., neutral_drivers: _Optional[int] = ..., has_two_sided_drivers: _Optional[bool] = ..., n_brokers: _Optional[int] = ..., n_institutions_voting: _Optional[int] = ..., n_institutions_effective: _Optional[float] = ..., authors: _Optional[_Iterable[str]] = ..., breadth: _Optional[float] = ..., agreement: _Optional[float] = ..., available_at_max: _Optional[str] = ..., source_available_at_max: _Optional[str] = ..., decision_ts_max: _Optional[str] = ..., effective_trading_day_max: _Optional[str] = ..., n_upgrades: _Optional[int] = ..., n_downgrades: _Optional[int] = ..., mean_score_delta: _Optional[float] = ..., turning_signal: _Optional[float] = ...) -> None: ...

class ProductDateCell(_message.Message):
    __slots__ = ("product", "report_date", "net_stance", "counts", "quant", "coverage", "headline", "publishers", "actions", "drivers", "report_count")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    NET_STANCE_FIELD_NUMBER: _ClassVar[int]
    COUNTS_FIELD_NUMBER: _ClassVar[int]
    QUANT_FIELD_NUMBER: _ClassVar[int]
    COVERAGE_FIELD_NUMBER: _ClassVar[int]
    HEADLINE_FIELD_NUMBER: _ClassVar[int]
    PUBLISHERS_FIELD_NUMBER: _ClassVar[int]
    ACTIONS_FIELD_NUMBER: _ClassVar[int]
    DRIVERS_FIELD_NUMBER: _ClassVar[int]
    REPORT_COUNT_FIELD_NUMBER: _ClassVar[int]
    product: str
    report_date: str
    net_stance: str
    counts: BucketCounts
    quant: BucketQuantSummary
    coverage: CoverageStats
    headline: str
    publishers: _containers.RepeatedScalarFieldContainer[str]
    actions: _containers.RepeatedScalarFieldContainer[str]
    drivers: _containers.RepeatedScalarFieldContainer[str]
    report_count: int
    def __init__(self, product: _Optional[str] = ..., report_date: _Optional[str] = ..., net_stance: _Optional[str] = ..., counts: _Optional[_Union[BucketCounts, _Mapping]] = ..., quant: _Optional[_Union[BucketQuantSummary, _Mapping]] = ..., coverage: _Optional[_Union[CoverageStats, _Mapping]] = ..., headline: _Optional[str] = ..., publishers: _Optional[_Iterable[str]] = ..., actions: _Optional[_Iterable[str]] = ..., drivers: _Optional[_Iterable[str]] = ..., report_count: _Optional[int] = ...) -> None: ...

class ProductSummary(_message.Message):
    __slots__ = ("product", "total_views", "verified_views", "bullish", "bearish", "range", "dates", "latest_date", "latest_stance", "coverage")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    TOTAL_VIEWS_FIELD_NUMBER: _ClassVar[int]
    VERIFIED_VIEWS_FIELD_NUMBER: _ClassVar[int]
    BULLISH_FIELD_NUMBER: _ClassVar[int]
    BEARISH_FIELD_NUMBER: _ClassVar[int]
    RANGE_FIELD_NUMBER: _ClassVar[int]
    DATES_FIELD_NUMBER: _ClassVar[int]
    LATEST_DATE_FIELD_NUMBER: _ClassVar[int]
    LATEST_STANCE_FIELD_NUMBER: _ClassVar[int]
    COVERAGE_FIELD_NUMBER: _ClassVar[int]
    product: str
    total_views: int
    verified_views: int
    bullish: int
    bearish: int
    range: int
    dates: int
    latest_date: str
    latest_stance: str
    coverage: CoverageStats
    def __init__(self, product: _Optional[str] = ..., total_views: _Optional[int] = ..., verified_views: _Optional[int] = ..., bullish: _Optional[int] = ..., bearish: _Optional[int] = ..., range: _Optional[int] = ..., dates: _Optional[int] = ..., latest_date: _Optional[str] = ..., latest_stance: _Optional[str] = ..., coverage: _Optional[_Union[CoverageStats, _Mapping]] = ...) -> None: ...

class FactorSeriesPoint(_message.Message):
    __slots__ = ("product", "report_date", "effective_trading_day", "effective_session", "source_available_at_max", "decision_ts_max", "available_at_max", "net_stance", "n_reports_total", "n_reports_with_conclusion", "n_reports_context_only", "n_raw_conclusions", "n_dedup_conclusions", "n_dup_collapsed", "institution_count", "n_institutions_voting", "n_institutions_effective", "catalog_total", "processed_count", "voting_scores", "rating_mean", "rating_mean_shrunk", "shrink_factor", "rating_mean_effective", "composite_mean", "driver_balance_score", "ema20_prev", "ema20_raw", "rating_ewm_20", "valid_obs", "alpha_20", "one_minus_alpha_20", "rating_std", "breadth", "agreement", "norm_signal", "gate_long", "gate_short", "n_upgrades", "n_downgrades", "mean_score_delta", "turning_signal")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_TRADING_DAY_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_SESSION_FIELD_NUMBER: _ClassVar[int]
    SOURCE_AVAILABLE_AT_MAX_FIELD_NUMBER: _ClassVar[int]
    DECISION_TS_MAX_FIELD_NUMBER: _ClassVar[int]
    AVAILABLE_AT_MAX_FIELD_NUMBER: _ClassVar[int]
    NET_STANCE_FIELD_NUMBER: _ClassVar[int]
    N_REPORTS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    N_REPORTS_WITH_CONCLUSION_FIELD_NUMBER: _ClassVar[int]
    N_REPORTS_CONTEXT_ONLY_FIELD_NUMBER: _ClassVar[int]
    N_RAW_CONCLUSIONS_FIELD_NUMBER: _ClassVar[int]
    N_DEDUP_CONCLUSIONS_FIELD_NUMBER: _ClassVar[int]
    N_DUP_COLLAPSED_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_COUNT_FIELD_NUMBER: _ClassVar[int]
    N_INSTITUTIONS_VOTING_FIELD_NUMBER: _ClassVar[int]
    N_INSTITUTIONS_EFFECTIVE_FIELD_NUMBER: _ClassVar[int]
    CATALOG_TOTAL_FIELD_NUMBER: _ClassVar[int]
    PROCESSED_COUNT_FIELD_NUMBER: _ClassVar[int]
    VOTING_SCORES_FIELD_NUMBER: _ClassVar[int]
    RATING_MEAN_FIELD_NUMBER: _ClassVar[int]
    RATING_MEAN_SHRUNK_FIELD_NUMBER: _ClassVar[int]
    SHRINK_FACTOR_FIELD_NUMBER: _ClassVar[int]
    RATING_MEAN_EFFECTIVE_FIELD_NUMBER: _ClassVar[int]
    COMPOSITE_MEAN_FIELD_NUMBER: _ClassVar[int]
    DRIVER_BALANCE_SCORE_FIELD_NUMBER: _ClassVar[int]
    EMA20_PREV_FIELD_NUMBER: _ClassVar[int]
    EMA20_RAW_FIELD_NUMBER: _ClassVar[int]
    RATING_EWM_20_FIELD_NUMBER: _ClassVar[int]
    VALID_OBS_FIELD_NUMBER: _ClassVar[int]
    ALPHA_20_FIELD_NUMBER: _ClassVar[int]
    ONE_MINUS_ALPHA_20_FIELD_NUMBER: _ClassVar[int]
    RATING_STD_FIELD_NUMBER: _ClassVar[int]
    BREADTH_FIELD_NUMBER: _ClassVar[int]
    AGREEMENT_FIELD_NUMBER: _ClassVar[int]
    NORM_SIGNAL_FIELD_NUMBER: _ClassVar[int]
    GATE_LONG_FIELD_NUMBER: _ClassVar[int]
    GATE_SHORT_FIELD_NUMBER: _ClassVar[int]
    N_UPGRADES_FIELD_NUMBER: _ClassVar[int]
    N_DOWNGRADES_FIELD_NUMBER: _ClassVar[int]
    MEAN_SCORE_DELTA_FIELD_NUMBER: _ClassVar[int]
    TURNING_SIGNAL_FIELD_NUMBER: _ClassVar[int]
    product: str
    report_date: str
    effective_trading_day: str
    effective_session: str
    source_available_at_max: str
    decision_ts_max: str
    available_at_max: str
    net_stance: str
    n_reports_total: int
    n_reports_with_conclusion: int
    n_reports_context_only: int
    n_raw_conclusions: int
    n_dedup_conclusions: int
    n_dup_collapsed: int
    institution_count: int
    n_institutions_voting: int
    n_institutions_effective: float
    catalog_total: int
    processed_count: int
    voting_scores: _containers.RepeatedScalarFieldContainer[float]
    rating_mean: float
    rating_mean_shrunk: float
    shrink_factor: float
    rating_mean_effective: float
    composite_mean: float
    driver_balance_score: float
    ema20_prev: float
    ema20_raw: float
    rating_ewm_20: float
    valid_obs: int
    alpha_20: float
    one_minus_alpha_20: float
    rating_std: float
    breadth: float
    agreement: float
    norm_signal: float
    gate_long: float
    gate_short: float
    n_upgrades: int
    n_downgrades: int
    mean_score_delta: float
    turning_signal: float
    def __init__(self, product: _Optional[str] = ..., report_date: _Optional[str] = ..., effective_trading_day: _Optional[str] = ..., effective_session: _Optional[str] = ..., source_available_at_max: _Optional[str] = ..., decision_ts_max: _Optional[str] = ..., available_at_max: _Optional[str] = ..., net_stance: _Optional[str] = ..., n_reports_total: _Optional[int] = ..., n_reports_with_conclusion: _Optional[int] = ..., n_reports_context_only: _Optional[int] = ..., n_raw_conclusions: _Optional[int] = ..., n_dedup_conclusions: _Optional[int] = ..., n_dup_collapsed: _Optional[int] = ..., institution_count: _Optional[int] = ..., n_institutions_voting: _Optional[int] = ..., n_institutions_effective: _Optional[float] = ..., catalog_total: _Optional[int] = ..., processed_count: _Optional[int] = ..., voting_scores: _Optional[_Iterable[float]] = ..., rating_mean: _Optional[float] = ..., rating_mean_shrunk: _Optional[float] = ..., shrink_factor: _Optional[float] = ..., rating_mean_effective: _Optional[float] = ..., composite_mean: _Optional[float] = ..., driver_balance_score: _Optional[float] = ..., ema20_prev: _Optional[float] = ..., ema20_raw: _Optional[float] = ..., rating_ewm_20: _Optional[float] = ..., valid_obs: _Optional[int] = ..., alpha_20: _Optional[float] = ..., one_minus_alpha_20: _Optional[float] = ..., rating_std: _Optional[float] = ..., breadth: _Optional[float] = ..., agreement: _Optional[float] = ..., norm_signal: _Optional[float] = ..., gate_long: _Optional[float] = ..., gate_short: _Optional[float] = ..., n_upgrades: _Optional[int] = ..., n_downgrades: _Optional[int] = ..., mean_score_delta: _Optional[float] = ..., turning_signal: _Optional[float] = ...) -> None: ...

class GetProductGridRequest(_message.Message):
    __slots__ = ("status_scope", "date_from", "date_to", "products", "as_of_available_at")
    STATUS_SCOPE_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    PRODUCTS_FIELD_NUMBER: _ClassVar[int]
    AS_OF_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    status_scope: StatusScope
    date_from: str
    date_to: str
    products: _containers.RepeatedScalarFieldContainer[str]
    as_of_available_at: str
    def __init__(self, status_scope: _Optional[_Union[StatusScope, str]] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., products: _Optional[_Iterable[str]] = ..., as_of_available_at: _Optional[str] = ...) -> None: ...

class GetProductGridResponse(_message.Message):
    __slots__ = ("cells", "products", "dates", "effective_date_from", "effective_date_to", "total_views", "verified_views")
    CELLS_FIELD_NUMBER: _ClassVar[int]
    PRODUCTS_FIELD_NUMBER: _ClassVar[int]
    DATES_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_DATE_TO_FIELD_NUMBER: _ClassVar[int]
    TOTAL_VIEWS_FIELD_NUMBER: _ClassVar[int]
    VERIFIED_VIEWS_FIELD_NUMBER: _ClassVar[int]
    cells: _containers.RepeatedCompositeFieldContainer[ProductDateCell]
    products: _containers.RepeatedCompositeFieldContainer[ProductSummary]
    dates: _containers.RepeatedScalarFieldContainer[str]
    effective_date_from: str
    effective_date_to: str
    total_views: int
    verified_views: int
    def __init__(self, cells: _Optional[_Iterable[_Union[ProductDateCell, _Mapping]]] = ..., products: _Optional[_Iterable[_Union[ProductSummary, _Mapping]]] = ..., dates: _Optional[_Iterable[str]] = ..., effective_date_from: _Optional[str] = ..., effective_date_to: _Optional[str] = ..., total_views: _Optional[int] = ..., verified_views: _Optional[int] = ...) -> None: ...

class GetProductSeriesRequest(_message.Message):
    __slots__ = ("product", "status_scope", "date_from", "date_to", "as_of_available_at")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    STATUS_SCOPE_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    AS_OF_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    product: str
    status_scope: StatusScope
    date_from: str
    date_to: str
    as_of_available_at: str
    def __init__(self, product: _Optional[str] = ..., status_scope: _Optional[_Union[StatusScope, str]] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., as_of_available_at: _Optional[str] = ...) -> None: ...

class GetProductSeriesResponse(_message.Message):
    __slots__ = ("product", "summary", "cells", "points")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    SUMMARY_FIELD_NUMBER: _ClassVar[int]
    CELLS_FIELD_NUMBER: _ClassVar[int]
    POINTS_FIELD_NUMBER: _ClassVar[int]
    product: str
    summary: ProductSummary
    cells: _containers.RepeatedCompositeFieldContainer[ProductDateCell]
    points: _containers.RepeatedCompositeFieldContainer[FactorSeriesPoint]
    def __init__(self, product: _Optional[str] = ..., summary: _Optional[_Union[ProductSummary, _Mapping]] = ..., cells: _Optional[_Iterable[_Union[ProductDateCell, _Mapping]]] = ..., points: _Optional[_Iterable[_Union[FactorSeriesPoint, _Mapping]]] = ...) -> None: ...

class CompactView(_message.Message):
    __slots__ = ("item_id", "horizon_bucket", "stance_type", "topic_slot", "view_role", "implication", "conviction", "view_score", "score_basis", "review_status", "page_number", "merged_count", "merged_pages", "statement", "quote", "bboxes")
    ITEM_ID_FIELD_NUMBER: _ClassVar[int]
    HORIZON_BUCKET_FIELD_NUMBER: _ClassVar[int]
    STANCE_TYPE_FIELD_NUMBER: _ClassVar[int]
    TOPIC_SLOT_FIELD_NUMBER: _ClassVar[int]
    VIEW_ROLE_FIELD_NUMBER: _ClassVar[int]
    IMPLICATION_FIELD_NUMBER: _ClassVar[int]
    CONVICTION_FIELD_NUMBER: _ClassVar[int]
    VIEW_SCORE_FIELD_NUMBER: _ClassVar[int]
    SCORE_BASIS_FIELD_NUMBER: _ClassVar[int]
    REVIEW_STATUS_FIELD_NUMBER: _ClassVar[int]
    PAGE_NUMBER_FIELD_NUMBER: _ClassVar[int]
    MERGED_COUNT_FIELD_NUMBER: _ClassVar[int]
    MERGED_PAGES_FIELD_NUMBER: _ClassVar[int]
    STATEMENT_FIELD_NUMBER: _ClassVar[int]
    QUOTE_FIELD_NUMBER: _ClassVar[int]
    BBOXES_FIELD_NUMBER: _ClassVar[int]
    item_id: str
    horizon_bucket: str
    stance_type: str
    topic_slot: str
    view_role: str
    implication: str
    conviction: str
    view_score: float
    score_basis: str
    review_status: str
    page_number: int
    merged_count: int
    merged_pages: _containers.RepeatedScalarFieldContainer[int]
    statement: str
    quote: str
    bboxes: _containers.RepeatedCompositeFieldContainer[BBox]
    def __init__(self, item_id: _Optional[str] = ..., horizon_bucket: _Optional[str] = ..., stance_type: _Optional[str] = ..., topic_slot: _Optional[str] = ..., view_role: _Optional[str] = ..., implication: _Optional[str] = ..., conviction: _Optional[str] = ..., view_score: _Optional[float] = ..., score_basis: _Optional[str] = ..., review_status: _Optional[str] = ..., page_number: _Optional[int] = ..., merged_count: _Optional[int] = ..., merged_pages: _Optional[_Iterable[int]] = ..., statement: _Optional[str] = ..., quote: _Optional[str] = ..., bboxes: _Optional[_Iterable[_Union[BBox, _Mapping]]] = ...) -> None: ...

class ReportEvent(_message.Message):
    __slots__ = ("pdf_sha256", "title", "institution", "analyst_name", "author_display", "filename_date", "doc_report_date", "pdf_created_at", "source_available_at", "after_0900_cutoff", "horizons", "raw_view_count", "raw_conclusion_count", "dedup_conclusion_count", "dedup_dropped", "implication", "conclusion_score", "conclusion_score_incl_pending", "driver_score", "driver_count", "driver_bull_count", "driver_bear_count", "driver_neutral_count", "risk_count", "primary_item_id", "primary_horizon", "primary_conviction", "primary_stance_type", "primary_score_basis", "primary_quote", "primary_bboxes", "headline", "headline_page", "headline_merged_count", "headline_merged_pages", "canonical_conclusions", "driver_highlights", "prev_institution_score", "score_delta", "stance_change")
    PDF_SHA256_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    AUTHOR_DISPLAY_FIELD_NUMBER: _ClassVar[int]
    FILENAME_DATE_FIELD_NUMBER: _ClassVar[int]
    DOC_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    PDF_CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    SOURCE_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    AFTER_0900_CUTOFF_FIELD_NUMBER: _ClassVar[int]
    HORIZONS_FIELD_NUMBER: _ClassVar[int]
    RAW_VIEW_COUNT_FIELD_NUMBER: _ClassVar[int]
    RAW_CONCLUSION_COUNT_FIELD_NUMBER: _ClassVar[int]
    DEDUP_CONCLUSION_COUNT_FIELD_NUMBER: _ClassVar[int]
    DEDUP_DROPPED_FIELD_NUMBER: _ClassVar[int]
    IMPLICATION_FIELD_NUMBER: _ClassVar[int]
    CONCLUSION_SCORE_FIELD_NUMBER: _ClassVar[int]
    CONCLUSION_SCORE_INCL_PENDING_FIELD_NUMBER: _ClassVar[int]
    DRIVER_SCORE_FIELD_NUMBER: _ClassVar[int]
    DRIVER_COUNT_FIELD_NUMBER: _ClassVar[int]
    DRIVER_BULL_COUNT_FIELD_NUMBER: _ClassVar[int]
    DRIVER_BEAR_COUNT_FIELD_NUMBER: _ClassVar[int]
    DRIVER_NEUTRAL_COUNT_FIELD_NUMBER: _ClassVar[int]
    RISK_COUNT_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_ITEM_ID_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_HORIZON_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_CONVICTION_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_STANCE_TYPE_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_SCORE_BASIS_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_QUOTE_FIELD_NUMBER: _ClassVar[int]
    PRIMARY_BBOXES_FIELD_NUMBER: _ClassVar[int]
    HEADLINE_FIELD_NUMBER: _ClassVar[int]
    HEADLINE_PAGE_FIELD_NUMBER: _ClassVar[int]
    HEADLINE_MERGED_COUNT_FIELD_NUMBER: _ClassVar[int]
    HEADLINE_MERGED_PAGES_FIELD_NUMBER: _ClassVar[int]
    CANONICAL_CONCLUSIONS_FIELD_NUMBER: _ClassVar[int]
    DRIVER_HIGHLIGHTS_FIELD_NUMBER: _ClassVar[int]
    PREV_INSTITUTION_SCORE_FIELD_NUMBER: _ClassVar[int]
    SCORE_DELTA_FIELD_NUMBER: _ClassVar[int]
    STANCE_CHANGE_FIELD_NUMBER: _ClassVar[int]
    pdf_sha256: str
    title: str
    institution: str
    analyst_name: str
    author_display: str
    filename_date: str
    doc_report_date: str
    pdf_created_at: str
    source_available_at: str
    after_0900_cutoff: bool
    horizons: _containers.RepeatedScalarFieldContainer[str]
    raw_view_count: int
    raw_conclusion_count: int
    dedup_conclusion_count: int
    dedup_dropped: int
    implication: str
    conclusion_score: float
    conclusion_score_incl_pending: float
    driver_score: float
    driver_count: int
    driver_bull_count: int
    driver_bear_count: int
    driver_neutral_count: int
    risk_count: int
    primary_item_id: str
    primary_horizon: str
    primary_conviction: str
    primary_stance_type: str
    primary_score_basis: str
    primary_quote: str
    primary_bboxes: _containers.RepeatedCompositeFieldContainer[BBox]
    headline: str
    headline_page: int
    headline_merged_count: int
    headline_merged_pages: _containers.RepeatedScalarFieldContainer[int]
    canonical_conclusions: _containers.RepeatedCompositeFieldContainer[CompactView]
    driver_highlights: _containers.RepeatedCompositeFieldContainer[CompactView]
    prev_institution_score: float
    score_delta: float
    stance_change: str
    def __init__(self, pdf_sha256: _Optional[str] = ..., title: _Optional[str] = ..., institution: _Optional[str] = ..., analyst_name: _Optional[str] = ..., author_display: _Optional[str] = ..., filename_date: _Optional[str] = ..., doc_report_date: _Optional[str] = ..., pdf_created_at: _Optional[str] = ..., source_available_at: _Optional[str] = ..., after_0900_cutoff: _Optional[bool] = ..., horizons: _Optional[_Iterable[str]] = ..., raw_view_count: _Optional[int] = ..., raw_conclusion_count: _Optional[int] = ..., dedup_conclusion_count: _Optional[int] = ..., dedup_dropped: _Optional[int] = ..., implication: _Optional[str] = ..., conclusion_score: _Optional[float] = ..., conclusion_score_incl_pending: _Optional[float] = ..., driver_score: _Optional[float] = ..., driver_count: _Optional[int] = ..., driver_bull_count: _Optional[int] = ..., driver_bear_count: _Optional[int] = ..., driver_neutral_count: _Optional[int] = ..., risk_count: _Optional[int] = ..., primary_item_id: _Optional[str] = ..., primary_horizon: _Optional[str] = ..., primary_conviction: _Optional[str] = ..., primary_stance_type: _Optional[str] = ..., primary_score_basis: _Optional[str] = ..., primary_quote: _Optional[str] = ..., primary_bboxes: _Optional[_Iterable[_Union[BBox, _Mapping]]] = ..., headline: _Optional[str] = ..., headline_page: _Optional[int] = ..., headline_merged_count: _Optional[int] = ..., headline_merged_pages: _Optional[_Iterable[int]] = ..., canonical_conclusions: _Optional[_Iterable[_Union[CompactView, _Mapping]]] = ..., driver_highlights: _Optional[_Iterable[_Union[CompactView, _Mapping]]] = ..., prev_institution_score: _Optional[float] = ..., score_delta: _Optional[float] = ..., stance_change: _Optional[str] = ...) -> None: ...

class ReportRef(_message.Message):
    __slots__ = ("pdf_sha256", "title", "publisher", "analyst_name", "author_display", "doc_report_date", "pdf_created_at", "page_count")
    PDF_SHA256_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    PUBLISHER_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    AUTHOR_DISPLAY_FIELD_NUMBER: _ClassVar[int]
    DOC_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    PDF_CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    PAGE_COUNT_FIELD_NUMBER: _ClassVar[int]
    pdf_sha256: str
    title: str
    publisher: str
    analyst_name: str
    author_display: str
    doc_report_date: str
    pdf_created_at: str
    page_count: int
    def __init__(self, pdf_sha256: _Optional[str] = ..., title: _Optional[str] = ..., publisher: _Optional[str] = ..., analyst_name: _Optional[str] = ..., author_display: _Optional[str] = ..., doc_report_date: _Optional[str] = ..., pdf_created_at: _Optional[str] = ..., page_count: _Optional[int] = ...) -> None: ...

class GetProductDayDetailRequest(_message.Message):
    __slots__ = ("product", "report_date", "status_scope", "include_raw_views")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    STATUS_SCOPE_FIELD_NUMBER: _ClassVar[int]
    INCLUDE_RAW_VIEWS_FIELD_NUMBER: _ClassVar[int]
    product: str
    report_date: str
    status_scope: StatusScope
    include_raw_views: bool
    def __init__(self, product: _Optional[str] = ..., report_date: _Optional[str] = ..., status_scope: _Optional[_Union[StatusScope, str]] = ..., include_raw_views: _Optional[bool] = ...) -> None: ...

class GetProductDayDetailResponse(_message.Message):
    __slots__ = ("cell", "report_events", "reports", "views")
    CELL_FIELD_NUMBER: _ClassVar[int]
    REPORT_EVENTS_FIELD_NUMBER: _ClassVar[int]
    REPORTS_FIELD_NUMBER: _ClassVar[int]
    VIEWS_FIELD_NUMBER: _ClassVar[int]
    cell: ProductDateCell
    report_events: _containers.RepeatedCompositeFieldContainer[ReportEvent]
    reports: _containers.RepeatedCompositeFieldContainer[ReportRef]
    views: _containers.RepeatedCompositeFieldContainer[ViewItem]
    def __init__(self, cell: _Optional[_Union[ProductDateCell, _Mapping]] = ..., report_events: _Optional[_Iterable[_Union[ReportEvent, _Mapping]]] = ..., reports: _Optional[_Iterable[_Union[ReportRef, _Mapping]]] = ..., views: _Optional[_Iterable[_Union[ViewItem, _Mapping]]] = ...) -> None: ...

class StreamFactorSeriesRequest(_message.Message):
    __slots__ = ("status_scope", "products", "date_from", "date_to", "as_of_available_at")
    STATUS_SCOPE_FIELD_NUMBER: _ClassVar[int]
    PRODUCTS_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    AS_OF_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    status_scope: StatusScope
    products: _containers.RepeatedScalarFieldContainer[str]
    date_from: str
    date_to: str
    as_of_available_at: str
    def __init__(self, status_scope: _Optional[_Union[StatusScope, str]] = ..., products: _Optional[_Iterable[str]] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., as_of_available_at: _Optional[str] = ...) -> None: ...

class InstitutionSummary(_message.Message):
    __slots__ = ("institution", "report_count", "analyst_count", "total_views", "total_facts", "first_report_date", "latest_report_date", "top_products")
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    REPORT_COUNT_FIELD_NUMBER: _ClassVar[int]
    ANALYST_COUNT_FIELD_NUMBER: _ClassVar[int]
    TOTAL_VIEWS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_FACTS_FIELD_NUMBER: _ClassVar[int]
    FIRST_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    LATEST_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    TOP_PRODUCTS_FIELD_NUMBER: _ClassVar[int]
    institution: str
    report_count: int
    analyst_count: int
    total_views: int
    total_facts: int
    first_report_date: str
    latest_report_date: str
    top_products: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, institution: _Optional[str] = ..., report_count: _Optional[int] = ..., analyst_count: _Optional[int] = ..., total_views: _Optional[int] = ..., total_facts: _Optional[int] = ..., first_report_date: _Optional[str] = ..., latest_report_date: _Optional[str] = ..., top_products: _Optional[_Iterable[str]] = ...) -> None: ...

class ListInstitutionsRequest(_message.Message):
    __slots__ = ("query", "product", "date_from", "date_to", "limit", "offset")
    QUERY_FIELD_NUMBER: _ClassVar[int]
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    query: str
    product: str
    date_from: str
    date_to: str
    limit: int
    offset: int
    def __init__(self, query: _Optional[str] = ..., product: _Optional[str] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., limit: _Optional[int] = ..., offset: _Optional[int] = ...) -> None: ...

class ListInstitutionsResponse(_message.Message):
    __slots__ = ("institutions", "total_count")
    INSTITUTIONS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_COUNT_FIELD_NUMBER: _ClassVar[int]
    institutions: _containers.RepeatedCompositeFieldContainer[InstitutionSummary]
    total_count: int
    def __init__(self, institutions: _Optional[_Iterable[_Union[InstitutionSummary, _Mapping]]] = ..., total_count: _Optional[int] = ...) -> None: ...

class AnalystSummary(_message.Message):
    __slots__ = ("analyst_name", "institution", "analyst_cert", "author_display", "report_count", "total_views", "first_report_date", "latest_report_date", "top_products")
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_CERT_FIELD_NUMBER: _ClassVar[int]
    AUTHOR_DISPLAY_FIELD_NUMBER: _ClassVar[int]
    REPORT_COUNT_FIELD_NUMBER: _ClassVar[int]
    TOTAL_VIEWS_FIELD_NUMBER: _ClassVar[int]
    FIRST_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    LATEST_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    TOP_PRODUCTS_FIELD_NUMBER: _ClassVar[int]
    analyst_name: str
    institution: str
    analyst_cert: str
    author_display: str
    report_count: int
    total_views: int
    first_report_date: str
    latest_report_date: str
    top_products: _containers.RepeatedScalarFieldContainer[str]
    def __init__(self, analyst_name: _Optional[str] = ..., institution: _Optional[str] = ..., analyst_cert: _Optional[str] = ..., author_display: _Optional[str] = ..., report_count: _Optional[int] = ..., total_views: _Optional[int] = ..., first_report_date: _Optional[str] = ..., latest_report_date: _Optional[str] = ..., top_products: _Optional[_Iterable[str]] = ...) -> None: ...

class ListAnalystsRequest(_message.Message):
    __slots__ = ("query", "institution", "product", "date_from", "date_to", "limit", "offset")
    QUERY_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    query: str
    institution: str
    product: str
    date_from: str
    date_to: str
    limit: int
    offset: int
    def __init__(self, query: _Optional[str] = ..., institution: _Optional[str] = ..., product: _Optional[str] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., limit: _Optional[int] = ..., offset: _Optional[int] = ...) -> None: ...

class ListAnalystsResponse(_message.Message):
    __slots__ = ("analysts", "total_count")
    ANALYSTS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_COUNT_FIELD_NUMBER: _ClassVar[int]
    analysts: _containers.RepeatedCompositeFieldContainer[AnalystSummary]
    total_count: int
    def __init__(self, analysts: _Optional[_Iterable[_Union[AnalystSummary, _Mapping]]] = ..., total_count: _Optional[int] = ...) -> None: ...

class ProductCount(_message.Message):
    __slots__ = ("product", "report_count", "view_count")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    REPORT_COUNT_FIELD_NUMBER: _ClassVar[int]
    VIEW_COUNT_FIELD_NUMBER: _ClassVar[int]
    product: str
    report_count: int
    view_count: int
    def __init__(self, product: _Optional[str] = ..., report_count: _Optional[int] = ..., view_count: _Optional[int] = ...) -> None: ...

class StanceCount(_message.Message):
    __slots__ = ("implication", "count")
    IMPLICATION_FIELD_NUMBER: _ClassVar[int]
    COUNT_FIELD_NUMBER: _ClassVar[int]
    implication: str
    count: int
    def __init__(self, implication: _Optional[str] = ..., count: _Optional[int] = ...) -> None: ...

class GetAnalystProfileRequest(_message.Message):
    __slots__ = ("institution", "analyst_name", "analyst_cert", "product", "date_from", "date_to", "recent_reports_limit", "recent_views_limit")
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    ANALYST_CERT_FIELD_NUMBER: _ClassVar[int]
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    RECENT_REPORTS_LIMIT_FIELD_NUMBER: _ClassVar[int]
    RECENT_VIEWS_LIMIT_FIELD_NUMBER: _ClassVar[int]
    institution: str
    analyst_name: str
    analyst_cert: str
    product: str
    date_from: str
    date_to: str
    recent_reports_limit: int
    recent_views_limit: int
    def __init__(self, institution: _Optional[str] = ..., analyst_name: _Optional[str] = ..., analyst_cert: _Optional[str] = ..., product: _Optional[str] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., recent_reports_limit: _Optional[int] = ..., recent_views_limit: _Optional[int] = ...) -> None: ...

class GetAnalystProfileResponse(_message.Message):
    __slots__ = ("summary", "product_breakdown", "stance_breakdown", "recent_reports", "recent_views")
    SUMMARY_FIELD_NUMBER: _ClassVar[int]
    PRODUCT_BREAKDOWN_FIELD_NUMBER: _ClassVar[int]
    STANCE_BREAKDOWN_FIELD_NUMBER: _ClassVar[int]
    RECENT_REPORTS_FIELD_NUMBER: _ClassVar[int]
    RECENT_VIEWS_FIELD_NUMBER: _ClassVar[int]
    summary: AnalystSummary
    product_breakdown: _containers.RepeatedCompositeFieldContainer[ProductCount]
    stance_breakdown: _containers.RepeatedCompositeFieldContainer[StanceCount]
    recent_reports: _containers.RepeatedCompositeFieldContainer[ReportListItem]
    recent_views: _containers.RepeatedCompositeFieldContainer[ViewItem]
    def __init__(self, summary: _Optional[_Union[AnalystSummary, _Mapping]] = ..., product_breakdown: _Optional[_Iterable[_Union[ProductCount, _Mapping]]] = ..., stance_breakdown: _Optional[_Iterable[_Union[StanceCount, _Mapping]]] = ..., recent_reports: _Optional[_Iterable[_Union[ReportListItem, _Mapping]]] = ..., recent_views: _Optional[_Iterable[_Union[ViewItem, _Mapping]]] = ...) -> None: ...

class ReportCounts(_message.Message):
    __slots__ = ("facts_total", "facts_verified", "facts_code_validated", "views_total", "views_verified", "views_code_validated")
    FACTS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    FACTS_VERIFIED_FIELD_NUMBER: _ClassVar[int]
    FACTS_CODE_VALIDATED_FIELD_NUMBER: _ClassVar[int]
    VIEWS_TOTAL_FIELD_NUMBER: _ClassVar[int]
    VIEWS_VERIFIED_FIELD_NUMBER: _ClassVar[int]
    VIEWS_CODE_VALIDATED_FIELD_NUMBER: _ClassVar[int]
    facts_total: int
    facts_verified: int
    facts_code_validated: int
    views_total: int
    views_verified: int
    views_code_validated: int
    def __init__(self, facts_total: _Optional[int] = ..., facts_verified: _Optional[int] = ..., facts_code_validated: _Optional[int] = ..., views_total: _Optional[int] = ..., views_verified: _Optional[int] = ..., views_code_validated: _Optional[int] = ...) -> None: ...

class ReportListItem(_message.Message):
    __slots__ = ("run_id", "pdf_sha256", "pdf_path", "runner_version", "model", "page_count", "counts", "report_date", "title", "publishers", "products", "author_display", "institution", "analyst_name", "analyst_cert", "doc_report_date", "pdf_created_at", "source_available_at", "views_only")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    PDF_SHA256_FIELD_NUMBER: _ClassVar[int]
    PDF_PATH_FIELD_NUMBER: _ClassVar[int]
    RUNNER_VERSION_FIELD_NUMBER: _ClassVar[int]
    MODEL_FIELD_NUMBER: _ClassVar[int]
    PAGE_COUNT_FIELD_NUMBER: _ClassVar[int]
    COUNTS_FIELD_NUMBER: _ClassVar[int]
    REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    PUBLISHERS_FIELD_NUMBER: _ClassVar[int]
    PRODUCTS_FIELD_NUMBER: _ClassVar[int]
    AUTHOR_DISPLAY_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    ANALYST_CERT_FIELD_NUMBER: _ClassVar[int]
    DOC_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    PDF_CREATED_AT_FIELD_NUMBER: _ClassVar[int]
    SOURCE_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    VIEWS_ONLY_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    pdf_sha256: str
    pdf_path: str
    runner_version: str
    model: str
    page_count: int
    counts: ReportCounts
    report_date: str
    title: str
    publishers: _containers.RepeatedScalarFieldContainer[str]
    products: _containers.RepeatedScalarFieldContainer[str]
    author_display: str
    institution: str
    analyst_name: str
    analyst_cert: str
    doc_report_date: str
    pdf_created_at: str
    source_available_at: str
    views_only: bool
    def __init__(self, run_id: _Optional[str] = ..., pdf_sha256: _Optional[str] = ..., pdf_path: _Optional[str] = ..., runner_version: _Optional[str] = ..., model: _Optional[str] = ..., page_count: _Optional[int] = ..., counts: _Optional[_Union[ReportCounts, _Mapping]] = ..., report_date: _Optional[str] = ..., title: _Optional[str] = ..., publishers: _Optional[_Iterable[str]] = ..., products: _Optional[_Iterable[str]] = ..., author_display: _Optional[str] = ..., institution: _Optional[str] = ..., analyst_name: _Optional[str] = ..., analyst_cert: _Optional[str] = ..., doc_report_date: _Optional[str] = ..., pdf_created_at: _Optional[str] = ..., source_available_at: _Optional[str] = ..., views_only: _Optional[bool] = ...) -> None: ...

class ListReportsRequest(_message.Message):
    __slots__ = ("product", "institution", "analyst_name", "date_from", "date_to", "as_of_available_at", "query", "has_views", "has_facts", "sort", "limit", "offset")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    AS_OF_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    QUERY_FIELD_NUMBER: _ClassVar[int]
    HAS_VIEWS_FIELD_NUMBER: _ClassVar[int]
    HAS_FACTS_FIELD_NUMBER: _ClassVar[int]
    SORT_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    product: str
    institution: str
    analyst_name: str
    date_from: str
    date_to: str
    as_of_available_at: str
    query: str
    has_views: bool
    has_facts: bool
    sort: str
    limit: int
    offset: int
    def __init__(self, product: _Optional[str] = ..., institution: _Optional[str] = ..., analyst_name: _Optional[str] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., as_of_available_at: _Optional[str] = ..., query: _Optional[str] = ..., has_views: _Optional[bool] = ..., has_facts: _Optional[bool] = ..., sort: _Optional[str] = ..., limit: _Optional[int] = ..., offset: _Optional[int] = ...) -> None: ...

class ListReportsResponse(_message.Message):
    __slots__ = ("reports", "total_count", "has_more")
    REPORTS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_COUNT_FIELD_NUMBER: _ClassVar[int]
    HAS_MORE_FIELD_NUMBER: _ClassVar[int]
    reports: _containers.RepeatedCompositeFieldContainer[ReportListItem]
    total_count: int
    has_more: bool
    def __init__(self, reports: _Optional[_Iterable[_Union[ReportListItem, _Mapping]]] = ..., total_count: _Optional[int] = ..., has_more: _Optional[bool] = ...) -> None: ...

class ViewItem(_message.Message):
    __slots__ = ("run_id", "item_id", "pdf_sha256", "page_number", "kind", "stance_type", "topic_slot", "subject", "target_product", "contract", "direction", "price_direction", "price_implication", "metric_direction", "conviction", "strategy_action", "horizon_bucket", "horizon_text", "condition_text", "driver_tags", "statement", "template_statement", "quote", "review_status", "review_reason", "author_display", "institution", "analyst_name", "analyst_cert", "report_date", "doc_report_date", "source_available_at", "title", "evidence", "entry_zone", "stop_loss", "target_zone", "long_leg", "short_leg", "assertion_role", "attribution_kind", "attribution_name", "horizon_group", "time_reference_role", "time_reference_text", "item_product", "effective_conviction", "effective_strategy_action", "time_granularity", "effective_price_implication", "price_evidence_status", "extracted_price_implication")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    ITEM_ID_FIELD_NUMBER: _ClassVar[int]
    PDF_SHA256_FIELD_NUMBER: _ClassVar[int]
    PAGE_NUMBER_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    STANCE_TYPE_FIELD_NUMBER: _ClassVar[int]
    TOPIC_SLOT_FIELD_NUMBER: _ClassVar[int]
    SUBJECT_FIELD_NUMBER: _ClassVar[int]
    TARGET_PRODUCT_FIELD_NUMBER: _ClassVar[int]
    CONTRACT_FIELD_NUMBER: _ClassVar[int]
    DIRECTION_FIELD_NUMBER: _ClassVar[int]
    PRICE_DIRECTION_FIELD_NUMBER: _ClassVar[int]
    PRICE_IMPLICATION_FIELD_NUMBER: _ClassVar[int]
    METRIC_DIRECTION_FIELD_NUMBER: _ClassVar[int]
    CONVICTION_FIELD_NUMBER: _ClassVar[int]
    STRATEGY_ACTION_FIELD_NUMBER: _ClassVar[int]
    HORIZON_BUCKET_FIELD_NUMBER: _ClassVar[int]
    HORIZON_TEXT_FIELD_NUMBER: _ClassVar[int]
    CONDITION_TEXT_FIELD_NUMBER: _ClassVar[int]
    DRIVER_TAGS_FIELD_NUMBER: _ClassVar[int]
    STATEMENT_FIELD_NUMBER: _ClassVar[int]
    TEMPLATE_STATEMENT_FIELD_NUMBER: _ClassVar[int]
    QUOTE_FIELD_NUMBER: _ClassVar[int]
    REVIEW_STATUS_FIELD_NUMBER: _ClassVar[int]
    REVIEW_REASON_FIELD_NUMBER: _ClassVar[int]
    AUTHOR_DISPLAY_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    ANALYST_CERT_FIELD_NUMBER: _ClassVar[int]
    REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    DOC_REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    SOURCE_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    TITLE_FIELD_NUMBER: _ClassVar[int]
    EVIDENCE_FIELD_NUMBER: _ClassVar[int]
    ENTRY_ZONE_FIELD_NUMBER: _ClassVar[int]
    STOP_LOSS_FIELD_NUMBER: _ClassVar[int]
    TARGET_ZONE_FIELD_NUMBER: _ClassVar[int]
    LONG_LEG_FIELD_NUMBER: _ClassVar[int]
    SHORT_LEG_FIELD_NUMBER: _ClassVar[int]
    ASSERTION_ROLE_FIELD_NUMBER: _ClassVar[int]
    ATTRIBUTION_KIND_FIELD_NUMBER: _ClassVar[int]
    ATTRIBUTION_NAME_FIELD_NUMBER: _ClassVar[int]
    HORIZON_GROUP_FIELD_NUMBER: _ClassVar[int]
    TIME_REFERENCE_ROLE_FIELD_NUMBER: _ClassVar[int]
    TIME_REFERENCE_TEXT_FIELD_NUMBER: _ClassVar[int]
    ITEM_PRODUCT_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_CONVICTION_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_STRATEGY_ACTION_FIELD_NUMBER: _ClassVar[int]
    TIME_GRANULARITY_FIELD_NUMBER: _ClassVar[int]
    EFFECTIVE_PRICE_IMPLICATION_FIELD_NUMBER: _ClassVar[int]
    PRICE_EVIDENCE_STATUS_FIELD_NUMBER: _ClassVar[int]
    EXTRACTED_PRICE_IMPLICATION_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    item_id: str
    pdf_sha256: str
    page_number: int
    kind: str
    stance_type: str
    topic_slot: str
    subject: str
    target_product: str
    contract: str
    direction: str
    price_direction: str
    price_implication: str
    metric_direction: str
    conviction: str
    strategy_action: str
    horizon_bucket: str
    horizon_text: str
    condition_text: str
    driver_tags: _containers.RepeatedScalarFieldContainer[str]
    statement: str
    template_statement: str
    quote: str
    review_status: str
    review_reason: str
    author_display: str
    institution: str
    analyst_name: str
    analyst_cert: str
    report_date: str
    doc_report_date: str
    source_available_at: str
    title: str
    evidence: Evidence
    entry_zone: str
    stop_loss: str
    target_zone: str
    long_leg: str
    short_leg: str
    assertion_role: str
    attribution_kind: str
    attribution_name: str
    horizon_group: str
    time_reference_role: str
    time_reference_text: str
    item_product: str
    effective_conviction: str
    effective_strategy_action: str
    time_granularity: str
    effective_price_implication: str
    price_evidence_status: str
    extracted_price_implication: str
    def __init__(self, run_id: _Optional[str] = ..., item_id: _Optional[str] = ..., pdf_sha256: _Optional[str] = ..., page_number: _Optional[int] = ..., kind: _Optional[str] = ..., stance_type: _Optional[str] = ..., topic_slot: _Optional[str] = ..., subject: _Optional[str] = ..., target_product: _Optional[str] = ..., contract: _Optional[str] = ..., direction: _Optional[str] = ..., price_direction: _Optional[str] = ..., price_implication: _Optional[str] = ..., metric_direction: _Optional[str] = ..., conviction: _Optional[str] = ..., strategy_action: _Optional[str] = ..., horizon_bucket: _Optional[str] = ..., horizon_text: _Optional[str] = ..., condition_text: _Optional[str] = ..., driver_tags: _Optional[_Iterable[str]] = ..., statement: _Optional[str] = ..., template_statement: _Optional[str] = ..., quote: _Optional[str] = ..., review_status: _Optional[str] = ..., review_reason: _Optional[str] = ..., author_display: _Optional[str] = ..., institution: _Optional[str] = ..., analyst_name: _Optional[str] = ..., analyst_cert: _Optional[str] = ..., report_date: _Optional[str] = ..., doc_report_date: _Optional[str] = ..., source_available_at: _Optional[str] = ..., title: _Optional[str] = ..., evidence: _Optional[_Union[Evidence, _Mapping]] = ..., entry_zone: _Optional[str] = ..., stop_loss: _Optional[str] = ..., target_zone: _Optional[str] = ..., long_leg: _Optional[str] = ..., short_leg: _Optional[str] = ..., assertion_role: _Optional[str] = ..., attribution_kind: _Optional[str] = ..., attribution_name: _Optional[str] = ..., horizon_group: _Optional[str] = ..., time_reference_role: _Optional[str] = ..., time_reference_text: _Optional[str] = ..., item_product: _Optional[str] = ..., effective_conviction: _Optional[str] = ..., effective_strategy_action: _Optional[str] = ..., time_granularity: _Optional[str] = ..., effective_price_implication: _Optional[str] = ..., price_evidence_status: _Optional[str] = ..., extracted_price_implication: _Optional[str] = ...) -> None: ...

class FactItem(_message.Message):
    __slots__ = ("run_id", "item_id", "pdf_sha256", "page_number", "kind", "metric_category", "subject", "metric", "value", "raw_value_text", "unit", "measure_type", "comparison_kind", "asof", "period_text", "source_name", "source_role", "statement", "quote", "review_status", "review_reason", "canonical_product", "canonical_metric", "scope_kind", "region", "value_std", "unit_std", "report_date", "institution", "analyst_name", "source_available_at", "evidence")
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    ITEM_ID_FIELD_NUMBER: _ClassVar[int]
    PDF_SHA256_FIELD_NUMBER: _ClassVar[int]
    PAGE_NUMBER_FIELD_NUMBER: _ClassVar[int]
    KIND_FIELD_NUMBER: _ClassVar[int]
    METRIC_CATEGORY_FIELD_NUMBER: _ClassVar[int]
    SUBJECT_FIELD_NUMBER: _ClassVar[int]
    METRIC_FIELD_NUMBER: _ClassVar[int]
    VALUE_FIELD_NUMBER: _ClassVar[int]
    RAW_VALUE_TEXT_FIELD_NUMBER: _ClassVar[int]
    UNIT_FIELD_NUMBER: _ClassVar[int]
    MEASURE_TYPE_FIELD_NUMBER: _ClassVar[int]
    COMPARISON_KIND_FIELD_NUMBER: _ClassVar[int]
    ASOF_FIELD_NUMBER: _ClassVar[int]
    PERIOD_TEXT_FIELD_NUMBER: _ClassVar[int]
    SOURCE_NAME_FIELD_NUMBER: _ClassVar[int]
    SOURCE_ROLE_FIELD_NUMBER: _ClassVar[int]
    STATEMENT_FIELD_NUMBER: _ClassVar[int]
    QUOTE_FIELD_NUMBER: _ClassVar[int]
    REVIEW_STATUS_FIELD_NUMBER: _ClassVar[int]
    REVIEW_REASON_FIELD_NUMBER: _ClassVar[int]
    CANONICAL_PRODUCT_FIELD_NUMBER: _ClassVar[int]
    CANONICAL_METRIC_FIELD_NUMBER: _ClassVar[int]
    SCOPE_KIND_FIELD_NUMBER: _ClassVar[int]
    REGION_FIELD_NUMBER: _ClassVar[int]
    VALUE_STD_FIELD_NUMBER: _ClassVar[int]
    UNIT_STD_FIELD_NUMBER: _ClassVar[int]
    REPORT_DATE_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    SOURCE_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    EVIDENCE_FIELD_NUMBER: _ClassVar[int]
    run_id: str
    item_id: str
    pdf_sha256: str
    page_number: int
    kind: str
    metric_category: str
    subject: str
    metric: str
    value: str
    raw_value_text: str
    unit: str
    measure_type: str
    comparison_kind: str
    asof: str
    period_text: str
    source_name: str
    source_role: str
    statement: str
    quote: str
    review_status: str
    review_reason: str
    canonical_product: str
    canonical_metric: str
    scope_kind: str
    region: str
    value_std: str
    unit_std: str
    report_date: str
    institution: str
    analyst_name: str
    source_available_at: str
    evidence: Evidence
    def __init__(self, run_id: _Optional[str] = ..., item_id: _Optional[str] = ..., pdf_sha256: _Optional[str] = ..., page_number: _Optional[int] = ..., kind: _Optional[str] = ..., metric_category: _Optional[str] = ..., subject: _Optional[str] = ..., metric: _Optional[str] = ..., value: _Optional[str] = ..., raw_value_text: _Optional[str] = ..., unit: _Optional[str] = ..., measure_type: _Optional[str] = ..., comparison_kind: _Optional[str] = ..., asof: _Optional[str] = ..., period_text: _Optional[str] = ..., source_name: _Optional[str] = ..., source_role: _Optional[str] = ..., statement: _Optional[str] = ..., quote: _Optional[str] = ..., review_status: _Optional[str] = ..., review_reason: _Optional[str] = ..., canonical_product: _Optional[str] = ..., canonical_metric: _Optional[str] = ..., scope_kind: _Optional[str] = ..., region: _Optional[str] = ..., value_std: _Optional[str] = ..., unit_std: _Optional[str] = ..., report_date: _Optional[str] = ..., institution: _Optional[str] = ..., analyst_name: _Optional[str] = ..., source_available_at: _Optional[str] = ..., evidence: _Optional[_Union[Evidence, _Mapping]] = ...) -> None: ...

class SkippedPage(_message.Message):
    __slots__ = ("page_number", "reason")
    PAGE_NUMBER_FIELD_NUMBER: _ClassVar[int]
    REASON_FIELD_NUMBER: _ClassVar[int]
    page_number: int
    reason: str
    def __init__(self, page_number: _Optional[int] = ..., reason: _Optional[str] = ...) -> None: ...

class GetReportDetailRequest(_message.Message):
    __slots__ = ("pdf_sha256", "run_id")
    PDF_SHA256_FIELD_NUMBER: _ClassVar[int]
    RUN_ID_FIELD_NUMBER: _ClassVar[int]
    pdf_sha256: str
    run_id: str
    def __init__(self, pdf_sha256: _Optional[str] = ..., run_id: _Optional[str] = ...) -> None: ...

class GetReportDetailResponse(_message.Message):
    __slots__ = ("report", "views", "facts", "skipped_pages")
    REPORT_FIELD_NUMBER: _ClassVar[int]
    VIEWS_FIELD_NUMBER: _ClassVar[int]
    FACTS_FIELD_NUMBER: _ClassVar[int]
    SKIPPED_PAGES_FIELD_NUMBER: _ClassVar[int]
    report: ReportListItem
    views: _containers.RepeatedCompositeFieldContainer[ViewItem]
    facts: _containers.RepeatedCompositeFieldContainer[FactItem]
    skipped_pages: _containers.RepeatedCompositeFieldContainer[SkippedPage]
    def __init__(self, report: _Optional[_Union[ReportListItem, _Mapping]] = ..., views: _Optional[_Iterable[_Union[ViewItem, _Mapping]]] = ..., facts: _Optional[_Iterable[_Union[FactItem, _Mapping]]] = ..., skipped_pages: _Optional[_Iterable[_Union[SkippedPage, _Mapping]]] = ...) -> None: ...

class QueryViewsRequest(_message.Message):
    __slots__ = ("product", "institution", "analyst_name", "price_implication", "horizon_bucket", "review_status", "date_from", "date_to", "as_of_available_at", "query", "limit", "offset", "horizon_group", "time_reference_role", "time_granularity", "report_product", "conviction", "strategy_action")
    PRODUCT_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    ANALYST_NAME_FIELD_NUMBER: _ClassVar[int]
    PRICE_IMPLICATION_FIELD_NUMBER: _ClassVar[int]
    HORIZON_BUCKET_FIELD_NUMBER: _ClassVar[int]
    REVIEW_STATUS_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    AS_OF_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    QUERY_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    HORIZON_GROUP_FIELD_NUMBER: _ClassVar[int]
    TIME_REFERENCE_ROLE_FIELD_NUMBER: _ClassVar[int]
    TIME_GRANULARITY_FIELD_NUMBER: _ClassVar[int]
    REPORT_PRODUCT_FIELD_NUMBER: _ClassVar[int]
    CONVICTION_FIELD_NUMBER: _ClassVar[int]
    STRATEGY_ACTION_FIELD_NUMBER: _ClassVar[int]
    product: str
    institution: str
    analyst_name: str
    price_implication: str
    horizon_bucket: str
    review_status: str
    date_from: str
    date_to: str
    as_of_available_at: str
    query: str
    limit: int
    offset: int
    horizon_group: str
    time_reference_role: str
    time_granularity: str
    report_product: str
    conviction: str
    strategy_action: str
    def __init__(self, product: _Optional[str] = ..., institution: _Optional[str] = ..., analyst_name: _Optional[str] = ..., price_implication: _Optional[str] = ..., horizon_bucket: _Optional[str] = ..., review_status: _Optional[str] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., as_of_available_at: _Optional[str] = ..., query: _Optional[str] = ..., limit: _Optional[int] = ..., offset: _Optional[int] = ..., horizon_group: _Optional[str] = ..., time_reference_role: _Optional[str] = ..., time_granularity: _Optional[str] = ..., report_product: _Optional[str] = ..., conviction: _Optional[str] = ..., strategy_action: _Optional[str] = ...) -> None: ...

class QueryViewsResponse(_message.Message):
    __slots__ = ("views", "total_count", "has_more")
    VIEWS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_COUNT_FIELD_NUMBER: _ClassVar[int]
    HAS_MORE_FIELD_NUMBER: _ClassVar[int]
    views: _containers.RepeatedCompositeFieldContainer[ViewItem]
    total_count: int
    has_more: bool
    def __init__(self, views: _Optional[_Iterable[_Union[ViewItem, _Mapping]]] = ..., total_count: _Optional[int] = ..., has_more: _Optional[bool] = ...) -> None: ...

class QueryFactsRequest(_message.Message):
    __slots__ = ("canonical_product", "canonical_metric", "metric_category", "institution", "review_status", "date_from", "date_to", "as_of_available_at", "query", "limit", "offset")
    CANONICAL_PRODUCT_FIELD_NUMBER: _ClassVar[int]
    CANONICAL_METRIC_FIELD_NUMBER: _ClassVar[int]
    METRIC_CATEGORY_FIELD_NUMBER: _ClassVar[int]
    INSTITUTION_FIELD_NUMBER: _ClassVar[int]
    REVIEW_STATUS_FIELD_NUMBER: _ClassVar[int]
    DATE_FROM_FIELD_NUMBER: _ClassVar[int]
    DATE_TO_FIELD_NUMBER: _ClassVar[int]
    AS_OF_AVAILABLE_AT_FIELD_NUMBER: _ClassVar[int]
    QUERY_FIELD_NUMBER: _ClassVar[int]
    LIMIT_FIELD_NUMBER: _ClassVar[int]
    OFFSET_FIELD_NUMBER: _ClassVar[int]
    canonical_product: str
    canonical_metric: str
    metric_category: str
    institution: str
    review_status: str
    date_from: str
    date_to: str
    as_of_available_at: str
    query: str
    limit: int
    offset: int
    def __init__(self, canonical_product: _Optional[str] = ..., canonical_metric: _Optional[str] = ..., metric_category: _Optional[str] = ..., institution: _Optional[str] = ..., review_status: _Optional[str] = ..., date_from: _Optional[str] = ..., date_to: _Optional[str] = ..., as_of_available_at: _Optional[str] = ..., query: _Optional[str] = ..., limit: _Optional[int] = ..., offset: _Optional[int] = ...) -> None: ...

class QueryFactsResponse(_message.Message):
    __slots__ = ("facts", "total_count", "has_more")
    FACTS_FIELD_NUMBER: _ClassVar[int]
    TOTAL_COUNT_FIELD_NUMBER: _ClassVar[int]
    HAS_MORE_FIELD_NUMBER: _ClassVar[int]
    facts: _containers.RepeatedCompositeFieldContainer[FactItem]
    total_count: int
    has_more: bool
    def __init__(self, facts: _Optional[_Iterable[_Union[FactItem, _Mapping]]] = ..., total_count: _Optional[int] = ..., has_more: _Optional[bool] = ...) -> None: ...

class GetNhciBacktestRequest(_message.Message):
    __slots__ = ("window_days",)
    WINDOW_DAYS_FIELD_NUMBER: _ClassVar[int]
    window_days: int
    def __init__(self, window_days: _Optional[int] = ...) -> None: ...

class GetNhciBacktestResponse(_message.Message):
    __slots__ = ("window_days", "computed_at", "payload_json")
    WINDOW_DAYS_FIELD_NUMBER: _ClassVar[int]
    COMPUTED_AT_FIELD_NUMBER: _ClassVar[int]
    PAYLOAD_JSON_FIELD_NUMBER: _ClassVar[int]
    window_days: int
    computed_at: str
    payload_json: str
    def __init__(self, window_days: _Optional[int] = ..., computed_at: _Optional[str] = ..., payload_json: _Optional[str] = ...) -> None: ...

class GetImaSessionStatusRequest(_message.Message):
    __slots__ = ()
    def __init__(self) -> None: ...

class ImaSyncJob(_message.Message):
    __slots__ = ("state", "stage", "message", "discovered", "downloaded", "failed", "catalog_pages", "catalog_entries", "new_reports", "download_total")
    STATE_FIELD_NUMBER: _ClassVar[int]
    STAGE_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    DISCOVERED_FIELD_NUMBER: _ClassVar[int]
    DOWNLOADED_FIELD_NUMBER: _ClassVar[int]
    FAILED_FIELD_NUMBER: _ClassVar[int]
    CATALOG_PAGES_FIELD_NUMBER: _ClassVar[int]
    CATALOG_ENTRIES_FIELD_NUMBER: _ClassVar[int]
    NEW_REPORTS_FIELD_NUMBER: _ClassVar[int]
    DOWNLOAD_TOTAL_FIELD_NUMBER: _ClassVar[int]
    state: str
    stage: str
    message: str
    discovered: int
    downloaded: int
    failed: int
    catalog_pages: int
    catalog_entries: int
    new_reports: int
    download_total: int
    def __init__(self, state: _Optional[str] = ..., stage: _Optional[str] = ..., message: _Optional[str] = ..., discovered: _Optional[int] = ..., downloaded: _Optional[int] = ..., failed: _Optional[int] = ..., catalog_pages: _Optional[int] = ..., catalog_entries: _Optional[int] = ..., new_reports: _Optional[int] = ..., download_total: _Optional[int] = ...) -> None: ...

class GetImaSessionStatusResponse(_message.Message):
    __slots__ = ("ok", "state", "logged_in", "qr_available", "resume_only", "message", "error_code", "qr_data_url", "job")
    OK_FIELD_NUMBER: _ClassVar[int]
    STATE_FIELD_NUMBER: _ClassVar[int]
    LOGGED_IN_FIELD_NUMBER: _ClassVar[int]
    QR_AVAILABLE_FIELD_NUMBER: _ClassVar[int]
    RESUME_ONLY_FIELD_NUMBER: _ClassVar[int]
    MESSAGE_FIELD_NUMBER: _ClassVar[int]
    ERROR_CODE_FIELD_NUMBER: _ClassVar[int]
    QR_DATA_URL_FIELD_NUMBER: _ClassVar[int]
    JOB_FIELD_NUMBER: _ClassVar[int]
    ok: bool
    state: str
    logged_in: bool
    qr_available: bool
    resume_only: bool
    message: str
    error_code: str
    qr_data_url: str
    job: ImaSyncJob
    def __init__(self, ok: _Optional[bool] = ..., state: _Optional[str] = ..., logged_in: _Optional[bool] = ..., qr_available: _Optional[bool] = ..., resume_only: _Optional[bool] = ..., message: _Optional[str] = ..., error_code: _Optional[str] = ..., qr_data_url: _Optional[str] = ..., job: _Optional[_Union[ImaSyncJob, _Mapping]] = ...) -> None: ...

class TriggerImaActionRequest(_message.Message):
    __slots__ = ("action", "refresh")
    ACTION_FIELD_NUMBER: _ClassVar[int]
    REFRESH_FIELD_NUMBER: _ClassVar[int]
    action: str
    refresh: bool
    def __init__(self, action: _Optional[str] = ..., refresh: _Optional[bool] = ...) -> None: ...
