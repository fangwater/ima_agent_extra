use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use axum::extract::State;
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::post;
use axum::Router;
use serde_json::{json, Value};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, UnixStream};

use luna_transportd::config::{DaemonConfig, GatewayConfig};
use luna_transportd::payload::StructuredRequest;
use luna_transportd::scheduler::TransportPool;
use luna_transportd::sse::{SseOutcome, SseStreamParser};

fn temp_test_dir(prefix: &str) -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos()
        % 1_000_000_000;
    let dir = std::env::temp_dir().join(format!("lt-{prefix}-{}-{nanos}", std::process::id()));
    fs::create_dir_all(&dir).unwrap();
    dir
}

fn minimal_schema() -> Value {
    json!({
        "type": "object",
        "additionalProperties": false,
        "required": ["ok", "note"],
        "properties": {
            "ok": { "type": "boolean" },
            "note": { "type": "string" }
        }
    })
}

fn sample_request(schema: Value) -> StructuredRequest {
    StructuredRequest {
        model: "gpt-6-luna".to_string(),
        prompt: "Return ok=true".to_string(),
        instructions: Some("Return strict JSON only.".to_string()),
        schema,
        schema_name: "unit_test_schema".to_string(),
        reasoning_effort: Some("medium".to_string()),
        images: Vec::new(),
        timeout_seconds: Some(15.0),
        forbid_tools: true,
        max_output_tokens: None,
        prompt_cache_key: Some("luna-unit-cache-key".to_string()),
        include_raw_output: false,
    }
}

fn sse_completed_body(output_json: &str, model: &str, in_tok: u64, cached_tok: u64, out_tok: u64, reason_tok: u64) -> String {
    let completed = json!({
        "type": "response.completed",
        "response": {
            "id": "resp_test_1",
            "status": "completed",
            "model": model,
            "output_text": output_json,
            "output": [
                {
                    "type": "message",
                    "content": [
                        { "type": "output_text", "text": output_json }
                    ]
                }
            ],
            "usage": {
                "input_tokens": in_tok,
                "input_tokens_details": { "cached_tokens": cached_tok },
                "output_tokens": out_tok,
                "output_tokens_details": { "reasoning_tokens": reason_tok }
            }
        }
    });
    format!(
        "event: response.created\ndata: {{\"type\":\"response.created\",\"response\":{{\"id\":\"resp_test_1\"}}}}\n\n\
         event: response.completed\ndata: {}\n\n",
        completed
    )
}

#[derive(Clone)]
struct MockGatewayState {
    mode: MockMode,
    hits: Arc<AtomicUsize>,
    captured_bodies: Arc<Mutex<Vec<Value>>>,
    captured_auth: Arc<Mutex<Vec<String>>>,
}

#[derive(Clone)]
enum MockMode {
    Ok { delay_ms: u64, note: String },
    RawSse(String),
    Status { status: u16, body: String },
    SseResponseFailed { code: String, message: String },
    DropConnection,
    PrematureSseEof,
}

async fn spawn_mock_gateway(mode: MockMode) -> (String, MockGatewayState, tokio::task::JoinHandle<()>) {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let state = MockGatewayState {
        mode: mode.clone(),
        hits: Arc::new(AtomicUsize::new(0)),
        captured_bodies: Arc::new(Mutex::new(Vec::new())),
        captured_auth: Arc::new(Mutex::new(Vec::new())),
    };

    if matches!(mode, MockMode::DropConnection) {
        let hits = Arc::clone(&state.hits);
        let handle = tokio::spawn(async move {
            while let Ok((mut stream, _)) = listener.accept().await {
                hits.fetch_add(1, Ordering::SeqCst);
                let mut buf = [0u8; 1024];
                let _ = stream.read(&mut buf).await;
                let _ = stream.shutdown().await;
            }
        });
        return (format!("http://{addr}/v1/responses"), state, handle);
    }

    async fn handler(
        State(st): State<MockGatewayState>,
        headers: HeaderMap,
        body_bytes: axum::body::Bytes,
    ) -> Response {
        st.hits.fetch_add(1, Ordering::SeqCst);
        if let Some(auth) = headers.get("authorization").and_then(|v| v.to_str().ok()) {
            st.captured_auth.lock().unwrap().push(auth.to_string());
        }
        if let Ok(v) = serde_json::from_slice::<Value>(&body_bytes) {
            st.captured_bodies.lock().unwrap().push(v);
        }
        match &st.mode {
            MockMode::Ok { delay_ms, note } => {
                if *delay_ms > 0 {
                    tokio::time::sleep(Duration::from_millis(*delay_ms)).await;
                }
                let out = json!({"ok": true, "note": note}).to_string();
                let sse = sse_completed_body(&out, "gpt-6-luna", 220, 64, 48, 12);
                (
                    StatusCode::OK,
                    [("content-type", "text/event-stream")],
                    sse,
                )
                    .into_response()
            }
            MockMode::RawSse(body) => (
                StatusCode::OK,
                [("content-type", "text/event-stream")],
                body.clone(),
            )
                .into_response(),
            MockMode::Status { status, body } => (
                StatusCode::from_u16(*status).unwrap(),
                [("content-type", "application/json")],
                body.clone(),
            )
                .into_response(),
            MockMode::SseResponseFailed { code, message } => {
                let ev = json!({
                    "type": "response.failed",
                    "sequence_number": 0,
                    "response": {
                        "id": "resp_failed_test",
                        "object": "response",
                        "model": "gpt-6-luna",
                        "status": "failed",
                        "output": [],
                        "error": {
                            "code": code,
                            "message": message
                        }
                    }
                });
                (
                    StatusCode::OK,
                    [("content-type", "text/event-stream")],
                    format!("event: response.failed\ndata: {ev}\n\n"),
                )
                    .into_response()
            }
            MockMode::PrematureSseEof => (
                StatusCode::OK,
                [("content-type", "text/event-stream")],
                "event: response.created\ndata: {\"type\":\"response.created\"}\n\n".to_string(),
            )
                .into_response(),
            MockMode::DropConnection => unreachable!(),
        }
    }

    let app = Router::new()
        .route("/v1/responses", post(handler))
        .with_state(state.clone());

    let handle = tokio::spawn(async move {
        let _ = axum::serve(listener, app).await;
    });

    (format!("http://{addr}/v1/responses"), state, handle)
}

