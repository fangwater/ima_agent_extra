use std::fs::{self, File, OpenOptions};
use std::io::Write;
use std::os::fd::AsRawFd;
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};

use anyhow::{bail, Context, Result};
use chrono::Utc;
use tracing::{info, warn};

use crate::manifest::{DeletedPartition, PartitionEntry};
use crate::schema::{
    ANALYSTS_CATALOG_REL_PATH, CATALOG_REL_PATH, MANIFEST_REL_PATH, VIEWS_REL_PREFIX,
};

pub const DEFAULT_REMOTE_HOST: &str = "agent_dev";
pub const DEFAULT_REMOTE_ROOT: &str = "/mnt/Data/fanghaizhou/cn-futures-views-extra";
pub const DEFAULT_NVME_TMP_DIR: &str = "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp";
pub const RSYNC_BIN: &str = "/usr/bin/rsync";
pub const SSH_BIN: &str = "/usr/bin/ssh";
pub const REMOTE_MISSING_EXIT_CODE: i32 = 44;

static TEMP_RUN_COUNTER: AtomicU64 = AtomicU64::new(0);

/// Ephemeral per-run staging directory under NVMe `TMPDIR` (or `DEFAULT_NVME_TMP_DIR`).
/// Automatically removes the entire directory tree on `Drop` (normal exit or error),
/// guaranteeing zero persistent local Parquet cache in direct-to-remote mode.
#[derive(Debug)]
pub struct TempRunDir {
    path: PathBuf,
}

impl TempRunDir {
    /// Create a fresh ephemeral run dir under `$TMPDIR` (if set and non-empty)
    /// or `DEFAULT_NVME_TMP_DIR`.
    pub fn create_default() -> Result<Self> {
        let base = std::env::var_os("TMPDIR")
            .filter(|v| !v.is_empty())
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from(DEFAULT_NVME_TMP_DIR));
        Self::create_in(&base)
    }

    /// Create a fresh ephemeral run dir inside `base_dir`.
    pub fn create_in(base_dir: &Path) -> Result<Self> {
        fs::create_dir_all(base_dir).with_context(|| {
            format!(
                "failed to create ephemeral temp base dir {}",
                base_dir.display()
            )
        })?;
        let pid = std::process::id();
        let ts = Utc::now().format("%Y%m%dT%H%M%S%.6fZ");
        let seq = TEMP_RUN_COUNTER.fetch_add(1, Ordering::Relaxed);
        let dir_name = format!("cn-futures-views-run-{pid}-{ts}-{seq}");
        let path = base_dir.join(dir_name);
        fs::create_dir(&path).with_context(|| {
            format!("failed to create ephemeral run dir {}", path.display())
        })?;
        Ok(Self { path })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempRunDir {
    fn drop(&mut self) {
        if self.path.exists() {
            if let Err(err) = fs::remove_dir_all(&self.path) {
                warn!(
                    path = %self.path.display(),
                    error = %err,
                    "failed to clean up ephemeral run dir on drop"
                );
            }
        }
    }
}

/// Exclusive non-blocking `flock` guard on the NVMe lockfile.
pub struct ExclusiveFileLock {
    _file: File,
    path: PathBuf,
}

impl ExclusiveFileLock {
    pub fn acquire(lock_path: &Path) -> Result<Self> {
        if let Some(parent) = lock_path.parent() {
            fs::create_dir_all(parent)
                .with_context(|| format!("failed to create lock dir {}", parent.display()))?;
        }
        let file = OpenOptions::new()
            .create(true)
            .read(true)
            .write(true)
            .truncate(false)
            .open(lock_path)
            .with_context(|| format!("failed to open lockfile {}", lock_path.display()))?;
        let rc = unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) };
        if rc != 0 {
            let err = std::io::Error::last_os_error();
            bail!(
                "another cn-futures-views-exporter instance holds lock {}: {err}",
                lock_path.display()
            );
        }
        Ok(Self {
            _file: file,
            path: lock_path.to_path_buf(),
        })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }
}

/// Remove vanished local partition directories for rebuilt `dt`s.
pub fn remove_local_deleted_partitions(
    staging_dir: &Path,
    deleted: &[DeletedPartition],
) -> Result<usize> {
    let mut removed = 0usize;
    for d in deleted {
        validate_partition_tokens(&d.product_code, &d.dt)?;
        let part_dir = staging_dir
            .join(VIEWS_REL_PREFIX)
            .join(format!("product={}", d.product_code))
            .join(format!("dt={}", d.dt));
        if part_dir.exists() {
            fs::remove_dir_all(&part_dir).with_context(|| {
                format!("failed to remove vanished local partition {}", part_dir.display())
            })?;
            removed += 1;
        }
    }
    Ok(removed)
}

