use std::fs;
use std::path::{Path, PathBuf};

use base64::engine::general_purpose::STANDARD as BASE64;
use base64::Engine;
use serde::Deserialize;
use serde_json::{json, Value};

const VALID_EFFORTS: &[&str] = &["low", "medium", "high", "xhigh"];

#[derive(Debug, Clone, Deserialize)]
pub struct StructuredRequest {
    pub model: String,
    pub prompt: String,
    #[serde(default)]
    pub instructions: Option<String>,
    pub schema: Value,
    #[serde(default = "default_schema_name")]
    pub schema_name: String,
    #[serde(default)]
    pub reasoning_effort: Option<String>,
    #[serde(default)]
    pub images: Vec<String>,
    #[serde(default)]
    pub timeout_seconds: Option<f64>,
    #[serde(default = "default_forbid_tools")]
    pub forbid_tools: bool,
    #[serde(default)]
    pub max_output_tokens: Option<u64>,
    #[serde(default)]
    pub prompt_cache_key: Option<String>,
    #[serde(default)]
    pub include_raw_output: bool,
}

fn default_schema_name() -> String {
    "structured_output".to_string()
}

fn default_forbid_tools() -> bool {
    true
}

#[derive(Debug, Clone)]
pub struct RequestValidationError {
    pub code: &'static str,
    pub message: String,
}

impl RequestValidationError {
    fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
}

fn is_safe_schema_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 64
        && name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

fn is_safe_cache_key(key: &str) -> bool {
    !key.is_empty()
        && key.len() <= 64
        && key
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-' | b'.' | b':'))
}

fn mime_for_image_path(path: &Path) -> Option<&'static str> {
    let ext = path.extension()?.to_str()?.to_ascii_lowercase();
    match ext.as_str() {
        "png" => Some("image/png"),
        "jpg" | "jpeg" => Some("image/jpeg"),
        "webp" => Some("image/webp"),
        _ => None,
    }
}

fn encode_sandboxed_image(
    raw_path: &str,
    allowed_roots: &[PathBuf],
) -> Result<String, RequestValidationError> {
    if raw_path.trim().is_empty() {
        return Err(RequestValidationError::new(
            "invalid_image_path",
            "image path must not be empty",
        ));
    }
    let path = Path::new(raw_path);
    let canon = fs::canonicalize(path).map_err(|_| {
        RequestValidationError::new("invalid_image_path", "image path does not exist or cannot be resolved")
    })?;
    if !canon.is_file() {
        return Err(RequestValidationError::new(
            "invalid_image_path",
            "image path must be a regular file",
        ));
    }
    if !allowed_roots.iter().any(|root| canon.starts_with(root)) {
        return Err(RequestValidationError::new(
            "invalid_image_path",
            "image path is outside allowed workspace roots",
        ));
    }
    let mime = mime_for_image_path(&canon).ok_or_else(|| {
        RequestValidationError::new("invalid_image_format", "unsupported image format")
    })?;
    let bytes = fs::read(&canon).map_err(|_| {
        RequestValidationError::new("invalid_image_path", "failed to read image file")
    })?;
    let b64 = BASE64.encode(&bytes);
    Ok(format!("data:{mime};base64,{b64}"))
}

/// Validate a caller request and build the OpenAI `/v1/responses` JSON payload.
pub fn build_responses_payload(
    req: &StructuredRequest,
    allowed_image_roots: &[PathBuf],
) -> Result<Value, RequestValidationError> {
    let model = req.model.trim();
    if model.is_empty() || model.len() > 128 {
        return Err(RequestValidationError::new(
            "invalid_model",
            "model must be a non-empty string up to 128 chars",
        ));
    }
    if !req.schema.is_object() {
        return Err(RequestValidationError::new(
            "invalid_schema",
            "schema must be a JSON object",
        ));
    }
    if !is_safe_schema_name(&req.schema_name) {
        return Err(RequestValidationError::new(
            "invalid_schema_name",
            "schema_name must match [A-Za-z0-9_-]{1,64}",
        ));
    }
    if let Some(ref effort) = req.reasoning_effort {
        if !VALID_EFFORTS.contains(&effort.as_str()) {
            return Err(RequestValidationError::new(
                "invalid_reasoning_effort",
                "reasoning_effort must be one of low, medium, high, xhigh",
            ));
        }
    }
    if let Some(t) = req.timeout_seconds {
        if !t.is_finite() || t <= 0.0 || t > 3600.0 {
            return Err(RequestValidationError::new(
                "invalid_timeout",
                "timeout_seconds must be in (0, 3600]",
            ));
        }
    }

    let mut content = Vec::with_capacity(1 + req.images.len());
    content.push(json!({
        "type": "input_text",
        "text": req.prompt,
    }));
    for img_path in &req.images {
        let data_url = encode_sandboxed_image(img_path, allowed_image_roots)?;
        content.push(json!({
            "type": "input_image",
            "image_url": data_url,
            "detail": "high",
        }));
    }

    let mut body = serde_json::Map::new();
    body.insert("model".to_string(), Value::String(model.to_string()));
    body.insert("store".to_string(), Value::Bool(false));
    body.insert("stream".to_string(), Value::Bool(true));
    if let Some(ref instr) = req.instructions {
        if !instr.is_empty() {
            body.insert("instructions".to_string(), Value::String(instr.clone()));
        }
    }
    body.insert(
        "input".to_string(),
        json!([
            {
                "role": "user",
                "content": content,
            }
        ]),
    );
    body.insert(
        "text".to_string(),
        json!({
            "format": {
                "type": "json_schema",
                "name": req.schema_name,
                "strict": true,
                "schema": req.schema,
            }
        }),
    );
    if let Some(ref effort) = req.reasoning_effort {
        body.insert("reasoning".to_string(), json!({ "effort": effort }));
    }
    if let Some(max_toks) = req.max_output_tokens {
        body.insert(
            "max_output_tokens".to_string(),
            Value::Number(max_toks.into()),
        );
    }
    if let Some(ref cache_key) = req.prompt_cache_key {
        let trimmed = cache_key.trim();
        if !trimmed.is_empty() {
            if !is_safe_cache_key(trimmed) {
                return Err(RequestValidationError::new(
                    "invalid_prompt_cache_key",
                    "prompt_cache_key must match [A-Za-z0-9._:-]{1,64}",
                ));
            }
            body.insert(
                "prompt_cache_key".to_string(),
                Value::String(trimmed.to_string()),
            );
        }
    }

    Ok(Value::Object(body))
}
