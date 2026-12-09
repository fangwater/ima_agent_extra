use std::collections::BTreeMap;

use serde::Serialize;
use serde_json::Value;

use crate::diagnostic::{
    classify_provider_error, is_safe_model_slug, ToolAuditSummary, TransportDiagnostic,
    ALLOWED_SSE_EVENTS,
};
use crate::strict_json::{self, JsonError};

#[derive(Debug, Clone, Default, Serialize)]
pub struct TokenUsage {
    pub input_tokens: u64,
    pub cached_input_tokens: u64,
    pub output_tokens: u64,
    pub reasoning_output_tokens: u64,
}

#[derive(Debug, Clone)]
pub struct SseCompleted {
    pub output_text: String,
    pub returned_model: Option<String>,
    pub usage: TokenUsage,
    pub event_types: Vec<String>,
    pub tool_audit: ToolAuditSummary,
}

#[derive(Debug, Clone)]
pub enum SseOutcome {
    Completed(SseCompleted),
    Incomplete {
        event_types: Vec<String>,
        reason: Option<String>,
        retryable: bool,
    },
    Error {
        diagnostic: TransportDiagnostic,
        retryable: bool,
    },
}

const TOOL_ITEM_TYPES: &[&str] = &[
    "function_call",
    "custom_tool_call",
    "local_shell_call",
    "shell_call",
    "computer_call",
    "web_search_call",
    "file_search_call",
    "code_interpreter_call",
    "image_generation_call",
    "mcp_call",
    "mcp_tool_call",
    "tool_call",
];

const BENIGN_ITEM_TYPES: &[&str] = &["message", "reasoning", "output_text", "refusal"];

/// Incremental SSE parser for OpenAI `/v1/responses` streams.
pub struct SseStreamParser {
    buf: Vec<u8>,
    current_event: Option<String>,
    current_data: Vec<String>,
    event_types: Vec<String>,
    delta_text: String,
    completed_response: Option<Value>,
    incomplete_response: Option<Value>,
    error_payload: Option<Value>,
    duplicate_envelope_key: bool,
    invalid_utf8: bool,
}

impl Default for SseStreamParser {
    fn default() -> Self {
        Self::new()
    }
}

impl SseStreamParser {
    pub fn new() -> Self {
        Self {
            buf: Vec::new(),
            current_event: None,
            current_data: Vec::new(),
            event_types: Vec::new(),
            delta_text: String::new(),
            completed_response: None,
            incomplete_response: None,
            error_payload: None,
            duplicate_envelope_key: false,
            invalid_utf8: false,
        }
    }

    pub fn push_bytes(&mut self, chunk: &[u8]) {
        self.buf.extend_from_slice(chunk);
        let mut consumed = 0;
        while let Some(rel_nl) = self.buf[consumed..].iter().position(|&b| b == b'\n') {
            let line_end = consumed + rel_nl;
            let mut line_bytes = &self.buf[consumed..line_end];
            if line_bytes.ends_with(b"\r") {
                line_bytes = &line_bytes[..line_bytes.len() - 1];
            }
            match std::str::from_utf8(line_bytes).map(str::to_owned) {
                Ok(line) => self.process_line(&line),
                Err(_) => self.invalid_utf8 = true,
            }
            consumed = line_end + 1;
        }
        if consumed > 0 {
            self.buf.drain(..consumed);
        }
    }