#[derive(Debug, Clone)]
pub struct RemoteSyncConfig {
    pub host: String,
    pub remote_root: String,
    pub dry_run: bool,
    pub no_push: bool,
}

#[derive(Debug, Clone, Default)]
pub struct RemoteSyncSummary {
    pub pushed_files: usize,
    pub pruned_partitions: usize,
    pub manifest_swapped: bool,
    pub rsync_command_preview: Option<String>,
}

/// Strict token validation so remote paths can never inject shell metacharacters or path traversal.
pub fn validate_partition_tokens(product_code: &str, dt: &str) -> Result<()> {
    let valid_code = !product_code.is_empty()
        && product_code
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_');
    if !valid_code {
        bail!("unsafe product_code token: {product_code:?}");
    }
    let valid_dt = dt == "_unknown"
        || (dt.len() == 10
            && dt.as_bytes()[4] == b'-'
            && dt.as_bytes()[7] == b'-'
            && dt
                .bytes()
                .enumerate()
                .all(|(i, b)| i == 4 || i == 7 || b.is_ascii_digit()));
    if !valid_dt {
        bail!("unsafe dt token: {dt:?}");
    }
    Ok(())
}

pub fn validate_remote_root(remote_root: &str) -> Result<String> {
    let trimmed = remote_root.trim().trim_end_matches('/');
    if !trimmed.starts_with('/')
        || trimmed.len() < 4
        || trimmed.contains("..")
        || !trimmed
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'/' | b'-' | b'_' | b'.'))
    {
        bail!("unsafe remote_root path: {remote_root:?}");
    }
    Ok(trimmed.to_owned())
}

pub fn validate_remote_host(host: &str) -> Result<()> {
    if host.is_empty()
        || !host
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.' | b'@'))
    {
        bail!("unsafe remote host: {host:?}");
    }
    Ok(())
}

/// Parse the result of probing `<remote_root>/_manifest.json` over SSH.
/// Exit code `REMOTE_MISSING_EXIT_CODE` (44) cleanly indicates cold start (no manifest yet);
/// any other non-zero exit code (such as SSH exit 255) is returned as an error.
pub fn parse_remote_manifest_probe(
    exit_code: Option<i32>,
    stdout: &[u8],
    stderr: &[u8],
) -> Result<Option<Vec<u8>>> {
    match exit_code {
        Some(0) => Ok(Some(stdout.to_vec())),
        Some(code) if code == REMOTE_MISSING_EXIT_CODE => Ok(None),
        other => {
            let err_text = String::from_utf8_lossy(stderr);
            bail!(
                "remote _manifest.json probe failed (exit={other:?}): {}",
                err_text.trim()
            );
        }
    }
}

/// Read `<remote_root>/_manifest.json` directly from `host` over `ssh -o BatchMode=yes`.
/// Returns `Ok(None)` if the remote manifest does not exist yet (cold start).
pub fn fetch_remote_manifest_bytes(host: &str, remote_root: &str) -> Result<Option<Vec<u8>>> {
    validate_remote_host(host)?;
    let remote_root = validate_remote_root(remote_root)?;
    let cmd = format!(
        "if [ ! -e '{remote_root}/{MANIFEST_REL_PATH}' ]; then exit {REMOTE_MISSING_EXIT_CODE}; fi; cat -- '{remote_root}/{MANIFEST_REL_PATH}'"
    );
    let out = run_ssh_output(host, &cmd)?;
    parse_remote_manifest_probe(out.status.code(), &out.stdout, &out.stderr)
}

/// Ensure `_catalog` and `subjective_views` base directories exist on remote.
pub fn ensure_remote_base_dirs(host: &str, remote_root: &str) -> Result<()> {
    validate_remote_host(host)?;
    let remote_root = validate_remote_root(remote_root)?;
    let mkdir_cmd = format!(
        "mkdir -p '{remote_root}/_catalog' '{remote_root}/{VIEWS_REL_PREFIX}'"
    );
    run_ssh(host, &mkdir_cmd)
}

