use std::collections::{BTreeMap, BTreeSet, HashSet};

use serde::Serialize;
use serde_json::Value;

/// Allowlisted provider error codes matching `agent/models.py:_CLI_ERROR_CODES`.
pub const ALLOWED_ERROR_CODES: &[&str] = &[
    "invalid_json_schema",
    "invalid_schema",
    "invalid_request_error",
    "bad_request",
    "model_not_found",
    "unsupported_model",
    "unsupported_parameter",
    "invalid_api_key",
    "authentication_error",
    "insufficient_quota",
    "rate_limit_exceeded",
    "gateway_concurrency_limit",
    "concurrent_request_limit",
    "concurrency_limit_exceeded",
    "too_many_requests",
    "context_length_exceeded",
    "timeout",
    "connection_error",
    "server_error",
    "overloaded_error",
    "permission_denied",
    "forbidden",
    "not_found",
    "unauthorized",
    "internal_server_error",
    "invalid_argument",
    "schema_validation_error",
    "token_limit_exceeded",
    "quota_exceeded",
    "request_timeout",
];

/// Allowlisted JSON Schema keywords matching `agent/models.py:_CLI_SCHEMA_WORDS`.
pub const ALLOWED_SCHEMA_WORDS: &[&str] = &[
    "schema",
    "properties",
    "items",
    "additionalProperties",
    "required",
    "type",
    "enum",
    "const",
    "anyOf",
    "oneOf",
    "allOf",
    "format",
    "pattern",
    "minimum",
    "maximum",
    "minItems",
    "maxItems",
    "uniqueItems",
    "minLength",
    "maxLength",
    "default",
    "$ref",
    "$defs",
];

/// Allowlisted provider parameter names matching `agent/models.py:_CLI_PARAMS`.
pub const ALLOWED_PARAMS: &[&str] = &[
    "text.format.schema",
    "response_format",
    "model",
    "max_output_tokens",
    "temperature",
    "tools",
    "input",
    "messages",
];

/// Allowlisted Responses SSE event types (never persist arbitrary strings).
pub const ALLOWED_SSE_EVENTS: &[&str] = &[
    "response.created",
    "response.in_progress",
    "response.completed",
    "response.incomplete",
    "response.failed",
    "response.output_item.added",
    "response.output_item.done",
    "response.content_part.added",
    "response.content_part.done",
    "response.output_text.delta",
    "response.output_text.done",
    "response.refusal.delta",
    "response.refusal.done",
    "response.reasoning_summary_part.added",
    "response.reasoning_summary_part.done",
    "response.reasoning_summary_text.delta",
    "response.reasoning_summary_text.done",
    "error",
];

pub const ALLOWED_INCOMPLETE_REASONS: &[&str] = &[
    "max_output_tokens",
    "content_filter",
    "pause_turn",
    "unknown",
];

#[derive(Debug, Clone, Serialize)]
pub struct TransportDiagnostic {
    pub category: String,
    pub exit_code: Option<i32>,
    pub http_statuses: Vec<u16>,
    pub error_codes: Vec<String>,
    pub error_params: Vec<String>,
    pub schema_paths: Vec<String>,
    pub schema_keywords: Vec<String>,
    pub event_types: Vec<String>,
    pub turn_completed: bool,
    pub stderr_present: bool,
    pub raw_provider_output_persisted: bool,
    pub tool_policy: String,
    pub tool_policy_violation: bool,
    pub tool_call_count: usize,
    pub tool_type_counts: BTreeMap<String, usize>,
    pub tool_event_count: usize,
    pub tool_call_count_exact: bool,
    pub unrecognized_item_event_count: usize,
    pub unrecognized_envelope_count: usize,
    pub unparsed_stdout_line_count: usize,
    pub tool_audit_complete: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub incomplete_reason: Option<String>,
}

impl TransportDiagnostic {
    pub fn success(
        http_status: u16,
        event_types: Vec<String>,
        forbid_tools: bool,
        tool_audit: ToolAuditSummary,
    ) -> Self {
        let violation =
            forbid_tools && (tool_audit.tool_call_count > 0 || !tool_audit.tool_audit_complete);
        let category = if violation {
            "tool_protocol_violation"
        } else {
            "success"
        };
        Self {
            category: category.to_string(),
            exit_code: Some(if violation { 1 } else { 0 }),
            http_statuses: vec![http_status],
            error_codes: Vec::new(),
            error_params: Vec::new(),
            schema_paths: Vec::new(),
            schema_keywords: Vec::new(),
            event_types,
            turn_completed: true,
            stderr_present: false,
            raw_provider_output_persisted: false,
            tool_policy: if forbid_tools { "forbid" } else { "allow" }.to_string(),
            tool_policy_violation: violation,
            tool_call_count: tool_audit.tool_call_count,
            tool_type_counts: tool_audit.tool_type_counts,
            tool_event_count: tool_audit.tool_event_count,
            tool_call_count_exact: true,
            unrecognized_item_event_count: tool_audit.unrecognized_item_count,
            unrecognized_envelope_count: 0,
            unparsed_stdout_line_count: 0,
            tool_audit_complete: tool_audit.tool_audit_complete,
            incomplete_reason: None,
        }
    }