    pub fn finish(
        mut self,
        http_status: u16,
        schema: Option<&Value>,
        forbid_tools: bool,
    ) -> SseOutcome {
        if !self.buf.is_empty() {
            let mut rest = std::mem::take(&mut self.buf);
            if rest.ends_with(b"\r") {
                rest.pop();
            }
            match std::str::from_utf8(&rest) {
                Ok(line) => self.process_line(line),
                Err(_) => self.invalid_utf8 = true,
            }
        }
        self.flush_event();

        if self.duplicate_envelope_key || self.invalid_utf8 {
            let mut diagnostic =
                TransportDiagnostic::invalid_json_output(http_status, self.event_types, forbid_tools);
            diagnostic.turn_completed = self.completed_response.is_some();
            if self.duplicate_envelope_key {
                diagnostic.error_codes.push("duplicate_json_key".to_string());
            }
            return SseOutcome::Error {
                diagnostic,
                retryable: false,
            };
        }

        if let Some(err_val) = self.error_payload {
            let raw = err_val.to_string();
            let diag = classify_provider_error(
                Some(http_status),
                &raw,
                schema,
                self.event_types,
                forbid_tools,
            );
            let retryable = is_retryable_sse_error(&diag);
            return SseOutcome::Error {
                diagnostic: diag,
                retryable,
            };
        }

        if let Some(resp) = self.completed_response {
            let status = resp
                .get("status")
                .and_then(|v| v.as_str())
                .unwrap_or("completed");
            if status == "failed" {
                let raw = resp.get("error").unwrap_or(&resp).to_string();
                let diag = classify_provider_error(
                    Some(http_status),
                    &raw,
                    schema,
                    self.event_types,
                    forbid_tools,
                );
                let retryable = is_retryable_sse_error(&diag);
                return SseOutcome::Error {
                    diagnostic: diag,
                    retryable,
                };
            }
            if status == "incomplete" {
                let reason = resp
                    .get("incomplete_details")
                    .and_then(|d| d.get("reason"))
                    .and_then(|r| r.as_str())
                    .map(|s| s.to_string());
                return SseOutcome::Incomplete {
                    event_types: self.event_types,
                    reason,
                    retryable: false,
                };
            }
            let (output_text, tool_audit, refused) = extract_output_and_audit(&resp, &self.delta_text);
            if refused {
                let mut diag = TransportDiagnostic::invalid_json_output(
                    http_status,
                    self.event_types,
                    forbid_tools,
                );
                diag.incomplete_reason = Some("content_filter".to_string());
                return SseOutcome::Error {
                    diagnostic: diag,
                    retryable: false,
                };
            }
            let returned_model = resp
                .get("model")
                .and_then(|v| v.as_str())
                .filter(|s| is_safe_model_slug(s))
                .map(|s| s.to_string());
            let usage = extract_usage(&resp);
            return SseOutcome::Completed(SseCompleted {
                output_text,
                returned_model,
                usage,
                event_types: self.event_types,
                tool_audit,
            });
        }

        if let Some(resp) = self.incomplete_response {
            let reason = resp
                .get("incomplete_details")
                .and_then(|d| d.get("reason"))
                .and_then(|r| r.as_str())
                .map(|s| s.to_string());
            return SseOutcome::Incomplete {
                event_types: self.event_types,
                reason,
                retryable: false,
            };
        }

        // Stream ended before response.completed -> premature EOF / dropped connection (retryable).
        SseOutcome::Incomplete {
            event_types: self.event_types,
            reason: None,
            retryable: true,
        }
    }

    fn process_line(&mut self, line: &str) {
        if line.is_empty() {
            self.flush_event();
            return;
        }
        if line.starts_with(':') {
            return;
        }
        if let Some(rest) = line.strip_prefix("event:") {
            self.current_event = Some(rest.trim().to_string());
        } else if let Some(rest) = line.strip_prefix("data:") {
            let data_part = rest.strip_prefix(' ').unwrap_or(rest);
            self.current_data.push(data_part.to_string());
        }
    }

    fn flush_event(&mut self) {
        if self.current_data.is_empty() {
            self.current_event = None;
            return;
        }
        let data_str = self.current_data.join("\n");
        self.current_data.clear();
        let sse_event_name = self.current_event.take();

        if data_str.trim() == "[DONE]" {
            return;
        }

        let val = match strict_json::parse(&data_str) {
            Ok(value) => value,
            Err(JsonError::DuplicateKey) => {
                self.duplicate_envelope_key = true;
                return;
            }
            Err(JsonError::Invalid) => return,
        };

        let event_type = val
            .get("type")
            .and_then(|v| v.as_str())
            .or(sse_event_name.as_deref())
            .unwrap_or("");

        if ALLOWED_SSE_EVENTS.contains(&event_type)
            && !self.event_types.iter().any(|e| e == event_type)
        {
            self.event_types.push(event_type.to_string());
        }

        match event_type {
            "response.output_text.delta" => {
                if let Some(delta) = val.get("delta").and_then(|v| v.as_str()) {
                    self.delta_text.push_str(delta);
                }
            }
            "response.completed" => {
                let resp = val.get("response").cloned().unwrap_or(val);
                self.completed_response = Some(resp);
            }
            "response.incomplete" => {
                let resp = val.get("response").cloned().unwrap_or(val);
                self.incomplete_response = Some(resp);
            }
            "response.failed" | "error" => {
                self.error_payload = Some(val);
            }
            _ => {}
        }
    }
}