/// Push a single batch of newly written partitions from `staging_dir` to remote.
/// Used in ephemeral streaming mode so local `.parquet` batch files can be deleted
/// immediately after rsync succeeds without accumulating disk usage in `TMPDIR`.
pub fn push_partition_batch_to_remote(
    staging_dir: &Path,
    cfg: &RemoteSyncConfig,
    batch_partitions: &[PartitionEntry],
) -> Result<usize> {
    if cfg.no_push || cfg.dry_run || batch_partitions.is_empty() {
        return Ok(0);
    }
    validate_remote_host(&cfg.host)?;
    let remote_root = validate_remote_root(&cfg.remote_root)?;
    let mut rel_files = Vec::with_capacity(batch_partitions.len());
    for p in batch_partitions {
        validate_partition_tokens(&p.product_code, &p.dt)?;
        rel_files.push(p.rel_path.clone());
    }
    let rsync_args = build_rsync_args(staging_dir, &cfg.host, &remote_root, false);
    run_rsync_files_from(&rsync_args, &rel_files)?;
    Ok(rel_files.len())
}

pub fn build_rsync_args(
    staging_dir: &Path,
    host: &str,
    remote_root: &str,
    dry_run: bool,
) -> Vec<String> {
    let mut args = vec![
        "-avz".to_owned(),
        "--delay-updates".to_owned(),
        "--partial".to_owned(),
        "--relative".to_owned(),
        "--files-from=-".to_owned(),
        "-e".to_owned(),
        "ssh -o BatchMode=yes".to_owned(),
    ];
    if dry_run {
        args.push("--dry-run".to_owned());
    }
    let src = format!("{}/", staging_dir.display().to_string().trim_end_matches('/'));
    let dst = format!("{host}:{remote_root}/");
    args.push(src);
    args.push(dst);
    args
}

/// Push dirty partitions + `_catalog/products.parquet` + prune deleted remote partitions +
/// atomic manifest-last swap (`rsync _manifest.json -> _manifest.json.tmp` then `ssh mv -f`).
pub fn push_to_remote(
    staging_dir: &Path,
    cfg: &RemoteSyncConfig,
    dirty_partitions: &[PartitionEntry],
    deleted_partitions: &[DeletedPartition],
    sync_catalog: bool,
) -> Result<RemoteSyncSummary> {
    if cfg.no_push {
        info!("--no-push enabled; skipping remote sync to {}", cfg.host);
        return Ok(RemoteSyncSummary::default());
    }
    validate_remote_host(&cfg.host)?;
    let remote_root = validate_remote_root(&cfg.remote_root)?;

    let mut rel_files: Vec<String> = Vec::with_capacity(dirty_partitions.len() + 2);
    if sync_catalog && staging_dir.join(CATALOG_REL_PATH).exists() {
        rel_files.push(CATALOG_REL_PATH.to_owned());
    }
    if sync_catalog && staging_dir.join(ANALYSTS_CATALOG_REL_PATH).exists() {
        rel_files.push(ANALYSTS_CATALOG_REL_PATH.to_owned());
    }
    for p in dirty_partitions {
        validate_partition_tokens(&p.product_code, &p.dt)?;
        rel_files.push(p.rel_path.clone());
    }

    let rsync_args = build_rsync_args(staging_dir, &cfg.host, &remote_root, cfg.dry_run);
    let preview = format!("{RSYNC_BIN} {}", rsync_args.join(" "));

    if cfg.dry_run {
        info!(
            files = rel_files.len(),
            pruned = deleted_partitions.len(),
            cmd = %preview,
            "dry-run remote sync plan"
        );
        // Execute `rsync --dry-run` only if there are files to check; if 0 files, just preview cleanly.
        if !rel_files.is_empty() {
            run_rsync_files_from(&rsync_args, &rel_files)?;
        }
        return Ok(RemoteSyncSummary {
            pushed_files: rel_files.len(),
            pruned_partitions: deleted_partitions.len(),
            manifest_swapped: false,
            rsync_command_preview: Some(preview),
        });
    }

    // 1. Ensure remote base directories exist
    let mkdir_cmd = format!(
        "mkdir -p '{remote_root}/_catalog' '{remote_root}/{VIEWS_REL_PREFIX}'"
    );
    run_ssh(&cfg.host, &mkdir_cmd)?;

    // 2. Sync dirty partitions + catalog via single batched rsync --delay-updates --partial
    if !rel_files.is_empty() {
        run_rsync_files_from(&rsync_args, &rel_files)?;
    }

    // 3. Prune deleted remote partitions safely
    let mut pruned = 0usize;
    if !deleted_partitions.is_empty() {
        let mut rm_targets = Vec::with_capacity(deleted_partitions.len());
        for d in deleted_partitions {
            validate_partition_tokens(&d.product_code, &d.dt)?;
            rm_targets.push(format!(
                "'{remote_root}/{VIEWS_REL_PREFIX}/product={}/dt={}'",
                d.product_code, d.dt
            ));
        }
        // Batch in chunks of 200 to stay far below command line limits
        for chunk in rm_targets.chunks(200) {
            let rm_cmd = format!("rm -rf -- {}", chunk.join(" "));
            run_ssh(&cfg.host, &rm_cmd)?;
            pruned += chunk.len();
        }
    }

    // 4. Manifest-last atomic publish: rsync _manifest.json -> _manifest.json.tmp, then remote mv -f
    let local_manifest = staging_dir.join(MANIFEST_REL_PATH);
    if !local_manifest.exists() {
        bail!(
            "local manifest missing before atomic publish: {}",
            local_manifest.display()
        );
    }
    let remote_tmp = format!("{}:{remote_root}/{MANIFEST_REL_PATH}.tmp", cfg.host);
    let status = Command::new(RSYNC_BIN)
        .args([
            "-avz",
            "--delay-updates",
            "--partial",
            "-e",
            "ssh -o BatchMode=yes",
        ])
        .arg(&local_manifest)
        .arg(&remote_tmp)
        .status()
        .context("failed to spawn rsync for _manifest.json.tmp")?;
    if !status.success() {
        bail!("rsync _manifest.json.tmp failed with status {status}");
    }

    let swap_cmd = format!(
        "mv -f '{remote_root}/{MANIFEST_REL_PATH}.tmp' '{remote_root}/{MANIFEST_REL_PATH}'"
    );
    run_ssh(&cfg.host, &swap_cmd)?;

    info!(
        pushed_files = rel_files.len(),
        pruned_partitions = pruned,
        host = %cfg.host,
        remote_root = %remote_root,
        "remote sync and manifest-last atomic swap complete"
    );

    Ok(RemoteSyncSummary {
        pushed_files: rel_files.len(),
        pruned_partitions: pruned,
        manifest_swapped: true,
        rsync_command_preview: Some(preview),
    })
}