    pub fn timeout(forbid_tools: bool) -> Self {
        Self {
            category: "timeout".to_string(),
            exit_code: None,
            http_statuses: Vec::new(),
            error_codes: vec!["timeout".to_string()],
            error_params: Vec::new(),
            schema_paths: Vec::new(),
            schema_keywords: Vec::new(),
            event_types: Vec::new(),
            turn_completed: false,
            stderr_present: false,
            raw_provider_output_persisted: false,
            tool_policy: if forbid_tools { "forbid" } else { "allow" }.to_string(),
            tool_policy_violation: false,
            tool_call_count: 0,
            tool_type_counts: BTreeMap::new(),
            tool_event_count: 0,
            tool_call_count_exact: true,
            unrecognized_item_event_count: 0,
            unrecognized_envelope_count: 0,
            unparsed_stdout_line_count: 0,
            tool_audit_complete: true,
            incomplete_reason: None,
        }
    }

    pub fn invalid_json_output(
        http_status: u16,
        event_types: Vec<String>,
        forbid_tools: bool,
    ) -> Self {
        Self {
            category: "invalid_json_output".to_string(),
            exit_code: Some(1),
            http_statuses: vec![http_status],
            error_codes: Vec::new(),
            error_params: Vec::new(),
            schema_paths: Vec::new(),
            schema_keywords: Vec::new(),
            event_types,
            turn_completed: true,
            stderr_present: false,
            raw_provider_output_persisted: false,
            tool_policy: if forbid_tools { "forbid" } else { "allow" }.to_string(),
            tool_policy_violation: false,
            tool_call_count: 0,
            tool_type_counts: BTreeMap::new(),
            tool_event_count: 0,
            tool_call_count_exact: true,
            unrecognized_item_event_count: 0,
            unrecognized_envelope_count: 0,
            unparsed_stdout_line_count: 0,
            tool_audit_complete: true,
            incomplete_reason: None,
        }
    }

    pub fn incomplete_turn(
        http_status: Option<u16>,
        event_types: Vec<String>,
        forbid_tools: bool,
        incomplete_reason: Option<&str>,
    ) -> Self {
        let safe_reason = incomplete_reason.map(|r| {
            if ALLOWED_INCOMPLETE_REASONS.contains(&r) {
                r.to_string()
            } else {
                "unknown".to_string()
            }
        });
        Self {
            category: "incomplete_turn".to_string(),
            exit_code: Some(1),
            http_statuses: http_status.into_iter().collect(),
            error_codes: Vec::new(),
            error_params: Vec::new(),
            schema_paths: Vec::new(),
            schema_keywords: Vec::new(),
            event_types,
            turn_completed: false,
            stderr_present: false,
            raw_provider_output_persisted: false,
            tool_policy: if forbid_tools { "forbid" } else { "allow" }.to_string(),
            tool_policy_violation: false,
            tool_call_count: 0,
            tool_type_counts: BTreeMap::new(),
            tool_event_count: 0,
            tool_call_count_exact: true,
            unrecognized_item_event_count: 0,
            unrecognized_envelope_count: 0,
            unparsed_stdout_line_count: 0,
            tool_audit_complete: true,
            incomplete_reason: safe_reason,
        }
    }

    pub fn transport_error(forbid_tools: bool, code: &str) -> Self {
        let mut codes = Vec::new();
        if ALLOWED_ERROR_CODES.contains(&code) {
            codes.push(code.to_string());
        }
        Self {
            category: "provider_http_error".to_string(),
            exit_code: Some(1),
            http_statuses: Vec::new(),
            error_codes: codes,
            error_params: Vec::new(),
            schema_paths: Vec::new(),
            schema_keywords: Vec::new(),
            event_types: Vec::new(),
            turn_completed: false,
            stderr_present: false,
            raw_provider_output_persisted: false,
            tool_policy: if forbid_tools { "forbid" } else { "allow" }.to_string(),
            tool_policy_violation: false,
            tool_call_count: 0,
            tool_type_counts: BTreeMap::new(),
            tool_event_count: 0,
            tool_call_count_exact: true,
            unrecognized_item_event_count: 0,
            unrecognized_envelope_count: 0,
            unparsed_stdout_line_count: 0,
            tool_audit_complete: true,
            incomplete_reason: None,
        }
    }
}

