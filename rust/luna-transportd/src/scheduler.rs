use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use futures_util::StreamExt;
use reqwest::header::{ACCEPT, AUTHORIZATION, CONTENT_TYPE};
use serde::Serialize;
use serde_json::Value;
use tokio::sync::Notify;

use crate::config::{ResolvedDaemonConfig, ResolvedGatewayConfig, SecretString};
use crate::diagnostic::{classify_provider_error, TransportDiagnostic};
use crate::payload::{build_responses_payload, StructuredRequest};
use crate::sse::{SseOutcome, SseStreamParser, TokenUsage};
use crate::strict_json::{self, JsonError};

#[derive(Debug, Clone, Serialize)]
pub struct StructuredResponse {
    pub ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub payload: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub raw_output: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub returned_model: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub usage: Option<TokenUsage>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub gateway_id: Option<String>,
    pub attempts: usize,
    pub latency_ms: u64,
    pub diagnostic: TransportDiagnostic,
}

#[derive(Debug, Clone, Serialize)]
pub struct GatewayMetrics {
    pub id: String,
    pub max_concurrency: usize,
    pub weight: f64,
    pub in_flight: usize,
    pub ewma_ms: f64,
    pub in_cooldown: bool,
    pub cooldown_remaining_ms: u64,
    pub ok: u64,
    pub timeout: u64,
    pub rate_limited: u64,
    pub http_5xx: u64,
    pub http_4xx: u64,
    pub transport_err: u64,
    pub input_tokens: u64,
    pub cached_tokens: u64,
    pub output_tokens: u64,
    pub reasoning_tokens: u64,
}

#[derive(Debug, Clone, Serialize)]
pub struct DaemonMetrics {
    pub uptime_seconds: u64,
    pub draining: bool,
    pub in_flight_total: usize,
    pub gateways: Vec<GatewayMetrics>,
}

#[derive(Debug, Clone, Serialize)]
pub struct HealthStatus {
    pub status: &'static str,
    pub draining: bool,
    pub gateways_total: usize,
    pub gateways_healthy: usize,
    pub in_flight_total: usize,
    pub uptime_seconds: u64,
    pub structured_output_contract: &'static str,
}

pub struct GatewayState {
    pub id: String,
    base_url: String,
    api_key: SecretString,
    client: reqwest::Client,
    pub max_concurrency: usize,
    pub weight: f64,
    pub timeout_seconds: f64,
    pub allowed_models: Vec<String>,
    in_flight: AtomicUsize,
    ewma_ms: Mutex<f64>,
    cooldown_until: Mutex<Option<Instant>>,
    ok_count: AtomicU64,
    timeout_count: AtomicU64,
    rate_limited_count: AtomicU64,
    http_5xx_count: AtomicU64,
    http_4xx_count: AtomicU64,
    transport_err_count: AtomicU64,
    input_tokens: AtomicU64,
    cached_tokens: AtomicU64,
    output_tokens: AtomicU64,
    reasoning_tokens: AtomicU64,
}

impl GatewayState {
    fn from_config(cfg: &ResolvedGatewayConfig, ewma_initial_ms: f64) -> Result<Self, String> {
        let mut builder = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(15))
            .pool_max_idle_per_host(cfg.max_concurrency)
            .pool_idle_timeout(Duration::from_secs(90))
            .tcp_keepalive(Duration::from_secs(30));

        if cfg.no_proxy {
            builder = builder.no_proxy();
        }

        if let Some(ref pem_bytes) = cfg.ca_cert_pem {
            let certs = reqwest::Certificate::from_pem_bundle(pem_bytes).map_err(|e| {
                format!(
                    "gateway '{}' failed to parse PEM CA bundle: {e}",
                    cfg.id
                )
            })?;
            if certs.is_empty() {
                return Err(format!(
                    "gateway '{}' CA bundle contained zero valid certificates",
                    cfg.id
                ));
            }
            for cert in certs {
                builder = builder.add_root_certificate(cert);
            }
        }

