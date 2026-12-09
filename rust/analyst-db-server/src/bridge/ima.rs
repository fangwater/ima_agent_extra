use crate::pb::v1::{GetImaSessionStatusResponse, ImaSyncJob};
use serde_json::{json, Value};
use std::path::Path;
use std::time::Duration;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::UnixStream;
use tonic::Status;

const FORBIDDEN_SUBSTRINGS: &[&str] = &[
    "http:",
    "https:",
    "cookie",
    "authorization",
    "bearer",
    "signature",
    "secret",
    "api_key",
    "apikey",
    "token",
    "header",
];

fn safe_short(val: Option<&Value>, limit: usize) -> String {
    let Some(s) = val.and_then(|v| v.as_str()) else {
        return String::new();
    };
    let low = s.to_lowercase();
    if FORBIDDEN_SUBSTRINGS.iter().any(|k| low.contains(k)) {
        return String::new();
    }
    s.chars().take(limit).collect()
}

fn safe_qr_data_url(raw: &Value) -> String {
    if let Some(s) = raw
        .get("qr_data_url")
        .or_else(|| raw.get("image_data_url"))
        .and_then(|v| v.as_str())
    {
        if s.starts_with("data:image/png;base64,") || s.starts_with("data:image/jpeg;base64,") {
            return s.to_string();
        }
    }
    if let Some(b64) = raw.get("qr_base64").and_then(|v| v.as_str()) {
        // Official PNG base64 always starts with iVBORw0KGgo (0x89 PNG \r \n 0x1a \n)
        if b64.starts_with("iVBORw0KGgo") && b64.len() <= 1_400_000 {
            return format!("data:image/png;base64,{b64}");
        }
    }
    String::new()
}

pub async fn call_ima_controller(
    socket_path: &Path,
    action: &str,
    refresh: bool,
) -> Result<GetImaSessionStatusResponse, Status> {
    if !matches!(
        action,
        "status" | "check" | "qr" | "sync_start" | "sync_status" | "sync_resume"
    ) {
        return Err(Status::invalid_argument(format!(
            "unsupported IMA action: {action}"
        )));
    }

    let mut payload = json!({ "action": action });
    if action == "qr" {
        payload["refresh"] = json!(refresh);
    }
    let mut line = serde_json::to_string(&payload)
        .map_err(|e| Status::internal(format!("serialize ima request: {e}")))?;
    line.push('\n');

    let stream = tokio::time::timeout(Duration::from_secs(10), UnixStream::connect(socket_path))
        .await
        .map_err(|_| Status::unavailable("IMA session controller connect timed out"))?
        .map_err(|e| Status::unavailable(format!("IMA session controller unavailable: {e}")))?;

    let (reader, mut writer) = stream.into_split();
    writer
        .write_all(line.as_bytes())
        .await
        .map_err(|e| Status::unavailable(format!("IMA controller write failed: {e}")))?;

    let mut buf_reader = BufReader::new(reader);
    let mut resp_line = String::new();
    tokio::time::timeout(
        Duration::from_secs(95),
        buf_reader.read_line(&mut resp_line),
    )
    .await
    .map_err(|_| Status::deadline_exceeded("IMA session controller response timed out"))?
    .map_err(|e| Status::unavailable(format!("IMA controller read failed: {e}")))?;

    if resp_line.len() > 2_000_000 {
        return Err(Status::internal("IMA controller response exceeded limit"));
    }

    let raw: Value = serde_json::from_str(resp_line.trim())
        .map_err(|e| Status::internal(format!("invalid IMA controller JSON: {e}")))?;

    let status_obj = raw.get("status").unwrap_or(&raw);
    let caps = status_obj.get("capabilities");
    let job_obj = raw.get("job").or_else(|| status_obj.get("job"));

    let job = job_obj.and_then(|j| {
        if !j.is_object() {
            return None;
        }
        let counts = j.get("counts").unwrap_or(j);
        let count = |key: &str| counts.get(key)?.as_u64()?.try_into().ok();
        Some(ImaSyncJob {
            state: safe_short(j.get("state"), 48),
            stage: safe_short(j.get("stage").or_else(|| j.get("phase")), 64),
            message: safe_short(j.get("message"), 160),
            discovered: counts
                .get("download_total")
                .or_else(|| counts.get("new_reports"))
                .or_else(|| counts.get("total"))
                .and_then(|v| v.as_i64())
                .unwrap_or(0) as i32,
            downloaded: counts
                .get("downloaded")
                .and_then(|v| v.as_i64())
                .unwrap_or(0) as i32,
            failed: counts
                .get("download_failed")
                .or_else(|| counts.get("failed"))
                .and_then(|v| v.as_i64())
                .unwrap_or(0) as i32,
            catalog_pages: count("catalog_pages").unwrap_or(0),
            catalog_entries: count("catalog_entries").unwrap_or(0),
            new_reports: count("new_reports"),
            download_total: count("download_total"),
        })
    });

    // Strict allowlist screening: never forward cookies, signed URLs, or headers.
    let qr_data_url = safe_qr_data_url(&raw);
    let auth_state = safe_short(
        status_obj
            .get("auth_state")
            .or_else(|| status_obj.get("state"))
            .or_else(|| raw.get("state")),
        48,
    );
    let logged_in = auth_state == "authenticated"
        || status_obj
            .get("logged_in")
            .and_then(|v| v.as_bool())
            .unwrap_or(false);

    Ok(GetImaSessionStatusResponse {
        ok: raw.get("ok").and_then(|v| v.as_bool()).unwrap_or(false),
        state: auth_state,
        logged_in,
        qr_available: status_obj
            .get("qr_available")
            .and_then(|v| v.as_bool())
            .unwrap_or(!qr_data_url.is_empty()),
        resume_only: caps
            .and_then(|c| c.get("resume_only"))
            .and_then(|v| v.as_bool())
            .unwrap_or(false),
        message: safe_short(raw.get("message").or_else(|| status_obj.get("message")), 160),
        error_code: safe_short(
            raw.get("error_code")
                .or_else(|| status_obj.get("auth_error_code")),
            64,
        ),
        qr_data_url,
        job,
    })
}
