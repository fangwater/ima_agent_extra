use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};

use serde::Deserialize;

/// Redacted wrapper for bearer tokens so secrets can never appear in Debug output or logs.
#[derive(Clone)]
pub struct SecretString(String);

impl SecretString {
    pub fn new(value: String) -> Self {
        Self(value)
    }

    pub fn expose(&self) -> &str {
        &self.0
    }
}

impl fmt::Debug for SecretString {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("[REDACTED]")
    }
}

#[derive(Debug, Clone, Deserialize)]
pub struct DaemonConfig {
    #[serde(default = "default_socket_path")]
    pub socket_path: PathBuf,
    #[serde(default)]
    pub allowed_image_roots: Vec<PathBuf>,
    #[serde(default = "default_timeout_seconds")]
    pub default_timeout_seconds: f64,
    #[serde(default = "default_max_attempts")]
    pub max_attempts: usize,
    #[serde(default = "default_cooldown_429_seconds")]
    pub cooldown_429_seconds: f64,
    #[serde(default = "default_cooldown_5xx_seconds")]
    pub cooldown_5xx_seconds: f64,
    #[serde(default = "default_cooldown_transport_seconds")]
    pub cooldown_transport_seconds: f64,
    #[serde(default = "default_ewma_alpha")]
    pub ewma_alpha: f64,
    #[serde(default = "default_ewma_initial_ms")]
    pub ewma_initial_ms: f64,
    pub gateways: Vec<GatewayConfig>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct GatewayConfig {
    pub id: String,
    pub base_url: String,
    #[serde(default)]
    pub key_file: Option<PathBuf>,
    /// Intended for tests only; production configs should always use `key_file`.
    #[serde(default)]
    pub api_key: Option<String>,
    #[serde(default)]
    pub ca_cert_file: Option<PathBuf>,
    #[serde(default = "default_max_concurrency")]
    pub max_concurrency: usize,
    #[serde(default = "default_weight")]
    pub weight: f64,
    #[serde(default = "default_timeout_seconds")]
    pub timeout_seconds: f64,
    #[serde(default = "default_no_proxy")]
    pub no_proxy: bool,
    /// Optional allowlist of model slugs this gateway serves; empty means all models.
    #[serde(default)]
    pub allowed_models: Vec<String>,
}

fn default_socket_path() -> PathBuf {
    PathBuf::from("run/luna-transportd.sock")
}
fn default_timeout_seconds() -> f64 {
    300.0
}
fn default_max_attempts() -> usize {
    2
}
fn default_cooldown_429_seconds() -> f64 {
    15.0
}
fn default_cooldown_5xx_seconds() -> f64 {
    5.0
}
fn default_cooldown_transport_seconds() -> f64 {
    5.0
}
fn default_ewma_alpha() -> f64 {
    0.2
}
fn default_ewma_initial_ms() -> f64 {
    5000.0
}
fn default_max_concurrency() -> usize {
    16
}
fn default_weight() -> f64 {
    1.0
}
fn default_no_proxy() -> bool {
    true
}

#[derive(Debug, Clone)]
pub struct ResolvedGatewayConfig {
    pub id: String,
    pub base_url: String,
    pub api_key: SecretString,
    pub ca_cert_pem: Option<Vec<u8>>,
    pub max_concurrency: usize,
    pub weight: f64,
    pub timeout_seconds: f64,
    pub no_proxy: bool,
    pub allowed_models: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct ResolvedDaemonConfig {
    pub socket_path: PathBuf,
    pub allowed_image_roots: Vec<PathBuf>,
    pub default_timeout_seconds: f64,
    pub max_attempts: usize,
    pub cooldown_429_seconds: f64,
    pub cooldown_5xx_seconds: f64,
    pub cooldown_transport_seconds: f64,
    pub ewma_alpha: f64,
    pub ewma_initial_ms: f64,
    pub gateways: Vec<ResolvedGatewayConfig>,
}

pub fn is_valid_gateway_id(id: &str) -> bool {
    !id.is_empty()
        && id.len() <= 64
        && id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}

fn resolve_path(base_dir: &Path, path: &Path) -> PathBuf {
    if path.is_absolute() {
        path.to_path_buf()
    } else {
        base_dir.join(path)
    }
}

impl DaemonConfig {
    pub fn load_from_file(path: &Path, base_dir: &Path) -> Result<ResolvedDaemonConfig, String> {
        let raw = fs::read_to_string(path)
            .map_err(|e| format!("failed to read config {}: {e}", path.display()))?;
        let cfg: DaemonConfig = serde_json::from_str(&raw)
            .map_err(|e| format!("failed to parse config {}: {e}", path.display()))?;
        cfg.resolve(base_dir)
    }