        let client = builder
            .build()
            .map_err(|e| format!("gateway '{}' failed to build HTTP client: {e}", cfg.id))?;

        Ok(Self {
            id: cfg.id.clone(),
            base_url: cfg.base_url.clone(),
            api_key: cfg.api_key.clone(),
            client,
            max_concurrency: cfg.max_concurrency,
            weight: cfg.weight,
            timeout_seconds: cfg.timeout_seconds,
            allowed_models: cfg.allowed_models.clone(),
            in_flight: AtomicUsize::new(0),
            ewma_ms: Mutex::new(ewma_initial_ms),
            cooldown_until: Mutex::new(None),
            ok_count: AtomicU64::new(0),
            timeout_count: AtomicU64::new(0),
            rate_limited_count: AtomicU64::new(0),
            http_5xx_count: AtomicU64::new(0),
            http_4xx_count: AtomicU64::new(0),
            transport_err_count: AtomicU64::new(0),
            input_tokens: AtomicU64::new(0),
            cached_tokens: AtomicU64::new(0),
            output_tokens: AtomicU64::new(0),
            reasoning_tokens: AtomicU64::new(0),
        })
    }

    fn supports_model(&self, model: &str) -> bool {
        self.allowed_models.is_empty() || self.allowed_models.iter().any(|m| m == model)
    }

    fn current_ewma(&self) -> f64 {
        *self.ewma_ms.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn update_ewma(&self, latency_ms: f64, alpha: f64) {
        let mut guard = self.ewma_ms.lock().unwrap_or_else(|e| e.into_inner());
        let clamped = latency_ms.max(1.0);
        *guard = alpha * clamped + (1.0 - alpha) * *guard;
    }

    fn cooldown_remaining(&self, now: Instant) -> Option<Duration> {
        let guard = self.cooldown_until.lock().unwrap_or_else(|e| e.into_inner());
        match *guard {
            Some(until) if until > now => Some(until.duration_since(now)),
            _ => None,
        }
    }

    fn set_cooldown(&self, dur: Duration) {
        if dur.is_zero() {
            return;
        }
        let target = Instant::now() + dur;
        let mut guard = self.cooldown_until.lock().unwrap_or_else(|e| e.into_inner());
        match *guard {
            Some(prev) if prev >= target => {}
            _ => *guard = Some(target),
        }
    }

    fn clear_cooldown(&self) {
        let mut guard = self.cooldown_until.lock().unwrap_or_else(|e| e.into_inner());
        *guard = None;
    }

    fn metrics(&self, now: Instant) -> GatewayMetrics {
        let rem = self.cooldown_remaining(now);
        let ewma = (self.current_ewma() * 100.0).round() / 100.0;
        GatewayMetrics {
            id: self.id.clone(),
            max_concurrency: self.max_concurrency,
            weight: self.weight,
            in_flight: self.in_flight.load(Ordering::Relaxed),
            ewma_ms: ewma,
            in_cooldown: rem.is_some(),
            cooldown_remaining_ms: rem.map(|d| d.as_millis() as u64).unwrap_or(0),
            ok: self.ok_count.load(Ordering::Relaxed),
            timeout: self.timeout_count.load(Ordering::Relaxed),
            rate_limited: self.rate_limited_count.load(Ordering::Relaxed),
            http_5xx: self.http_5xx_count.load(Ordering::Relaxed),
            http_4xx: self.http_4xx_count.load(Ordering::Relaxed),
            transport_err: self.transport_err_count.load(Ordering::Relaxed),
            input_tokens: self.input_tokens.load(Ordering::Relaxed),
            cached_tokens: self.cached_tokens.load(Ordering::Relaxed),
            output_tokens: self.output_tokens.load(Ordering::Relaxed),
            reasoning_tokens: self.reasoning_tokens.load(Ordering::Relaxed),
        }
    }
}