fn build_pool(root: &Path, gateways: Vec<GatewayConfig>, max_attempts: usize) -> TransportPool {
    let cfg = DaemonConfig {
        socket_path: root.join("test.sock"),
        allowed_image_roots: vec![root.to_path_buf()],
        default_timeout_seconds: 15.0,
        max_attempts,
        cooldown_429_seconds: 10.0,
        cooldown_5xx_seconds: 5.0,
        cooldown_transport_seconds: 5.0,
        ewma_alpha: 0.5,
        ewma_initial_ms: 100.0,
        gateways,
    };
    TransportPool::new(cfg.resolve(root).unwrap()).unwrap()
}

fn gw_cfg(id: &str, url: String, key: &str, max_conc: usize, weight: f64) -> GatewayConfig {
    GatewayConfig {
        id: id.to_string(),
        base_url: url,
        key_file: None,
        api_key: Some(key.to_string()),
        ca_cert_file: None,
        max_concurrency: max_conc,
        weight,
        timeout_seconds: 15.0,
        no_proxy: true,
        allowed_models: Vec::new(),
    }
}

#[tokio::test]
async fn duplicate_structured_keys_are_rejected_without_retry_or_raw_output() {
    let cases = [
        sse_completed_body(r#"{"ok":false,"ok":true,"note":"redacted"}"#, "gpt-6-luna", 1, 0, 1, 0),
        sse_completed_body(r#"{"ok":true,"note":[{"value":1,"\u0076alue":2}]}"#, "gpt-6-luna", 1, 0, 1, 0),
        concat!(
            "event: response.output_text.delta\ndata: {\"delta\":\"{\\\"ok\\\":false,\"}\n\n",
            "event: response.output_text.delta\ndata: {\"delta\":\"\\\"ok\\\":true}\"}\n\n",
            "event: response.completed\ndata: {\"response\":{\"status\":\"completed\"}}\n\n"
        )
        .to_string(),
        concat!(
            "event: response.completed\n",
            "data: {\"response\":{\"output_text\":\"{}\",\"output_text\":\"{\\\"ok\\\":true}\"}}\n\n"
        )
        .to_string(),
    ];
    for body in cases {
        let scratch = temp_test_dir("duplicate");
        let (upstream, state, mock) = spawn_mock_gateway(MockMode::RawSse(body)).await;
        let pool = build_pool(&scratch, vec![gw_cfg("local", upstream, "local-test-key", 1, 1.0)], 2);
        let mut request = sample_request(minimal_schema());
        request.include_raw_output = true;
        let response = pool.execute_structured(request).await.unwrap();
        assert!(!response.ok);
        assert_eq!(response.attempts, 1);
        assert_eq!(state.hits.load(Ordering::SeqCst), 1);
        assert_eq!(response.diagnostic.category, "invalid_json_output");
        assert_eq!(response.diagnostic.error_codes, ["duplicate_json_key"]);
        assert!(response.payload.is_none());
        assert!(response.raw_output.is_none());
        mock.abort();
        fs::remove_dir_all(scratch).unwrap();
    }
}

#[tokio::test]
async fn successful_unique_json_preserves_opt_in_text_and_legacy_payload() {
    let scratch = temp_test_dir("raw");
    let raw = " \n{\"ok\":true,\"note\":\"原文\",\"other\":[{\"item\":1},{\"item\":2}]}\n ";
    let (upstream, state, mock) = spawn_mock_gateway(MockMode::RawSse(sse_completed_body(
        raw, "gpt-6-luna", 1, 0, 1, 0,
    ))).await;
    let pool = build_pool(&scratch, vec![gw_cfg("local", upstream, "local-test-key", 1, 1.0)], 1);
    let mut request = sample_request(minimal_schema());
    let legacy = pool.execute_structured(request.clone()).await.unwrap();
    assert!(legacy.ok);
    assert!(serde_json::to_value(&legacy).unwrap().get("raw_output").is_none());
    request.include_raw_output = true;
    let strict = pool.execute_structured(request).await.unwrap();
    assert!(strict.ok);
    assert_eq!(strict.payload, legacy.payload);
    assert_eq!(strict.raw_output.as_deref(), Some(raw));
    assert!(state.captured_bodies.lock().unwrap().iter().all(|body| body.get("include_raw_output").is_none()));
    mock.abort();
    fs::remove_dir_all(scratch).unwrap();
}

#[test]
fn sse_invalid_utf8_cannot_produce_rewritten_raw_output() {
    let mut parser = SseStreamParser::new();
    parser.push_bytes(b"event: response.completed\ndata: {\"response\":{\"output_text\":\"\xff\"}}\n\n");
    match parser.finish(200, None, true) {
        SseOutcome::Error { diagnostic, retryable } => {
            assert_eq!(diagnostic.category, "invalid_json_output");
            assert!(!retryable);
        }
        _ => panic!("malformed UTF-8 must not be decoded lossily"),
    }
}

#[test]
fn sse_parser_handles_chunked_deltas_usage_and_tool_audit() {
    let mut parser = SseStreamParser::new();
    let part1 = "event: response.output_text.delta\ndata: {\"type\":\"response.output_text.delta\",\"delta\":\"{\\\"ok\\\":tr\"}\n\n";
    let part2 = "event: response.output_text.delta\ndata: {\"type\":\"response.output_text.delta\",\"delta\":\"ue,\\\"note\\\":\\\"hi\\\"}\"}\n\n";
    let completed = json!({
        "type": "response.completed",
        "response": {
            "status": "completed",
            "model": "gpt-6-luna",
            "output": [{"type": "message", "content": []}],
            "usage": {
                "input_tokens": 500,
                "input_tokens_details": {"cached_tokens": 128},
                "output_tokens": 75,
                "output_tokens_details": {"reasoning_tokens": 20}
            }
        }
    });
    let full = format!("{part1}{part2}data: {completed}\n\n");
    // Feed in tiny 7-byte slices to stress-test chunk boundary buffering.
    for chunk in full.as_bytes().chunks(7) {
        parser.push_bytes(chunk);
    }
    match parser.finish(200, None, true) {
        SseOutcome::Completed(done) => {
            assert_eq!(done.output_text, "{\"ok\":true,\"note\":\"hi\"}");
            assert_eq!(done.returned_model.as_deref(), Some("gpt-6-luna"));
            assert_eq!(done.usage.input_tokens, 500);
            assert_eq!(done.usage.cached_input_tokens, 128);
            assert_eq!(done.usage.output_tokens, 75);
            assert_eq!(done.usage.reasoning_output_tokens, 20);
            assert_eq!(done.tool_audit.tool_call_count, 0);
            assert!(done.tool_audit.tool_audit_complete);
        }
        other => panic!("expected Completed, got {other:?}"),
    }

    // Tool call detection when output contains function_call item.
    let mut tool_parser = SseStreamParser::new();
    let tool_ev = json!({
        "type": "response.completed",
        "response": {
            "status": "completed",
            "output_text": "{\"ok\":true,\"note\":\"x\"}",
            "output": [{"type": "function_call", "name": "shell"}]
        }
    });
    tool_parser.push_bytes(format!("data: {tool_ev}\n\n").as_bytes());
    match tool_parser.finish(200, None, true) {
        SseOutcome::Completed(done) => {
            assert_eq!(done.tool_audit.tool_call_count, 1);
            assert_eq!(done.tool_audit.tool_type_counts.get("function_call"), Some(&1));
        }
        other => panic!("expected Completed with tool audit, got {other:?}"),
    }
}

#[tokio::test]
async fn strict_schema_image_sandboxing_and_no_proxy() {
    let dir = temp_test_dir("schema-img");
    let png_path = dir.join("page1.png");
    // Minimal valid PNG header bytes for base64 encoding test.
    fs::write(&png_path, b"\x89PNG\r\n\x1a\nFAKEPNGDATA").unwrap();

    // Ensure an unreachable HTTP_PROXY does NOT break no_proxy=true gateways.
    std::env::set_var("HTTP_PROXY", "http://127.0.0.1:1");
    std::env::set_var("HTTPS_PROXY", "http://127.0.0.1:1");

    let (url, mock, handle) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 0,
        note: "from-mock".to_string(),
    })
    .await;

    let pool = build_pool(
        &dir,
        vec![gw_cfg("gw_primary", url, "sk-UNIT-TEST-SECRET-TOKEN", 4, 1.0)],
        2,
    );

    // 1) Valid request with sandboxed PNG image succeeds and forwards strict schema + data URL.
    let mut req = sample_request(minimal_schema());
    req.images = vec![png_path.to_string_lossy().into_owned()];
    let resp = pool.execute_structured(req).await.unwrap();
    assert!(resp.ok);
    assert_eq!(resp.gateway_id.as_deref(), Some("gw_primary"));
    assert_eq!(resp.attempts, 1);
    assert_eq!(resp.payload.as_ref().unwrap()["note"], "from-mock");
    let usage = resp.usage.as_ref().unwrap();
    assert_eq!(usage.input_tokens, 220);
    assert_eq!(usage.cached_input_tokens, 64);
    assert_eq!(usage.output_tokens, 48);
    assert_eq!(usage.reasoning_output_tokens, 12);

    {
        let captured = mock.captured_bodies.lock().unwrap();
        assert_eq!(captured.len(), 1);
        let sent = &captured[0];
        assert_eq!(sent["model"], "gpt-6-luna");
        assert_eq!(sent["store"], false);
        assert_eq!(sent["stream"], true);
        assert_eq!(sent["reasoning"]["effort"], "medium");
        assert_eq!(sent["text"]["format"]["type"], "json_schema");
        assert_eq!(sent["text"]["format"]["strict"], true);
        assert_eq!(sent["text"]["format"]["schema"], minimal_schema());
        assert_eq!(sent["prompt_cache_key"], "luna-unit-cache-key");
        let content = sent["input"][0]["content"].as_array().unwrap();
        assert_eq!(content.len(), 2);
        assert_eq!(content[1]["type"], "input_image");
        assert!(content[1]["image_url"]
            .as_str()
            .unwrap()
            .starts_with("data:image/png;base64,"));
        assert_eq!(
            mock.captured_auth.lock().unwrap()[0],
            "Bearer sk-UNIT-TEST-SECRET-TOKEN"
        );
    }

    // 2) Image path outside allowed_image_roots is rejected BEFORE hitting upstream.
    let outside_dir = temp_test_dir("outside");
    let outside_png = outside_dir.join("escape.png");
    fs::write(&outside_png, b"\x89PNG\r\n\x1a\nOUTSIDE").unwrap();
    let mut bad_req = sample_request(minimal_schema());
    bad_req.images = vec![outside_png.to_string_lossy().into_owned()];
    let err = pool.execute_structured(bad_req).await.unwrap_err();
    assert_eq!(err.0, 400);
    assert_eq!(err.1["error_code"], "invalid_image_path");
    assert_eq!(mock.hits.load(Ordering::SeqCst), 1);

    // 3) Zero secrets in response or metrics.
    let metrics_blob = serde_json::to_string(&pool.metrics()).unwrap();
    let resp_blob = serde_json::to_string(&resp).unwrap();
    for secret in ["sk-UNIT-TEST-SECRET-TOKEN", "127.0.0.1"] {
        assert!(!metrics_blob.contains(secret), "secret leaked in metrics: {secret}");
        assert!(!resp_blob.contains(secret), "secret leaked in response: {secret}");
    }

    handle.abort();
    let _ = fs::remove_dir_all(&dir);
    let _ = fs::remove_dir_all(&outside_dir);
}