#[derive(Debug, Clone, Default)]
pub struct ToolAuditSummary {
    pub tool_call_count: usize,
    pub tool_type_counts: BTreeMap<String, usize>,
    pub tool_event_count: usize,
    pub unrecognized_item_count: usize,
    pub tool_audit_complete: bool,
}

fn is_safe_ident(s: &str) -> bool {
    let mut chars = s.chars();
    match chars.next() {
        Some(c) if c.is_ascii_alphabetic() || c == '_' => {}
        _ => return false,
    }
    s.len() <= 64 && chars.all(|c| c.is_ascii_alphanumeric() || c == '_')
}

fn collect_schema_names(node: &Value, out: &mut HashSet<String>) {
    match node {
        Value::Object(map) => {
            if let Some(Value::Object(props)) = map.get("properties") {
                for key in props.keys() {
                    if is_safe_ident(key) {
                        out.insert(key.clone());
                    }
                }
            }
            for value in map.values() {
                collect_schema_names(value, out);
            }
        }
        Value::Array(arr) => {
            for item in arr {
                collect_schema_names(item, out);
            }
        }
        _ => {}
    }
}

fn walk_error_value(
    node: &Value,
    depth: usize,
    codes: &mut BTreeSet<String>,
    statuses: &mut BTreeSet<u16>,
    params: &mut BTreeSet<String>,
    messages: &mut Vec<String>,
) {
    if depth > 6 {
        return;
    }
    match node {
        Value::Object(map) => {
            for (k, v) in map {
                if (k == "code" || k == "type") && v.is_string() {
                    let low = v.as_str().unwrap().to_ascii_lowercase();
                    if ALLOWED_ERROR_CODES.contains(&low.as_str()) {
                        codes.insert(low);
                    }
                } else if k == "status" || k == "status_code" || k == "http_status" {
                    let num = v
                        .as_u64()
                        .or_else(|| v.as_str().and_then(|s| s.parse::<u64>().ok()));
                    if let Some(n) = num {
                        if (400..=599).contains(&n) {
                            statuses.insert(n as u16);
                        }
                    }
                } else if k == "param" {
                    if let Some(s) = v.as_str() {
                        if ALLOWED_PARAMS.contains(&s) {
                            params.insert(s.to_string());
                        }
                    }
                }
                if matches!(
                    k.as_str(),
                    "error" | "message" | "detail" | "details" | "cause" | "response"
                ) {
                    if let Some(s) = v.as_str() {
                        let clipped: String = s.chars().take(16384).collect();
                        if let Ok(nested) = serde_json::from_str::<Value>(&clipped) {
                            if nested.is_object() || nested.is_array() {
                                walk_error_value(
                                    &nested,
                                    depth + 1,
                                    codes,
                                    statuses,
                                    params,
                                    messages,
                                );
                            }
                        }
                        messages.push(clipped);
                    } else {
                        walk_error_value(v, depth + 1, codes, statuses, params, messages);
                    }
                }
            }
        }
        Value::Array(arr) => {
            for item in arr.iter().take(64) {
                walk_error_value(item, depth + 1, codes, statuses, params, messages);
            }
        }
        _ => {}
    }
}

fn extract_allowlisted_schema_paths(text: &str, allowed_names: &HashSet<String>) -> Vec<String> {
    let mut paths = Vec::new();
    let bytes = text.as_bytes();
    let needle = b"schema.";
    let mut idx = 0;
    while idx + needle.len() < bytes.len() {
        if let Some(pos) = text[idx..].find("schema.") {
            let start = idx + pos;
            let mut end = start + needle.len();
            while end < bytes.len() {
                let b = bytes[end];
                if b.is_ascii_alphanumeric() || b == b'_' || b == b'$' || b == b'.' {
                    end += 1;
                } else {
                    break;
                }
            }
            let cand = text[start..end].trim_end_matches('.');
            if cand.len() <= 300 {
                let parts: Vec<&str> = cand.split('.').collect();
                if parts.len() >= 2
                    && parts.len() <= 24
                    && parts.iter().all(|p| allowed_names.contains(*p))
                    && !paths.iter().any(|p| p == cand)
                {
                    paths.push(cand.to_string());
                    if paths.len() >= 12 {
                        break;
                    }
                }
            }
            idx = end;
        } else {
            break;
        }
    }
    paths
}

fn contains_word(haystack: &str, word: &str) -> bool {
    let h = haystack.as_bytes();
    let w = word.as_bytes();
    if w.is_empty() || w.len() > h.len() {
        return false;
    }
    let is_word = |b: u8| b.is_ascii_alphanumeric() || b == b'_';
    let mut start = 0;
    while let Some(pos) = haystack[start..].find(word) {
        let abs = start + pos;
        let left_ok = abs == 0 || !is_word(h[abs - 1]);
        let right_ok = abs + w.len() == h.len() || !is_word(h[abs + w.len()]);
        if left_ok && right_ok {
            return true;
        }
        start = abs + 1;
    }
    false
}