struct InFlightGuard {
    gateway: Arc<GatewayState>,
    notify: Arc<Notify>,
}

impl Drop for InFlightGuard {
    fn drop(&mut self) {
        self.gateway.in_flight.fetch_sub(1, Ordering::AcqRel);
        self.notify.notify_waiters();
    }
}

enum AttemptOutcome {
    Success {
        payload: Value,
        raw_output: Option<String>,
        returned_model: Option<String>,
        usage: TokenUsage,
        diagnostic: TransportDiagnostic,
    },
    Failed {
        diagnostic: TransportDiagnostic,
        retryable: bool,
    },
}

pub struct TransportPool {
    gateways: Vec<Arc<GatewayState>>,
    allowed_image_roots: Vec<PathBuf>,
    default_timeout_seconds: f64,
    max_attempts: usize,
    cooldown_429: Duration,
    cooldown_5xx: Duration,
    cooldown_transport: Duration,
    ewma_alpha: f64,
    select_lock: Mutex<()>,
    tie_break: AtomicUsize,
    capacity_notify: Arc<Notify>,
    draining: AtomicBool,
    started_at: Instant,
}

impl TransportPool {
    pub fn new(cfg: ResolvedDaemonConfig) -> Result<Self, String> {
        let mut gateways = Vec::with_capacity(cfg.gateways.len());
        for gw_cfg in &cfg.gateways {
            gateways.push(Arc::new(GatewayState::from_config(
                gw_cfg,
                cfg.ewma_initial_ms,
            )?));
        }
        Ok(Self {
            gateways,
            allowed_image_roots: cfg.allowed_image_roots,
            default_timeout_seconds: cfg.default_timeout_seconds,
            max_attempts: cfg.max_attempts,
            cooldown_429: Duration::from_secs_f64(cfg.cooldown_429_seconds.max(0.0)),
            cooldown_5xx: Duration::from_secs_f64(cfg.cooldown_5xx_seconds.max(0.0)),
            cooldown_transport: Duration::from_secs_f64(cfg.cooldown_transport_seconds.max(0.0)),
            ewma_alpha: cfg.ewma_alpha,
            select_lock: Mutex::new(()),
            tie_break: AtomicUsize::new(0),
            capacity_notify: Arc::new(Notify::new()),
            draining: AtomicBool::new(false),
            started_at: Instant::now(),
        })
    }

    pub fn set_draining(&self) {
        self.draining.store(true, Ordering::Release);
    }

    pub fn is_draining(&self) -> bool {
        self.draining.load(Ordering::Acquire)
    }

    pub fn in_flight_total(&self) -> usize {
        self.gateways
            .iter()
            .map(|g| g.in_flight.load(Ordering::Relaxed))
            .sum()
    }

    pub fn health(&self) -> HealthStatus {
        let now = Instant::now();
        let healthy = self
            .gateways
            .iter()
            .filter(|g| g.cooldown_remaining(now).is_none())
            .count();
        HealthStatus {
            status: if self.is_draining() { "draining" } else { "ok" },
            draining: self.is_draining(),
            gateways_total: self.gateways.len(),
            gateways_healthy: healthy,
            in_flight_total: self.in_flight_total(),
            uptime_seconds: self.started_at.elapsed().as_secs(),
            structured_output_contract: "unique-json-keys-raw-opt-in-v1",
        }
    }

    pub fn metrics(&self) -> DaemonMetrics {
        let now = Instant::now();
        DaemonMetrics {
            uptime_seconds: self.started_at.elapsed().as_secs(),
            draining: self.is_draining(),
            in_flight_total: self.in_flight_total(),
            gateways: self.gateways.iter().map(|g| g.metrics(now)).collect(),
        }
    }

    /// Expose allowed roots for testing/verification.
    pub fn allowed_image_roots(&self) -> &[PathBuf] {
        &self.allowed_image_roots
    }