    pub fn resolve(self, base_dir: &Path) -> Result<ResolvedDaemonConfig, String> {
        if self.gateways.is_empty() {
            return Err("config must define at least one gateway".to_string());
        }
        if !(0.0 < self.ewma_alpha && self.ewma_alpha <= 1.0) {
            return Err("ewma_alpha must be in (0, 1]".to_string());
        }
        if !self.ewma_initial_ms.is_finite() || self.ewma_initial_ms <= 0.0 {
            return Err("ewma_initial_ms must be positive".to_string());
        }
        if self.max_attempts == 0 {
            return Err("max_attempts must be >= 1".to_string());
        }

        let socket_path = resolve_path(base_dir, &self.socket_path);

        let mut allowed_image_roots = Vec::new();
        let raw_roots = if self.allowed_image_roots.is_empty() {
            vec![base_dir.to_path_buf()]
        } else {
            self.allowed_image_roots
        };
        for root in raw_roots {
            let resolved = resolve_path(base_dir, &root);
            let canon = fs::canonicalize(&resolved).map_err(|e| {
                format!(
                    "failed to canonicalize allowed_image_root {}: {e}",
                    resolved.display()
                )
            })?;
            allowed_image_roots.push(canon);
        }

        let mut seen_ids = std::collections::HashSet::new();
        let mut gateways = Vec::with_capacity(self.gateways.len());
        for gw in self.gateways {
            if !is_valid_gateway_id(&gw.id) {
                return Err(format!("invalid gateway id '{}'", gw.id));
            }
            if !seen_ids.insert(gw.id.clone()) {
                return Err(format!("duplicate gateway id '{}'", gw.id));
            }
            if gw.max_concurrency == 0 {
                return Err(format!("gateway '{}' max_concurrency must be >= 1", gw.id));
            }
            if !gw.weight.is_finite() || gw.weight <= 0.0 {
                return Err(format!("gateway '{}' weight must be positive", gw.id));
            }
            if !gw.timeout_seconds.is_finite() || gw.timeout_seconds <= 0.0 {
                return Err(format!(
                    "gateway '{}' timeout_seconds must be positive",
                    gw.id
                ));
            }
            if !(gw.base_url.starts_with("http://") || gw.base_url.starts_with("https://")) {
                return Err(format!(
                    "gateway '{}' base_url must start with http:// or https://",
                    gw.id
                ));
            }

            let key_raw = if let Some(ref kf) = gw.key_file {
                let kp = resolve_path(base_dir, kf);
                fs::read_to_string(&kp).map_err(|e| {
                    format!(
                        "gateway '{}' failed to read key_file {}: {e}",
                        gw.id,
                        kp.display()
                    )
                })?
            } else if let Some(inline) = gw.api_key {
                inline
            } else {
                return Err(format!("gateway '{}' must specify key_file", gw.id));
            };
            let trimmed_key = key_raw.trim().to_string();
            if trimmed_key.is_empty() {
                return Err(format!("gateway '{}' API key is empty", gw.id));
            }

            let ca_cert_pem = match gw.ca_cert_file {
                Some(ref cf) => {
                    let cp = resolve_path(base_dir, cf);
                    let bytes = fs::read(&cp).map_err(|e| {
                        format!(
                            "gateway '{}' failed to read ca_cert_file {}: {e}",
                            gw.id,
                            cp.display()
                        )
                    })?;
                    Some(bytes)
                }
                None => None,
            };

            gateways.push(ResolvedGatewayConfig {
                id: gw.id,
                base_url: gw.base_url,
                api_key: SecretString::new(trimmed_key),
                ca_cert_pem,
                max_concurrency: gw.max_concurrency,
                weight: gw.weight,
                timeout_seconds: gw.timeout_seconds,
                no_proxy: gw.no_proxy,
                allowed_models: gw
                    .allowed_models
                    .into_iter()
                    .map(|m| m.trim().to_string())
                    .filter(|m| !m.is_empty())
                    .collect(),
            });
        }

        Ok(ResolvedDaemonConfig {
            socket_path,
            allowed_image_roots,
            default_timeout_seconds: self.default_timeout_seconds,
            max_attempts: self.max_attempts,
            cooldown_429_seconds: self.cooldown_429_seconds,
            cooldown_5xx_seconds: self.cooldown_5xx_seconds,
            cooldown_transport_seconds: self.cooldown_transport_seconds,
            ewma_alpha: self.ewma_alpha,
            ewma_initial_ms: self.ewma_initial_ms,
            gateways,
        })
    }
}