/// Sanitize an upstream HTTP error or SSE error payload into an allowlisted diagnostic.
/// Raw upstream error bodies, URLs, IPs, and auth headers are NEVER retained.
pub fn classify_provider_error(
    http_status: Option<u16>,
    raw_body: &str,
    schema: Option<&Value>,
    event_types: Vec<String>,
    forbid_tools: bool,
) -> TransportDiagnostic {
    let mut codes = BTreeSet::new();
    let mut statuses = BTreeSet::new();
    let mut params = BTreeSet::new();
    let mut messages = Vec::new();

    if let Some(st) = http_status {
        if (400..=599).contains(&st) {
            statuses.insert(st);
        }
    }

    let trimmed = raw_body.trim();
    if !trimmed.is_empty() {
        if let Ok(parsed) = serde_json::from_str::<Value>(trimmed) {
            walk_error_value(&parsed, 0, &mut codes, &mut statuses, &mut params, &mut messages);
        } else {
            messages.push(trimmed.chars().take(16384).collect());
        }
    }

    let diag_text = messages.join("\n");
    let diag_lower = diag_text.to_ascii_lowercase();
    for code in ALLOWED_ERROR_CODES {
        if contains_word(&diag_lower, code) {
            codes.insert((*code).to_string());
        }
    }
    if diag_lower.contains("insufficient balance")
        || diag_lower.contains("insufficient_balance")
        || contains_word(&diag_lower, "billing_error")
    {
        codes.insert("insufficient_quota".to_string());
    }

    let mut allowed_names: HashSet<String> =
        ALLOWED_SCHEMA_WORDS.iter().map(|s| (*s).to_string()).collect();
    if let Some(s) = schema {
        collect_schema_names(s, &mut allowed_names);
    }
    let schema_paths = extract_allowlisted_schema_paths(&diag_text, &allowed_names);
    let mut schema_keywords_set = BTreeSet::new();
    for path in &schema_paths {
        for part in path.split('.') {
            if ALLOWED_SCHEMA_WORDS.contains(&part)
                && !matches!(part, "schema" | "properties" | "items")
            {
                schema_keywords_set.insert(part.to_string());
            }
        }
    }

    let has_code = |list: &[&str]| list.iter().any(|c| codes.contains(*c));
    let category = if has_code(&[
        "invalid_json_schema",
        "invalid_schema",
        "schema_validation_error",
    ]) || (statuses.contains(&400) && params.contains("text.format.schema"))
    {
        "schema_rejected"
    } else if has_code(&[
        "insufficient_quota",
        "quota_exceeded",
    ]) || statuses.contains(&402)
    {
        "rate_or_quota_rejected"
    } else if has_code(&["invalid_api_key", "authentication_error", "unauthorized"])
        || statuses.contains(&401)
        || statuses.contains(&403)
    {
        "authentication_rejected"
    } else if has_code(&[
        "rate_limit_exceeded",
        "gateway_concurrency_limit",
        "concurrent_request_limit",
        "concurrency_limit_exceeded",
        "too_many_requests",
    ]) || statuses.contains(&429)
        || diag_lower.contains("concurrency limit exceeded")
    {
        "rate_or_quota_rejected"
    } else if has_code(&["model_not_found", "unsupported_model"]) {
        "model_rejected"
    } else if has_code(&["context_length_exceeded", "token_limit_exceeded"]) {
        "context_limit_rejected"
    } else if has_code(&["timeout", "request_timeout"]) || statuses.contains(&408) || statuses.contains(&504) {
        if statuses.contains(&504) {
            "provider_http_error"
        } else {
            "timeout"
        }
    } else {
        "provider_http_error"
    };

    TransportDiagnostic {
        category: category.to_string(),
        exit_code: Some(1),
        http_statuses: statuses.into_iter().collect(),
        error_codes: codes.into_iter().collect(),
        error_params: params.into_iter().collect(),
        schema_paths,
        schema_keywords: schema_keywords_set.into_iter().take(20).collect(),
        event_types,
        turn_completed: false,
        stderr_present: false,
        raw_provider_output_persisted: false,
        tool_policy: if forbid_tools { "forbid" } else { "allow" }.to_string(),
        tool_policy_violation: false,
        tool_call_count: 0,
        tool_type_counts: BTreeMap::new(),
        tool_event_count: 0,
        tool_call_count_exact: true,
        unrecognized_item_event_count: 0,
        unrecognized_envelope_count: 0,
        unparsed_stdout_line_count: 0,
        tool_audit_complete: true,
        incomplete_reason: None,
    }
}

pub fn is_safe_model_slug(s: &str) -> bool {
    !s.is_empty()
        && s.len() <= 128
        && s.bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-' | b':' | b'/'))
}