    /// Acquire the best eligible gateway slot using Least-In-Flight + EWMA Latency-Aware scheduling:
    /// minimizes `(in_flight + 1) * ewma_ms / weight`.
    async fn acquire_gateway(
        &self,
        model: &str,
        excluded: &HashSet<String>,
        deadline: Instant,
    ) -> Option<InFlightGuard> {
        loop {
            let now = Instant::now();
            if now >= deadline {
                return None;
            }

            // Register and enable the waiter BEFORE locking `select_lock` so an
            // `InFlightGuard::drop` calling `notify_waiters()` concurrently cannot
            // be missed and cause up to 200ms saturation wakeup latency.
            let notified = self.capacity_notify.notified();
            tokio::pin!(notified);
            notified.as_mut().enable();

            let wait_dur = {
                let _lock = self.select_lock.lock().unwrap_or_else(|e| e.into_inner());
                let start_offset = self.tie_break.fetch_add(1, Ordering::Relaxed);
                let n = self.gateways.len();

                let mut best_idx: Option<usize> = None;
                let mut best_score = f64::INFINITY;
                let mut soonest_cooldown: Option<Duration> = None;
                let mut any_at_capacity = false;

                for step in 0..n {
                    let idx = (start_offset + step) % n;
                    let gw = &self.gateways[idx];
                    if excluded.contains(&gw.id) || !gw.supports_model(model) {
                        continue;
                    }
                    if let Some(cd) = gw.cooldown_remaining(now) {
                        soonest_cooldown = Some(match soonest_cooldown {
                            Some(prev) => prev.min(cd),
                            None => cd,
                        });
                        continue;
                    }
                    let inflight = gw.in_flight.load(Ordering::Acquire);
                    if inflight >= gw.max_concurrency {
                        any_at_capacity = true;
                        continue;
                    }
                    let ewma = gw.current_ewma();
                    let score = ((inflight as f64) + 1.0) * ewma / gw.weight;
                    if score < best_score - 1e-6 {
                        best_score = score;
                        best_idx = Some(idx);
                    }
                }

                if let Some(idx) = best_idx {
                    let gw = Arc::clone(&self.gateways[idx]);
                    gw.in_flight.fetch_add(1, Ordering::AcqRel);
                    return Some(InFlightGuard {
                        gateway: gw,
                        notify: Arc::clone(&self.capacity_notify),
                    });
                }

                let remaining = deadline.saturating_duration_since(now);
                if any_at_capacity {
                    remaining.min(Duration::from_millis(200))
                } else {
                    // All remaining non-excluded gateways are in cooldown (or none remain).
                    let cd = soonest_cooldown?;
                    if cd >= remaining {
                        return None;
                    }
                    cd.min(Duration::from_millis(250))
                }
            };

            let _ = tokio::time::timeout(wait_dur, notified).await;
        }
    }