fn run_rsync_files_from(args: &[String], rel_files: &[String]) -> Result<()> {
    let mut child = Command::new(RSYNC_BIN)
        .args(args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .with_context(|| format!("failed to spawn {RSYNC_BIN}"))?;
    let mut stdin = child
        .stdin
        .take()
        .context("failed to open stdin for rsync")?;
    let (out_res, write_res) = std::thread::scope(|s| {
        let writer = s.spawn(move || -> std::io::Result<()> {
            for rel in rel_files {
                writeln!(stdin, "{rel}")?;
            }
            stdin.flush()?;
            drop(stdin);
            Ok(())
        });
        let output = child.wait_with_output();
        let w = writer.join().expect("rsync stdin writer thread panicked");
        (output, w)
    });
    let out = out_res.context("failed waiting on rsync")?;
    if !out.status.success() {
        let stderr = String::from_utf8_lossy(&out.stderr);
        warn!(%stderr, "rsync failed");
        bail!("rsync exited with {}: {}", out.status, stderr.trim());
    }
    write_res.context("failed writing file list to rsync stdin")?;
    Ok(())
}

pub fn run_ssh_output(host: &str, remote_cmd: &str) -> Result<Output> {
    validate_remote_host(host)?;
    Command::new(SSH_BIN)
        .args(["-o", "BatchMode=yes", host, remote_cmd])
        .output()
        .with_context(|| format!("failed to spawn {SSH_BIN} to {host}"))
}

pub fn run_ssh_with_stdin_lines(
    host: &str,
    remote_cmd: &str,
    lines: &[String],
) -> Result<Output> {
    validate_remote_host(host)?;
    let mut child = Command::new(SSH_BIN)
        .args(["-o", "BatchMode=yes", host, remote_cmd])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .with_context(|| format!("failed to spawn {SSH_BIN} to {host}"))?;
    let mut stdin = child
        .stdin
        .take()
        .context("failed to open stdin for ssh")?;
    let (out_res, write_res) = std::thread::scope(|s| {
        let writer = s.spawn(move || -> std::io::Result<()> {
            for line in lines {
                writeln!(stdin, "{line}")?;
            }
            stdin.flush()?;
            drop(stdin);
            Ok(())
        });
        let output = child.wait_with_output();
        let w = writer.join().expect("ssh stdin writer thread panicked");
        (output, w)
    });
    let out = out_res.context("failed waiting on ssh")?;
    if out.status.success() {
        write_res.context("failed writing payload to ssh stdin")?;
    }
    Ok(out)
}

fn run_ssh(host: &str, remote_cmd: &str) -> Result<()> {
    let out = run_ssh_output(host, remote_cmd)?;
    if !out.status.success() {
        let stderr = String::from_utf8_lossy(&out.stderr);
        bail!(
            "ssh {host} command failed ({}): {}",
            out.status,
            stderr.trim()
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use tempfile::tempdir;

    #[test]
    fn flock_blocks_second_holder_and_releases_on_drop() {
        let dir = tempdir().unwrap();
        let lock_path = dir.path().join("test.lock");
        let guard = ExclusiveFileLock::acquire(&lock_path).unwrap();
        assert!(ExclusiveFileLock::acquire(&lock_path).is_err());
        drop(guard);
        let _guard2 = ExclusiveFileLock::acquire(&lock_path).unwrap();
    }

    #[test]
    fn token_and_remote_root_validation_blocks_injection() {
        assert!(validate_partition_tokens("rb", "2026-12-08").is_ok());
        assert!(validate_partition_tokens("_macro_or_sector", "_unknown").is_ok());
        assert!(validate_partition_tokens("rb;rm -rf", "2026-12-08").is_err());
        assert!(validate_partition_tokens("rb", "../etc").is_err());
        assert!(validate_remote_root("/mnt/Data/fanghaizhou/cn-futures-views-extra").is_ok());
        assert!(validate_remote_root("/mnt/Data/$(id)").is_err());
        assert!(validate_remote_root("relative/path").is_err());
    }

    #[test]
    fn rsync_args_contain_delay_updates_and_dry_run() {
        let args = build_rsync_args(
            Path::new("/mnt/nvme/stage"),
            "agent_dev",
            "/mnt/Data/fanghaizhou/cn-futures-views-extra",
            true,
        );
        assert!(args.contains(&"--delay-updates".to_owned()));
        assert!(args.contains(&"--partial".to_owned()));
        assert!(args.contains(&"--dry-run".to_owned()));
        assert_eq!(
            args.last().unwrap(),
            "agent_dev:/mnt/Data/fanghaizhou/cn-futures-views-extra/"
        );
    }

    #[test]
    fn temp_run_dir_cleans_up_nested_files_on_normal_drop_and_early_error() {
        let base = tempdir().unwrap();

        // 1. Normal drop cleans up entire tree
        let created_path = {
            let tmp = TempRunDir::create_in(base.path()).unwrap();
            let p = tmp.path().to_path_buf();
            assert!(p.exists());
            let nested = p.join("subjective_views/product=rb/dt=2026-12-08");
            fs::create_dir_all(&nested).unwrap();
            fs::write(nested.join("part-000.parquet"), b"PAR1testPAR1").unwrap();
            assert!(nested.join("part-000.parquet").exists());
            p
        };
        assert!(
            !created_path.exists(),
            "TempRunDir must remove directory on normal drop"
        );

        // 2. Early error return cleans up entire tree
        let mut leaked_path = PathBuf::new();
        let res: Result<()> = (|| {
            let tmp = TempRunDir::create_in(base.path())?;
            leaked_path = tmp.path().to_path_buf();
            fs::write(leaked_path.join("_manifest.json"), b"{}")?;
            bail!("simulated failure mid-run");
        })();
        assert!(res.is_err());
        assert!(
            !leaked_path.exists(),
            "TempRunDir must remove directory when returning Err"
        );
    }

    #[test]
    fn remote_manifest_probe_distinguishes_cold_start_from_ssh_error() {
        // Exit 0 returns payload bytes
        let ok = parse_remote_manifest_probe(Some(0), br#"{"ok":true}"#, b"").unwrap();
        assert_eq!(ok.as_deref(), Some(&br#"{"ok":true}"#[..]));

        // Exit 44 (missing file) cleanly returns None for cold start
        let missing =
            parse_remote_manifest_probe(Some(REMOTE_MISSING_EXIT_CODE), b"", b"").unwrap();
        assert!(missing.is_none());

        // SSH error (exit 255) or permission error (exit 1) must NOT silently fall back to None
        assert!(
            parse_remote_manifest_probe(Some(255), b"", b"ssh: connect to host failed").is_err()
        );
        assert!(parse_remote_manifest_probe(Some(1), b"", b"Permission denied").is_err());
        assert!(parse_remote_manifest_probe(None, b"", b"killed by signal").is_err());
    }
}