#[test]
fn invalid_ca_cert_fails_closed() {
    let dir = temp_test_dir("bad-ca");
    let bad_pem = dir.join("bad.pem");
    fs::write(&bad_pem, b"NOT A VALID PEM CERTIFICATE").unwrap();
    let cfg = DaemonConfig {
        socket_path: dir.join("s.sock"),
        allowed_image_roots: vec![dir.clone()],
        default_timeout_seconds: 15.0,
        max_attempts: 1,
        cooldown_429_seconds: 5.0,
        cooldown_5xx_seconds: 5.0,
        cooldown_transport_seconds: 5.0,
        ewma_alpha: 0.2,
        ewma_initial_ms: 100.0,
        gateways: vec![GatewayConfig {
            id: "gw_bad_ca".to_string(),
            base_url: "https://example.invalid/v1/responses".to_string(),
            key_file: None,
            api_key: Some("sk-test".to_string()),
            ca_cert_file: Some(bad_pem),
            max_concurrency: 2,
            weight: 1.0,
            timeout_seconds: 10.0,
            no_proxy: true,
            allowed_models: Vec::new(),
        }],
    };
    let resolved = cfg.resolve(&dir).unwrap();
    let res = TransportPool::new(resolved);
    assert!(res.is_err(), "invalid PEM CA bundle must fail closed");
    let _ = fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn ewma_latency_aware_and_least_in_flight_scheduling() {
    let dir = temp_test_dir("ewma");
    let (fast_url, fast_mock, h1) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 5,
        note: "fast".to_string(),
    })
    .await;
    let (slow_url, slow_mock, h2) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 150,
        note: "slow".to_string(),
    })
    .await;

    let pool = Arc::new(build_pool(
        &dir,
        vec![
            gw_cfg("gw_fast", fast_url, "sk-fast", 1, 1.0),
            gw_cfg("gw_slow", slow_url, "sk-slow", 2, 1.0),
        ],
        2,
    ));

    // Warm both gateways with 2 concurrent requests so both update EWMA.
    let (r1, r2) = tokio::join!(
        pool.execute_structured(sample_request(minimal_schema())),
        pool.execute_structured(sample_request(minimal_schema())),
    );
    assert!(r1.unwrap().ok);
    assert!(r2.unwrap().ok);
    assert_eq!(fast_mock.hits.load(Ordering::SeqCst), 1);
    assert_eq!(slow_mock.hits.load(Ordering::SeqCst), 1);

    // Subsequent sequential requests should strongly route to gw_fast due to much lower EWMA.
    for _ in 0..5 {
        let r = pool
            .execute_structured(sample_request(minimal_schema()))
            .await
            .unwrap();
        assert!(r.ok);
        assert_eq!(r.gateway_id.as_deref(), Some("gw_fast"));
    }
    assert_eq!(fast_mock.hits.load(Ordering::SeqCst), 6);
    assert_eq!(slow_mock.hits.load(Ordering::SeqCst), 1);

    h1.abort();
    h2.abort();
    let _ = fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn cross_gateway_failover_on_429_5xx_and_drop_and_no_retry_on_400() {
    let dir = temp_test_dir("failover");
    let secret_err_429 = json!({
        "error": {
            "code": "rate_limit_exceeded",
            "message": "Rate limit reached for Bearer sk-SECRET-429 at https://private-gw.invalid"
        }
    })
    .to_string();
    let secret_err_503 = json!({
        "error": {
            "code": "server_error",
            "message": "Upstream overloaded Bearer sk-SECRET-503"
        }
    })
    .to_string();
    let secret_err_400 = json!({
        "error": {
            "type": "invalid_request_error",
            "code": "invalid_json_schema",
            "param": "text.format.schema",
            "message": "Invalid schema: schema.properties.ok.uniqueItems not allowed Bearer sk-SECRET-400"
        }
    })
    .to_string();

    // Case 1: 429 on gw_a fails over to gw_b and puts gw_a in cooldown.
    let (u429, m429, h429) = spawn_mock_gateway(MockMode::Status {
        status: 429,
        body: secret_err_429,
    })
    .await;
    let (uok, mok, hok) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 0,
        note: "backup-ok".to_string(),
    })
    .await;
    // Give gw_a higher weight so scheduler picks it first!
    let pool = build_pool(
        &dir,
        vec![
            gw_cfg("gw_429", u429, "sk-A-SECRET", 4, 10.0),
            gw_cfg("gw_ok", uok, "sk-B-SECRET", 4, 1.0),
        ],
        2,
    );
    let r = pool
        .execute_structured(sample_request(minimal_schema()))
        .await
        .unwrap();
    assert!(r.ok);
    assert_eq!(r.attempts, 2);
    assert_eq!(r.gateway_id.as_deref(), Some("gw_ok"));
    assert_eq!(m429.hits.load(Ordering::SeqCst), 1);
    assert_eq!(mok.hits.load(Ordering::SeqCst), 1);
    let metrics = pool.metrics();
    let gw_a_m = metrics.gateways.iter().find(|g| g.id == "gw_429").unwrap();
    assert_eq!(gw_a_m.rate_limited, 1);
    assert!(gw_a_m.in_cooldown);
    let blob = serde_json::to_string(&(&r, &metrics)).unwrap();
    for s in ["sk-SECRET-429", "sk-A-SECRET", "sk-B-SECRET", "private-gw.invalid"] {
        assert!(!blob.contains(s), "secret leaked: {s}");
    }
    h429.abort();
    hok.abort();

    // Case 2: 503 fails over to healthy gateway.
    let (u503, m503, h503) = spawn_mock_gateway(MockMode::Status {
        status: 503,
        body: secret_err_503,
    })
    .await;
    let (uok2, mok2, hok2) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 0,
        note: "ok-after-503".to_string(),
    })
    .await;
    let pool503 = build_pool(
        &dir,
        vec![
            gw_cfg("gw_503", u503, "sk-503", 4, 10.0),
            gw_cfg("gw_ok2", uok2, "sk-ok2", 4, 1.0),
        ],
        2,
    );
    let r503 = pool503
        .execute_structured(sample_request(minimal_schema()))
        .await
        .unwrap();
    assert!(r503.ok);
    assert_eq!(r503.attempts, 2);
    assert_eq!(m503.hits.load(Ordering::SeqCst), 1);
    assert_eq!(mok2.hits.load(Ordering::SeqCst), 1);
    h503.abort();
    hok2.abort();

    // Case 3: Connection drop / premature SSE EOF fails over to healthy gateway.
    for mode in [MockMode::DropConnection, MockMode::PrematureSseEof] {
        let (udrop, mdrop, hdrop) = spawn_mock_gateway(mode).await;
        let (uok3, mok3, hok3) = spawn_mock_gateway(MockMode::Ok {
            delay_ms: 0,
            note: "ok-after-drop".to_string(),
        })
        .await;
        let pool_drop = build_pool(
            &dir,
            vec![
                gw_cfg("gw_drop", udrop, "sk-drop", 4, 10.0),
                gw_cfg("gw_ok3", uok3, "sk-ok3", 4, 1.0),
            ],
            2,
        );
        let rdrop = pool_drop
            .execute_structured(sample_request(minimal_schema()))
            .await
            .unwrap();
        assert!(rdrop.ok);
        assert_eq!(rdrop.attempts, 2);
        assert_eq!(mdrop.hits.load(Ordering::SeqCst), 1);
        assert_eq!(mok3.hits.load(Ordering::SeqCst), 1);
        hdrop.abort();
        hok3.abort();
    }

    // Case 4: HTTP 400 schema_rejected NEVER retries on second gateway and never leaks raw message/secrets.
    let (u400, m400, h400) = spawn_mock_gateway(MockMode::Status {
        status: 400,
        body: secret_err_400,
    })
    .await;
    let (uok4, mok4, hok4) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 0,
        note: "never-called".to_string(),
    })
    .await;
    let pool400 = build_pool(
        &dir,
        vec![
            gw_cfg("gw_400", u400, "sk-400", 4, 10.0),
            gw_cfg("gw_unused", uok4, "sk-unused", 4, 1.0),
        ],
        2,
    );
    let r400 = pool400
        .execute_structured(sample_request(minimal_schema()))
        .await
        .unwrap();
    assert!(!r400.ok);
    assert_eq!(r400.attempts, 1);
    assert_eq!(m400.hits.load(Ordering::SeqCst), 1);
    assert_eq!(mok4.hits.load(Ordering::SeqCst), 0);
    assert_eq!(r400.diagnostic.category, "schema_rejected");
    assert_eq!(r400.diagnostic.http_statuses, vec![400]);
    assert!(r400
        .diagnostic
        .error_codes
        .contains(&"invalid_json_schema".to_string()));
    assert!(r400
        .diagnostic
        .error_params
        .contains(&"text.format.schema".to_string()));
    assert_eq!(
        r400.diagnostic.schema_paths,
        vec!["schema.properties.ok.uniqueItems".to_string()]
    );
    assert_eq!(
        r400.diagnostic.schema_keywords,
        vec!["uniqueItems".to_string()]
    );
    let blob400 = serde_json::to_string(&r400).unwrap();
    for s in ["sk-SECRET-400", "Invalid schema:", "Bearer"] {
        assert!(!blob400.contains(s), "secret/raw body leaked in 400 diag: {s}");
    }

    h400.abort();
    hok4.abort();
    let _ = fs::remove_dir_all(&dir);
}