    pub async fn execute_structured(&self, req: StructuredRequest) -> Result<StructuredResponse, (u16, Value)> {
        let req_started = Instant::now();
        let body = match build_responses_payload(&req, &self.allowed_image_roots) {
            Ok(b) => b,
            Err(ve) => {
                let diag = TransportDiagnostic {
                    category: if ve.code == "invalid_schema" {
                        "schema_rejected".to_string()
                    } else {
                        "cli_execution_failed".to_string()
                    },
                    exit_code: Some(1),
                    http_statuses: vec![400],
                    error_codes: vec!["invalid_request_error".to_string()],
                    error_params: Vec::new(),
                    schema_paths: Vec::new(),
                    schema_keywords: Vec::new(),
                    event_types: Vec::new(),
                    turn_completed: false,
                    stderr_present: false,
                    raw_provider_output_persisted: false,
                    tool_policy: if req.forbid_tools { "forbid" } else { "allow" }.to_string(),
                    tool_policy_violation: false,
                    tool_call_count: 0,
                    tool_type_counts: Default::default(),
                    tool_event_count: 0,
                    tool_call_count_exact: true,
                    unrecognized_item_event_count: 0,
                    unrecognized_envelope_count: 0,
                    unparsed_stdout_line_count: 0,
                    tool_audit_complete: true,
                    incomplete_reason: None,
                };
                return Err((
                    400,
                    serde_json::json!({
                        "ok": false,
                        "error_code": ve.code,
                        "error": ve.message,
                        "attempts": 0,
                        "latency_ms": req_started.elapsed().as_millis() as u64,
                        "diagnostic": diag,
                    }),
                ));
            }
        };

        if !self.gateways.iter().any(|g| g.supports_model(&req.model)) {
            let mut diag = TransportDiagnostic::transport_error(req.forbid_tools, "unsupported_model");
            diag.category = "model_rejected".to_string();
            return Ok(StructuredResponse {
                ok: false,
                payload: None,
                raw_output: None,
                returned_model: None,
                usage: None,
                gateway_id: None,
                attempts: 0,
                latency_ms: req_started.elapsed().as_millis() as u64,
                diagnostic: diag,
            });
        }

        let caller_timeout = Duration::from_secs_f64(
            req.timeout_seconds
                .unwrap_or(self.default_timeout_seconds)
                .max(0.05),
        );
        let deadline = req_started + caller_timeout;
        let max_attempts = self.max_attempts.max(1);
        let mut excluded: HashSet<String> = HashSet::new();
        let mut attempts = 0usize;
        let mut last_gateway_id: Option<String> = None;
        let mut last_diagnostic = TransportDiagnostic::transport_error(req.forbid_tools, "connection_error");

        while attempts < max_attempts {
            if Instant::now() >= deadline {
                last_diagnostic = TransportDiagnostic::timeout(req.forbid_tools);
                break;
            }

            let guard = match self.acquire_gateway(&req.model, &excluded, deadline).await {
                Some(g) => g,
                None => {
                    if Instant::now() >= deadline {
                        last_diagnostic = TransportDiagnostic::timeout(req.forbid_tools);
                    }
                    break;
                }
            };

            attempts += 1;
            let gw = Arc::clone(&guard.gateway);
            last_gateway_id = Some(gw.id.clone());

            let gw_timeout = Duration::from_secs_f64(gw.timeout_seconds);
            let now = Instant::now();
            let remaining = deadline.saturating_duration_since(now);
            let attempt_deadline = now + remaining.min(gw_timeout);

            let outcome = self
                .execute_attempt(&gw, &body, &req, attempt_deadline)
                .await;
            drop(guard);

            match outcome {
                AttemptOutcome::Success {
                    payload,
                    raw_output,
                    returned_model,
                    usage,
                    diagnostic,
                } => {
                    return Ok(StructuredResponse {
                        ok: true,
                        payload: Some(payload),
                        raw_output,
                        returned_model,
                        usage: Some(usage),
                        gateway_id: Some(gw.id.clone()),
                        attempts,
                        latency_ms: req_started.elapsed().as_millis() as u64,
                        diagnostic,
                    });
                }
                AttemptOutcome::Failed {
                    diagnostic,
                    retryable,
                } => {
                    last_diagnostic = diagnostic;
                    if !retryable {
                        break;
                    }
                    // Exclude this gateway so failover picks a DIFFERENT healthy gateway.
                    excluded.insert(gw.id.clone());
                    if excluded.len() >= self.gateways.len() {
                        break;
                    }
                }
            }
        }

        Ok(StructuredResponse {
            ok: false,
            payload: None,
            raw_output: None,
            returned_model: None,
            usage: None,
            gateway_id: last_gateway_id,
            attempts,
            latency_ms: req_started.elapsed().as_millis() as u64,
            diagnostic: last_diagnostic,
        })
    }

