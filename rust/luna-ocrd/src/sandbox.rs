use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct PathSandbox {
    allowed_roots: Vec<PathBuf>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SandboxError {
    InvalidPath(String),
    NotFound(String),
    OutsideAllowedRoots(String),
    NotAFile(String),
}

impl std::fmt::Display for SandboxError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InvalidPath(m)
            | Self::NotFound(m)
            | Self::OutsideAllowedRoots(m)
            | Self::NotAFile(m) => write!(f, "{m}"),
        }
    }
}

impl std::error::Error for SandboxError {}

impl PathSandbox {
    pub fn new(roots: &[PathBuf]) -> Result<Self, String> {
        let mut canonical_roots = Vec::with_capacity(roots.len());
        for root in roots {
            let canon = std::fs::canonicalize(root).map_err(|e| {
                format!(
                    "failed to canonicalize allowed root {}: {e}",
                    root.display()
                )
            })?;
            if !canonical_roots.contains(&canon) {
                canonical_roots.push(canon);
            }
        }
        if canonical_roots.is_empty() {
            return Err("PathSandbox requires at least one allowed root".to_string());
        }
        Ok(Self {
            allowed_roots: canonical_roots,
        })
    }

    pub fn allowed_roots(&self) -> &[PathBuf] {
        &self.allowed_roots
    }

    /// Canonicalize `raw_path` and verify it is a regular file strictly inside `allowed_roots`.
    pub fn resolve_image_path(&self, raw_path: &str) -> Result<PathBuf, SandboxError> {
        if raw_path.is_empty() || raw_path.contains('\0') {
            return Err(SandboxError::InvalidPath(
                "image path must be non-empty and contain no NUL bytes".to_string(),
            ));
        }
        let path = Path::new(raw_path);
        let canonical = std::fs::canonicalize(path).map_err(|e| {
            if e.kind() == std::io::ErrorKind::NotFound {
                SandboxError::NotFound(format!("image path does not exist: {raw_path}"))
            } else {
                SandboxError::InvalidPath(format!("cannot resolve image path {raw_path}: {e}"))
            }
        })?;
        if !self
            .allowed_roots
            .iter()
            .any(|root| canonical.starts_with(root))
        {
            return Err(SandboxError::OutsideAllowedRoots(format!(
                "image path is outside allowed_image_roots: {}",
                canonical.display()
            )));
        }
        if !canonical.is_file() {
            return Err(SandboxError::NotAFile(format!(
                "image path is not a regular file: {}",
                canonical.display()
            )));
        }
        Ok(canonical)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use tempfile::tempdir;

    #[test]
    fn allows_file_inside_root_and_rejects_escape() {
        let allowed = tempdir().unwrap();
        let outside = tempdir().unwrap();
        let ok_file = allowed.path().join("page.png");
        fs::write(&ok_file, b"png").unwrap();
        let bad_file = outside.path().join("secret.png");
        fs::write(&bad_file, b"secret").unwrap();

        let sandbox = PathSandbox::new(&[allowed.path().to_path_buf()]).unwrap();
        assert_eq!(
            sandbox
                .resolve_image_path(ok_file.to_str().unwrap())
                .unwrap(),
            fs::canonicalize(&ok_file).unwrap()
        );

        let err = sandbox
            .resolve_image_path(bad_file.to_str().unwrap())
            .unwrap_err();
        assert!(matches!(err, SandboxError::OutsideAllowedRoots(_)));

        // Path traversal attempt via ..
        let traversal = allowed
            .path()
            .join("..")
            .join(outside.path().file_name().unwrap())
            .join("secret.png");
        let err2 = sandbox
            .resolve_image_path(traversal.to_str().unwrap())
            .unwrap_err();
        assert!(matches!(err2, SandboxError::OutsideAllowedRoots(_)));

        // Symlink inside allowed pointing outside must also be rejected
        #[cfg(unix)]
        {
            let link = allowed.path().join("escape.png");
            std::os::unix::fs::symlink(&bad_file, &link).unwrap();
            let err3 = sandbox
                .resolve_image_path(link.to_str().unwrap())
                .unwrap_err();
            assert!(matches!(err3, SandboxError::OutsideAllowedRoots(_)));
        }
    }
}