async fn unix_http_request(sock: &Path, method: &str, path: &str, body: Option<&str>) -> (u16, String) {
    let mut stream = UnixStream::connect(sock).await.unwrap();
    let payload = body.unwrap_or("");
    let req = format!(
        "{method} {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{payload}",
        payload.len()
    );
    stream.write_all(req.as_bytes()).await.unwrap();
    let mut resp = Vec::new();
    stream.read_to_end(&mut resp).await.unwrap();
    let text = String::from_utf8(resp).unwrap();
    let (head, body_part) = text.split_once("\r\n\r\n").unwrap();
    let status: u16 = head
        .lines()
        .next()
        .unwrap()
        .split_whitespace()
        .nth(1)
        .unwrap()
        .parse()
        .unwrap();
    (status, body_part.to_string())
}

#[tokio::test]
async fn daemon_unix_socket_permissions_metrics_and_graceful_shutdown() {
    let dir = temp_test_dir("daemon-e2e");
    let key_file = dir.join("gw.key");
    fs::write(&key_file, "sk-DAEMON-E2E-SECRET\n").unwrap();
    fs::set_permissions(&key_file, fs::Permissions::from_mode(0o600)).unwrap();

    let (mock_url, _mock, mock_handle) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 350,
        note: "drained-cleanly".to_string(),
    })
    .await;

    let sock_path = dir.join("luna.sock");
    let cfg_path = dir.join("config.json");
    fs::write(
        &cfg_path,
        serde_json::to_string_pretty(&json!({
            "socket_path": sock_path,
            "allowed_image_roots": [dir],
            "gateways": [{
                "id": "gw_e2e",
                "base_url": mock_url,
                "key_file": key_file,
                "max_concurrency": 4,
                "weight": 1.0,
                "timeout_seconds": 10.0,
                "no_proxy": true
            }]
        }))
        .unwrap(),
    )
    .unwrap();

    let bin = env!("CARGO_BIN_EXE_luna-transportd");
    let mut child = tokio::process::Command::new(bin)
        .arg("--config")
        .arg(&cfg_path)
        .arg("--stop-grace")
        .arg("5")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn luna-transportd");

    // Wait for socket to appear.
    for _ in 0..100 {
        if sock_path.exists() {
            break;
        }
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(sock_path.exists(), "Unix socket did not appear");
    let mode = fs::metadata(&sock_path).unwrap().permissions().mode() & 0o777;
    assert_eq!(mode, 0o600, "Unix socket MUST be chmod 0600");

    // Check /health and /metrics contain zero secrets/URLs.
    let (h_st, h_body) = unix_http_request(&sock_path, "GET", "/health", None).await;
    assert_eq!(h_st, 200);
    assert!(h_body.contains("\"status\":\"ok\""));
    assert!(h_body.contains("\"structured_output_contract\":\"unique-json-keys-raw-opt-in-v1\""));

    let (m_st, m_body) = unix_http_request(&sock_path, "GET", "/metrics", None).await;
    assert_eq!(m_st, 200);
    assert!(m_body.contains("gw_e2e"));
    assert!(!m_body.contains("sk-DAEMON-E2E-SECRET"));
    assert!(!m_body.contains("127.0.0.1"));

    // Start an in-flight slow request, then send SIGTERM while it is running.
    let req_body = serde_json::to_string(&json!({
        "model": "gpt-6-luna",
        "prompt": "graceful drain test",
        "schema": minimal_schema(),
        "reasoning_effort": "low",
        "timeout_seconds": 10.0
    }))
    .unwrap();

    let sock_clone = sock_path.clone();
    let inflight_task = tokio::spawn(async move {
        unix_http_request(&sock_clone, "POST", "/v1/structured", Some(&req_body)).await
    });

    tokio::time::sleep(Duration::from_millis(100)).await;
    let pid = child.id().unwrap() as i32;
    let _ = tokio::process::Command::new("kill")
        .arg("-TERM")
        .arg(pid.to_string())
        .status()
        .await;

    let (r_st, r_body) = inflight_task.await.unwrap();
    assert_eq!(r_st, 200, "in-flight request must drain cleanly on SIGTERM");
    assert!(r_body.contains("drained-cleanly"));

    let exit_status = tokio::time::timeout(Duration::from_secs(5), child.wait())
        .await
        .expect("daemon did not exit within grace")
        .unwrap();
    assert!(exit_status.success(), "daemon should exit 0 after clean drain");
    assert!(!sock_path.exists(), "socket file should be cleaned up on exit");

    mock_handle.abort();
    let _ = fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn timeout_respects_caller_deadline_and_fails_over_on_gateway_timeout() {
    let dir = temp_test_dir("timeout");
    let (slow_url, slow_mock, h_slow) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 800,
        note: "too-slow".to_string(),
    })
    .await;
    let (fast_url, fast_mock, h_fast) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 10,
        note: "fast-backup".to_string(),
    })
    .await;

    // Case 1: gw_slow has per-gateway timeout 0.15s < caller timeout 2.0s -> fails over to gw_fast!
    let mut g1 = gw_cfg("gw_slow", slow_url.clone(), "sk-slow", 4, 10.0);
    g1.timeout_seconds = 0.15;
    let g2 = gw_cfg("gw_fast", fast_url, "sk-fast", 4, 1.0);
    let pool = build_pool(&dir, vec![g1, g2], 2);
    let mut req = sample_request(minimal_schema());
    req.timeout_seconds = Some(2.0);
    let r = pool.execute_structured(req).await.unwrap();
    assert!(r.ok);
    assert_eq!(r.attempts, 2);
    assert_eq!(r.gateway_id.as_deref(), Some("gw_fast"));
    assert_eq!(slow_mock.hits.load(Ordering::SeqCst), 1);
    assert_eq!(fast_mock.hits.load(Ordering::SeqCst), 1);

    // Case 2: single slow gateway exceeding caller deadline returns timeout promptly.
    let pool_single = build_pool(&dir, vec![gw_cfg("gw_only_slow", slow_url, "sk-slow", 4, 1.0)], 2);
    let mut req2 = sample_request(minimal_schema());
    req2.timeout_seconds = Some(0.15);
    let r2 = pool_single.execute_structured(req2).await.unwrap();
    assert!(!r2.ok);
    assert_eq!(r2.diagnostic.category, "timeout");
    assert_eq!(r2.diagnostic.exit_code, None);

    h_slow.abort();
    h_fast.abort();
    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn valid_pem_ca_cert_bundle_loads_cleanly() {
    let dir = temp_test_dir("valid-ca");
    let cert_path = dir.join("test-ca.pem");
    let key_path = dir.join("test-ca.key");
    // Generate an ephemeral self-signed test CA via openssl (zero secrets).
    let status = std::process::Command::new("openssl")
        .args([
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            key_path.to_str().unwrap(),
            "-out",
            cert_path.to_str().unwrap(),
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=luna-unit-test-ca",
        ])
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .expect("openssl available");
    assert!(status.success());

    let cfg = DaemonConfig {
        socket_path: dir.join("s.sock"),
        allowed_image_roots: vec![dir.clone()],
        default_timeout_seconds: 15.0,
        max_attempts: 1,
        cooldown_429_seconds: 5.0,
        cooldown_5xx_seconds: 5.0,
        cooldown_transport_seconds: 5.0,
        ewma_alpha: 0.2,
        ewma_initial_ms: 100.0,
        gateways: vec![GatewayConfig {
            id: "gw_valid_ca".to_string(),
            base_url: "https://example.invalid/v1/responses".to_string(),
            key_file: None,
            api_key: Some("sk-test".to_string()),
            ca_cert_file: Some(cert_path),
            max_concurrency: 2,
            weight: 1.0,
            timeout_seconds: 10.0,
            no_proxy: true,
            allowed_models: Vec::new(),
        }],
    };
    let resolved = cfg.resolve(&dir).unwrap();
    let pool = TransportPool::new(resolved);
    assert!(pool.is_ok(), "valid PEM CA bundle should load cleanly");
    let _ = fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn saturation_wakeup_promptly_notifies_waiter_without_200ms_stall() {
    let dir = temp_test_dir("sat-wakeup");
    let (url, mock, handle) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 40,
        note: "slot-ok".to_string(),
    })
    .await;
    // Single gateway with max_concurrency=1; fire 4 concurrent requests.
    // With race-free capacity_notify.notified().enable(), 4 * 40ms ~= 160ms total
    // (well below 4 * 200ms = 800ms if waiters missed notifications).
    let pool = Arc::new(build_pool(
        &dir,
        vec![gw_cfg("gw_single", url, "sk-1", 1, 1.0)],
        1,
    ));

    let started = std::time::Instant::now();
    let mut joins = Vec::new();
    for _ in 0..4 {
        let p = Arc::clone(&pool);
        joins.push(tokio::spawn(async move {
            p.execute_structured(sample_request(minimal_schema()))
                .await
                .unwrap()
        }));
    }
    for j in joins {
        let resp = j.await.unwrap();
        assert!(resp.ok);
    }
    let elapsed = started.elapsed();
    assert_eq!(mock.hits.load(Ordering::SeqCst), 4);
    assert!(
        elapsed < Duration::from_millis(450),
        "waiters stalled on 200ms poll instead of prompt capacity_notify wakeup: {elapsed:?}"
    );
    handle.abort();
    let _ = fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn sse_response_failed_gateway_concurrency_limit_triggers_cooldown_and_failover() {
    let dir = temp_test_dir("sse-concurrency-limit");
    let (limit_url, limit_mock, h_limit) = spawn_mock_gateway(MockMode::SseResponseFailed {
        code: "gateway_concurrency_limit".to_string(),
        message: "Concurrency limit exceeded for account, please retry later".to_string(),
    })
    .await;
    let (ok_url, ok_mock, h_ok) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 5,
        note: "failover-ok".to_string(),
    })
    .await;

    // Case 1: Single gateway reports SSE response.failed gateway_concurrency_limit -> classified as rate_or_quota_rejected with error code preserved.
    let pool_single = build_pool(
        &dir,
        vec![gw_cfg("gw_limit", limit_url.clone(), "sk-limit", 4, 1.0)],
        1,
    );
    let r_single = pool_single
        .execute_structured(sample_request(minimal_schema()))
        .await
        .unwrap();
    assert!(!r_single.ok);
    assert_eq!(r_single.diagnostic.category, "rate_or_quota_rejected");
    assert!(
        r_single
            .diagnostic
            .error_codes
            .contains(&"gateway_concurrency_limit".to_string()),
        "expected gateway_concurrency_limit in {:?}",
        r_single.diagnostic.error_codes
    );
    let m_single = pool_single.metrics();
    assert_eq!(m_single.gateways[0].rate_limited, 1);
    assert_eq!(m_single.gateways[0].http_4xx, 0);
    assert!(m_single.gateways[0].in_cooldown);

    // Case 2: Dual gateway pool fails over cleanly from gw_limit (higher weight) to gw_ok on attempt 2.
    let pool_dual = build_pool(
        &dir,
        vec![
            gw_cfg("gw_limit", limit_url, "sk-limit", 4, 10.0),
            gw_cfg("gw_ok", ok_url, "sk-ok", 4, 1.0),
        ],
        2,
    );
    let r_dual = pool_dual
        .execute_structured(sample_request(minimal_schema()))
        .await
        .unwrap();
    assert!(r_dual.ok);
    assert_eq!(r_dual.attempts, 2);
    assert_eq!(r_dual.gateway_id.as_deref(), Some("gw_ok"));
    assert_eq!(limit_mock.hits.load(Ordering::SeqCst), 2);
    assert_eq!(ok_mock.hits.load(Ordering::SeqCst), 1);

    h_limit.abort();
    h_ok.abort();
    let _ = fs::remove_dir_all(&dir);
}