    async fn execute_attempt(
        &self,
        gw: &GatewayState,
        body: &Value,
        req: &StructuredRequest,
        attempt_deadline: Instant,
    ) -> AttemptOutcome {
        let started = Instant::now();
        let fut = async {
            let resp = gw
                .client
                .post(&gw.base_url)
                .header(AUTHORIZATION, format!("Bearer {}", gw.api_key.expose()))
                .header(CONTENT_TYPE, "application/json")
                .header(ACCEPT, "text/event-stream")
                .json(body)
                .send()
                .await;

            let resp = match resp {
                Ok(r) => r,
                Err(err) => {
                    if err.is_timeout() {
                        gw.timeout_count.fetch_add(1, Ordering::Relaxed);
                        gw.set_cooldown(Duration::from_secs(2));
                        return AttemptOutcome::Failed {
                            diagnostic: TransportDiagnostic::timeout(req.forbid_tools),
                            retryable: true,
                        };
                    }
                    gw.transport_err_count.fetch_add(1, Ordering::Relaxed);
                    gw.set_cooldown(self.cooldown_transport);
                    return AttemptOutcome::Failed {
                        diagnostic: TransportDiagnostic::transport_error(
                            req.forbid_tools,
                            "connection_error",
                        ),
                        retryable: true,
                    };
                }
            };

            let status = resp.status();
            let status_code = status.as_u16();

            if !status.is_success() {
                // Read capped body in memory for allowlisted classification ONLY; never log or persist.
                let mut err_bytes = Vec::new();
                let mut stream = resp.bytes_stream();
                while let Some(chunk) = stream.next().await {
                    if let Ok(b) = chunk {
                        let space = 65536usize.saturating_sub(err_bytes.len());
                        if space == 0 {
                            break;
                        }
                        err_bytes.extend_from_slice(&b[..b.len().min(space)]);
                    } else {
                        break;
                    }
                }
                let raw_text = String::from_utf8_lossy(&err_bytes);
                let diag = classify_provider_error(
                    Some(status_code),
                    &raw_text,
                    Some(&req.schema),
                    Vec::new(),
                    req.forbid_tools,
                );

                let retryable = if status_code == 429 || diag.category == "rate_or_quota_rejected" {
                    gw.rate_limited_count.fetch_add(1, Ordering::Relaxed);
                    gw.set_cooldown(self.cooldown_429);
                    true
                } else if status_code >= 500 {
                    gw.http_5xx_count.fetch_add(1, Ordering::Relaxed);
                    gw.set_cooldown(self.cooldown_5xx);
                    true
                } else if status_code == 408 {
                    gw.timeout_count.fetch_add(1, Ordering::Relaxed);
                    gw.set_cooldown(Duration::from_secs(2));
                    true
                } else {
                    // 400 / schema_rejected / 401 / 403 / 404 / 422 -> NEVER retry!
                    gw.http_4xx_count.fetch_add(1, Ordering::Relaxed);
                    false
                };

                return AttemptOutcome::Failed {
                    diagnostic: diag,
                    retryable,
                };
            }

            // 2xx: stream SSE incrementally.
            let mut parser = SseStreamParser::new();
            let mut stream = resp.bytes_stream();
            while let Some(item) = stream.next().await {
                match item {
                    Ok(chunk) => parser.push_bytes(&chunk),
                    Err(err) => {
                        if err.is_timeout() {
                            gw.timeout_count.fetch_add(1, Ordering::Relaxed);
                            gw.set_cooldown(Duration::from_secs(2));
                            return AttemptOutcome::Failed {
                                diagnostic: TransportDiagnostic::timeout(req.forbid_tools),
                                retryable: true,
                            };
                        }
                        gw.transport_err_count.fetch_add(1, Ordering::Relaxed);
                        gw.set_cooldown(self.cooldown_transport);
                        return AttemptOutcome::Failed {
                            diagnostic: TransportDiagnostic::transport_error(
                                req.forbid_tools,
                                "connection_error",
                            ),
                            retryable: true,
                        };
                    }
                }
            }

            match parser.finish(status_code, Some(&req.schema), req.forbid_tools) {
                SseOutcome::Completed(done) => {
                    let diag = TransportDiagnostic::success(
                        status_code,
                        done.event_types,
                        req.forbid_tools,
                        done.tool_audit,
                    );
                    if diag.tool_policy_violation {
                        return AttemptOutcome::Failed {
                            diagnostic: diag,
                            retryable: false,
                        };
                    }
                    let parsed = match strict_json::parse(&done.output_text) {
                        Ok(v) if v.is_object() => v,
                        invalid => {
                            let mut diagnostic = TransportDiagnostic::invalid_json_output(
                                status_code,
                                diag.event_types,
                                req.forbid_tools,
                            );
                            if matches!(invalid, Err(JsonError::DuplicateKey)) {
                                diagnostic.error_codes.push("duplicate_json_key".to_string());
                            }
                            return AttemptOutcome::Failed {
                                diagnostic,
                                retryable: false,
                            };
                        }
                    };

                    let elapsed_ms = started.elapsed().as_secs_f64() * 1000.0;
                    gw.update_ewma(elapsed_ms, self.ewma_alpha);
                    gw.clear_cooldown();
                    gw.ok_count.fetch_add(1, Ordering::Relaxed);
                    gw.input_tokens
                        .fetch_add(done.usage.input_tokens, Ordering::Relaxed);
                    gw.cached_tokens
                        .fetch_add(done.usage.cached_input_tokens, Ordering::Relaxed);
                    gw.output_tokens
                        .fetch_add(done.usage.output_tokens, Ordering::Relaxed);
                    gw.reasoning_tokens
                        .fetch_add(done.usage.reasoning_output_tokens, Ordering::Relaxed);

                    AttemptOutcome::Success {
                        payload: parsed,
                        raw_output: req.include_raw_output.then_some(done.output_text),
                        returned_model: done.returned_model,
                        usage: done.usage,
                        diagnostic: diag,
                    }
                }
                SseOutcome::Incomplete {
                    event_types,
                    reason,
                    retryable,
                } => {
                    if retryable {
                        gw.transport_err_count.fetch_add(1, Ordering::Relaxed);
                        gw.set_cooldown(self.cooldown_transport);
                    }
                    AttemptOutcome::Failed {
                        diagnostic: TransportDiagnostic::incomplete_turn(
                            Some(status_code),
                            event_types,
                            req.forbid_tools,
                            reason.as_deref(),
                        ),
                        retryable,
                    }
                }
                SseOutcome::Error {
                    diagnostic,
                    retryable,
                } => {
                    if diagnostic.category == "rate_or_quota_rejected" {
                        gw.rate_limited_count.fetch_add(1, Ordering::Relaxed);
                        gw.set_cooldown(self.cooldown_429);
                    } else if retryable {
                        gw.http_5xx_count.fetch_add(1, Ordering::Relaxed);
                        gw.set_cooldown(self.cooldown_5xx);
                    } else {
                        gw.http_4xx_count.fetch_add(1, Ordering::Relaxed);
                    }
                    AttemptOutcome::Failed {
                        diagnostic,
                        retryable,
                    }
                }
            }
        };

        let tokio_deadline = tokio::time::Instant::from_std(attempt_deadline);
        match tokio::time::timeout_at(tokio_deadline, fut).await {
            Ok(outcome) => outcome,
            Err(_) => {
                gw.timeout_count.fetch_add(1, Ordering::Relaxed);
                gw.set_cooldown(Duration::from_secs(2));
                AttemptOutcome::Failed {
                    diagnostic: TransportDiagnostic::timeout(req.forbid_tools),
                    retryable: true,
                }
            }
        }
    }
}