fn is_retryable_sse_error(diag: &TransportDiagnostic) -> bool {
    if matches!(
        diag.category.as_str(),
        "schema_rejected"
            | "authentication_rejected"
            | "model_rejected"
            | "context_limit_rejected"
    ) {
        return false;
    }
    if diag.category == "rate_or_quota_rejected" || diag.category == "timeout" {
        return true;
    }
    if diag
        .error_codes
        .iter()
        .any(|c| matches!(c.as_str(), "server_error" | "overloaded_error" | "internal_server_error" | "connection_error"))
    {
        return true;
    }
    diag.http_statuses.iter().any(|&s| s >= 500 || s == 429)
}

fn extract_usage(resp: &Value) -> TokenUsage {
    let Some(usage) = resp.get("usage") else {
        return TokenUsage::default();
    };
    let input_tokens = usage
        .get("input_tokens")
        .and_then(|v| v.as_u64())
        .unwrap_or(0);
    let cached_input_tokens = usage
        .get("input_tokens_details")
        .and_then(|d| d.get("cached_tokens"))
        .and_then(|v| v.as_u64())
        .or_else(|| usage.get("cached_input_tokens").and_then(|v| v.as_u64()))
        .unwrap_or(0);
    let output_tokens = usage
        .get("output_tokens")
        .and_then(|v| v.as_u64())
        .unwrap_or(0);
    let reasoning_output_tokens = usage
        .get("output_tokens_details")
        .and_then(|d| d.get("reasoning_tokens"))
        .and_then(|v| v.as_u64())
        .or_else(|| usage.get("reasoning_output_tokens").and_then(|v| v.as_u64()))
        .unwrap_or(0);

    TokenUsage {
        input_tokens,
        cached_input_tokens,
        output_tokens,
        reasoning_output_tokens,
    }
}

fn extract_output_and_audit(resp: &Value, delta_fallback: &str) -> (String, ToolAuditSummary, bool) {
    let mut tool_type_counts: BTreeMap<String, usize> = BTreeMap::new();
    let mut tool_call_count = 0usize;
    let mut tool_event_count = 0usize;
    let mut unrecognized_item_count = 0usize;
    let mut refused = false;
    let mut collected_text = String::new();

    if let Some(items) = resp.get("output").and_then(|v| v.as_array()) {
        for item in items {
            let item_type = item.get("type").and_then(|v| v.as_str()).unwrap_or("");
            if TOOL_ITEM_TYPES.contains(&item_type) {
                tool_call_count += 1;
                tool_event_count += 1;
                *tool_type_counts.entry(item_type.to_string()).or_insert(0) += 1;
            } else if BENIGN_ITEM_TYPES.contains(&item_type) {
                if item_type == "refusal" {
                    refused = true;
                }
                if let Some(content) = item.get("content").and_then(|v| v.as_array()) {
                    for part in content {
                        let ptype = part.get("type").and_then(|v| v.as_str()).unwrap_or("");
                        if ptype == "refusal" {
                            refused = true;
                        } else if ptype == "output_text" {
                            if let Some(t) = part.get("text").and_then(|v| v.as_str()) {
                                collected_text.push_str(t);
                            }
                        }
                    }
                }
            } else {
                unrecognized_item_count += 1;
            }
        }
    }

    let output_text = if let Some(top_text) = resp.get("output_text").and_then(|v| v.as_str()) {
        if !top_text.is_empty() {
            top_text.to_string()
        } else if !collected_text.is_empty() {
            collected_text
        } else {
            delta_fallback.to_string()
        }
    } else if !collected_text.is_empty() {
        collected_text
    } else {
        delta_fallback.to_string()
    };

    let audit = ToolAuditSummary {
        tool_call_count,
        tool_type_counts,
        tool_event_count,
        unrecognized_item_count,
        tool_audit_complete: unrecognized_item_count == 0,
    };

    (output_text, audit, refused)
}