#[tokio::test]
async fn allowed_models_routing_and_403_insufficient_balance_classification() {
    let dir = temp_test_dir("model-routing-quota");
    let (luna_url, luna_mock, h_luna) = spawn_mock_gateway(MockMode::Ok {
        delay_ms: 5,
        note: "luna-only".to_string(),
    })
    .await;
    let (sol_url, sol_mock, h_sol) = spawn_mock_gateway(MockMode::Status {
        status: 403,
        body: r#"{"error":{"message":"insufficient balance","type":"billing_error"}}"#.to_string(),
    })
    .await;

    let mut g_luna = gw_cfg("gw_luna", luna_url, "sk-luna", 4, 1.0);
    g_luna.allowed_models = vec!["gpt-6-luna".to_string()];
    let mut g_sol = gw_cfg("gw_znb", sol_url, "sk-znb", 4, 1.0);
    g_sol.allowed_models = vec!["gpt-6.2-sol".to_string()];

    let pool = build_pool(&dir, vec![g_luna, g_sol], 2);

    // 1. gpt-6-luna routes strictly to gw_luna.
    let mut r_luna = sample_request(minimal_schema());
    r_luna.model = "gpt-6-luna".to_string();
    let res_luna = pool.execute_structured(r_luna).await.unwrap();
    assert!(res_luna.ok);
    assert_eq!(res_luna.gateway_id.as_deref(), Some("gw_luna"));
    assert_eq!(luna_mock.hits.load(Ordering::SeqCst), 1);
    assert_eq!(sol_mock.hits.load(Ordering::SeqCst), 0);

    // 2. gpt-6.2-sol routes strictly to gw_znb and classifies 403 insufficient balance as rate_or_quota_rejected + insufficient_quota.
    let mut r_sol = sample_request(minimal_schema());
    r_sol.model = "gpt-6.2-sol".to_string();
    let res_sol = pool.execute_structured(r_sol).await.unwrap();
    assert!(!res_sol.ok);
    assert_eq!(res_sol.gateway_id.as_deref(), Some("gw_znb"));
    assert_eq!(res_sol.diagnostic.category, "rate_or_quota_rejected");
    assert!(
        res_sol.diagnostic.error_codes.contains(&"insufficient_quota".to_string()),
        "expected insufficient_quota in {:?}",
        res_sol.diagnostic.error_codes
    );
    assert_eq!(luna_mock.hits.load(Ordering::SeqCst), 1);
    assert_eq!(sol_mock.hits.load(Ordering::SeqCst), 1);

    // 3. Unknown model fails fast without hitting any gateway.
    let mut r_other = sample_request(minimal_schema());
    r_other.model = "gpt-unknown".to_string();
    let res_other = pool.execute_structured(r_other).await.unwrap();
    assert!(!res_other.ok);
    assert_eq!(res_other.attempts, 0);
    assert_eq!(res_other.diagnostic.category, "model_rejected");

    h_luna.abort();
    h_sol.abort();
    let _ = fs::remove_dir_all(&dir);
}



