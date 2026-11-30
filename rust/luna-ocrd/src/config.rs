use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct DaemonConfig {
    pub socket_path: PathBuf,
    pub base_dir: PathBuf,
    pub allowed_roots: Vec<PathBuf>,
    pub ort_dylib_path: PathBuf,
    pub models_dir: PathBuf,
    pub workers: usize,
    pub det_workers: usize,
    pub intra_threads: usize,
    pub inter_threads: usize,
    pub max_pixels: u64,
    pub stop_grace_secs: f64,
    pub max_side_len: usize,
    pub det_max_candidates: usize,
    pub grpc_listen: Option<String>,
    pub auth_token: Option<String>,
    pub cuda_devices: Vec<i32>,
    pub cuda_mem_limit_mb: usize,
}

impl DaemonConfig {
    pub fn resolve_default_ort_dylib(base_dir: &Path) -> PathBuf {
        if let Ok(env_path) = std::env::var("ORT_DYLIB_PATH") {
            let p = PathBuf::from(env_path);
            if p.exists() {
                return p;
            }
        }
        let default_rel = ".venv-ocr/lib/python3.12/site-packages/onnxruntime/capi/libonnxruntime.so.1.31.1";
        let candidate = base_dir.join(default_rel);
        if candidate.exists() {
            return candidate;
        }
        // Fallback: look for any libonnxruntime.so* in the capi directory.
        let capi_dir = base_dir.join(".venv-ocr/lib/python3.12/site-packages/onnxruntime/capi");
        if let Ok(entries) = std::fs::read_dir(&capi_dir) {
            let mut found: Vec<PathBuf> = entries
                .flatten()
                .map(|e| e.path())
                .filter(|p| {
                    p.file_name()
                        .and_then(|n| n.to_str())
                        .map(|n| n.starts_with("libonnxruntime.so"))
                        .unwrap_or(false)
                })
                .collect();
            found.sort();
            if let Some(p) = found.into_iter().next() {
                return p;
            }
        }
        candidate
    }

    pub fn resolve_default_models_dir(base_dir: &Path) -> PathBuf {
        base_dir.join(".venv-ocr/lib/python3.12/site-packages/rapidocr_onnxruntime/models")
    }

    pub fn det_model_path(&self) -> PathBuf {
        self.models_dir.join("ch_PP-OCRv4_det_infer.onnx")
    }

    pub fn cls_model_path(&self) -> PathBuf {
        self.models_dir.join("ch_ppocr_mobile_v2.0_cls_infer.onnx")
    }

    pub fn rec_model_path(&self) -> PathBuf {
        self.models_dir.join("ch_PP-OCRv4_rec_infer.onnx")
    }

    pub fn validate(&self) -> Result<(), String> {
        if self.workers == 0 {
            return Err("workers must be >= 1".to_string());
        }
        if self.det_workers == 0 {
            return Err("det_workers must be >= 1".to_string());
        }
        if self.intra_threads == 0 {
            return Err("intra_threads must be >= 1".to_string());
        }
        if self.inter_threads == 0 {
            return Err("inter_threads must be >= 1".to_string());
        }
        if self.allowed_roots.is_empty() {
            return Err("at least one allowed_root is required".to_string());
        }
        if !self.ort_dylib_path.is_file() {
            return Err(format!(
                "ONNXRuntime shared library not found: {}",
                self.ort_dylib_path.display()
            ));
        }
        for model in [
            self.det_model_path(),
            self.cls_model_path(),
            self.rec_model_path(),
        ] {
            if !model.is_file() {
                return Err(format!("ONNX model file not found: {}", model.display()));
            }
        }
        Ok(())
    }
}
