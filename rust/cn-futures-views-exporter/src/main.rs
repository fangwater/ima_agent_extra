use std::collections::BTreeSet;
use std::path::{Path, PathBuf};
use std::time::Instant;

use anyhow::{bail, Context, Result};
use chrono::Utc;
use clap::{Parser, Subcommand};
use rayon::prelude::*;
use tracing::info;
use tracing_subscriber::EnvFilter;

use cn_futures_views_exporter::analyst::AnalystRegistry;
use cn_futures_views_exporter::catalog::ProductCatalog;
use cn_futures_views_exporter::db::{
    begin_readonly_tx, capture_current_watermarks, detect_dirty_dts, fetch_admitted_views_for_dts,
    fetch_all_dts, fetch_analyst_aliases, fetch_analyst_registry_inputs, fetch_printed_credentials, fetch_team_aggs, PgConnConfig,
};
use cn_futures_views_exporter::domain::{transform_db_row, ExportRow};
use cn_futures_views_exporter::manifest::{Manifest, PartitionEntry, Watermarks};
use cn_futures_views_exporter::schema::VIEWS_REL_PREFIX;
use cn_futures_views_exporter::sync::{
    build_rsync_args, ensure_remote_base_dirs, push_partition_batch_to_remote, push_to_remote,
    remove_local_deleted_partitions, ExclusiveFileLock, RemoteSyncConfig, TempRunDir,
    DEFAULT_REMOTE_HOST, DEFAULT_REMOTE_ROOT, RSYNC_BIN,
};
use cn_futures_views_exporter::verify::{verify_remote_dataset, verify_staging_dir};
use cn_futures_views_exporter::writer::{
    write_analysts_catalog_parquet, write_catalog_parquet, write_partitions_parallel,
};

const DEFAULT_LOCK_FILE: &str =
    "/mnt/nvme-raid0-28t/fanghaizhou/ima_agent_extra/tmp/cn-futures-views-exporter.lock";
const DT_BATCH_SIZE: usize = 16;

#[derive(Parser, Debug)]
#[command(
    name = "cn-futures-views-exporter",
    version,
    about = "Read-only PostgreSQL to partitioned ZSTD Parquet exporter for cn-futures-views-extra (subjective_views)"
)]
struct Cli {
    #[command(subcommand)]
    command: Commands,
}

#[derive(Subcommand, Debug)]
enum Commands {
    /// Incremental watermark-based dirty-dt rebuild and atomic push to remote.
    /// Defaults to direct-to-remote ephemeral mode (zero persistent local Parquet cache).
    Sync {
        /// Plan dirty dts and preview rsync command without mutating local staging or remote.
        #[arg(long)]
        dry_run: bool,
        /// Build local staging files and manifest without pushing to remote (requires `--staging-dir`).
        #[arg(long)]
        no_push: bool,
        /// Optional persistent local staging directory. When omitted, uses an ephemeral NVMe tmp dir
        /// cleaned up on exit and reads previous `_manifest.json` directly from remote.
        #[arg(long)]
        staging_dir: Option<PathBuf>,
        /// SSH remote host alias or address.
        #[arg(long, default_value = DEFAULT_REMOTE_HOST)]
        remote_host: String,
        /// Remote dataset root directory.
        #[arg(long, default_value = DEFAULT_REMOTE_ROOT)]
        remote_root: String,
        /// Number of parallel Rayon worker threads for Parquet writing.
        #[arg(long)]
        workers: Option<usize>,
        /// Exclusive flock path on NVMe.
        #[arg(long, default_value = DEFAULT_LOCK_FILE)]
        lock_file: PathBuf,
    },

    /// Rebuild a date range (`--dt-from`..`--dt-to`) or full dataset (`--full`).
    /// Defaults to direct-to-remote ephemeral mode (streaming batch flush, zero persistent local cache).
    Rebuild {
        /// Inclusive start dt (YYYY-MM-DD).
        #[arg(long)]
        dt_from: Option<String>,
        /// Inclusive end dt (YYYY-MM-DD).
        #[arg(long)]
        dt_to: Option<String>,
        /// Rebuild all dts present in PostgreSQL.
        #[arg(long)]
        full: bool,
        /// Plan target dts and preview rsync without mutating local staging or remote.
        #[arg(long)]
        dry_run: bool,
        /// Write local staging and manifest without pushing to remote (requires `--staging-dir`).
        #[arg(long)]
        no_push: bool,
        /// Number of parallel Rayon worker threads for Parquet writing.
        #[arg(long)]
        workers: Option<usize>,
        /// Optional persistent local staging directory. When omitted, uses an ephemeral NVMe tmp dir
        /// cleaned up on exit and streams each rebuilt batch directly to remote.
        #[arg(long)]
        staging_dir: Option<PathBuf>,
        /// SSH remote host alias or address.
        #[arg(long, default_value = DEFAULT_REMOTE_HOST)]
        remote_host: String,
        /// Remote dataset root directory.
        #[arg(long, default_value = DEFAULT_REMOTE_ROOT)]
        remote_root: String,
        /// Exclusive flock path on NVMe.
        #[arg(long, default_value = DEFAULT_LOCK_FILE)]
        lock_file: PathBuf,
    },

    /// Verify Parquet dataset against `_manifest.json`.
    /// When `--staging-dir` is omitted, verifies directly on `remote_host:remote_root` over SSH.
    Verify {
        /// Optional local staging directory to verify (if omitted, verifies remote dataset over SSH).
        #[arg(long)]
        staging_dir: Option<PathBuf>,
        /// SSH remote host alias or address (used when `--staging-dir` is omitted).
        #[arg(long, default_value = DEFAULT_REMOTE_HOST)]
        remote_host: String,
        /// Remote dataset root directory (used when `--staging-dir` is omitted).
        #[arg(long, default_value = DEFAULT_REMOTE_ROOT)]
        remote_root: String,
        /// Optional cap on number of partition files to verify (default: verify all).
        #[arg(long)]
        sample_limit: Option<usize>,
    },
}

#[tokio::main]
async fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            EnvFilter::try_from_default_env().unwrap_or_else(|_| EnvFilter::new("info")),
        )
        .with_target(false)
        .init();

    let cli = Cli::parse();
    match cli.command {
        Commands::Sync {
            dry_run,
            no_push,
            staging_dir,
            remote_host,
            remote_root,
            workers,
            lock_file,
        } => {
            run_sync(
                staging_dir.as_deref(),
                &lock_file,
                RemoteSyncConfig {
                    host: remote_host,
                    remote_root,
                    dry_run,
                    no_push,
                },
                workers,
            )
            .await
        }
        Commands::Rebuild {
            dt_from,
            dt_to,
            full,
            dry_run,
            no_push,
            workers,
            staging_dir,
            remote_host,
            remote_root,
            lock_file,
        } => {
            run_rebuild(
                staging_dir.as_deref(),
                &lock_file,
                dt_from.as_deref(),
                dt_to.as_deref(),
                full,
                RemoteSyncConfig {
                    host: remote_host,
                    remote_root,
                    dry_run,
                    no_push,
                },
                workers,
            )
            .await
        }
        Commands::Verify {
            staging_dir,
            remote_host,
            remote_root,
            sample_limit,
        } => run_verify(staging_dir.as_deref(), &remote_host, &remote_root, sample_limit),
    }
}

fn new_run_id(prefix: &str) -> String {
    format!("{prefix}-{}", Utc::now().format("%Y%m%dT%H%M%SZ"))
}

fn validate_mode_flags(staging_dir: Option<&Path>, remote_cfg: &RemoteSyncConfig) -> Result<()> {
    if staging_dir.is_none() && remote_cfg.no_push {
        bail!(
            "--no-push cannot be used in default direct-to-remote ephemeral mode because the temporary staging directory is deleted on exit; pass --staging-dir <path> for a local-only run"
        );
    }
    Ok(())
}

fn load_previous_manifest(
    staging_dir: Option<&Path>,
    remote_cfg: &RemoteSyncConfig,
) -> Result<Option<Manifest>> {
    match staging_dir {
        Some(dir) => Manifest::load_if_exists(dir),
        None => Manifest::load_from_remote_if_exists(&remote_cfg.host, &remote_cfg.remote_root),
    }
}

fn format_rsync_preview(staging_dir: Option<&Path>, remote_cfg: &RemoteSyncConfig, dry_run: bool) -> String {
    let preview_src = staging_dir.unwrap_or_else(|| Path::new("<ephemeral-tmp-dir>"));
    format!(
        "{RSYNC_BIN} {}",
        build_rsync_args(preview_src, &remote_cfg.host, &remote_cfg.remote_root, dry_run).join(" ")
    )
}

async fn run_sync(
    staging_dir: Option<&Path>,
    lock_file: &Path,
    remote_cfg: RemoteSyncConfig,
    workers: Option<usize>,
) -> Result<()> {
    let t0 = Instant::now();
    validate_mode_flags(staging_dir, &remote_cfg)?;
    let _lock = ExclusiveFileLock::acquire(lock_file)?;
    let prev_manifest = load_previous_manifest(staging_dir, &remote_cfg)?;

    let pg_cfg = PgConnConfig::from_env();
    let mut client = pg_cfg.connect().await?;
    let tx = begin_readonly_tx(&mut client).await?;

    let (dirty_dts, current_wm) =
        detect_dirty_dts(&tx, prev_manifest.as_ref().map(|m| &m.watermarks)).await?;

    let mode = if staging_dir.is_none() {
        "direct-remote-ephemeral"
    } else {
        "local-staging"
    };

    if dirty_dts.is_empty() {
        tx.commit().await?;
        let rsync_preview = format_rsync_preview(staging_dir, &remote_cfg, remote_cfg.dry_run);
        info!(
            elapsed_ms = t0.elapsed().as_millis(),
            mode,
            dirty_dts = 0,
            dry_run = remote_cfg.dry_run,
            rsync_cmd = %rsync_preview,
            "sync complete: up to date (0 dirty dts)"
        );
        return Ok(());
    }

    if remote_cfg.dry_run {
        tx.commit().await?;
        let rsync_preview = format_rsync_preview(staging_dir, &remote_cfg, true);
        info!(
            elapsed_ms = t0.elapsed().as_millis(),
            mode,
            dirty_dts = dirty_dts.len(),
            sample_dts = ?dirty_dts.iter().take(10).collect::<Vec<_>>(),
            rsync_cmd = %rsync_preview,
            "dry-run sync plan (no local or remote mutations performed)"
        );
        return Ok(());
    }

    let ephemeral = staging_dir.is_none();
    let temp_guard = if ephemeral {
        Some(TempRunDir::create_default()?)
    } else {
        None
    };
    let work_dir = staging_dir.unwrap_or_else(|| temp_guard.as_ref().unwrap().path());
    let stream_flush = ephemeral && dirty_dts.len() > DT_BATCH_SIZE;
    if stream_flush {
        ensure_remote_base_dirs(&remote_cfg.host, &remote_cfg.remote_root)?;
    }

    let run_id = new_run_id("sync");
    let (rep_aggs, sec_aggs) = fetch_analyst_registry_inputs(&tx).await?;
    let printed = fetch_printed_credentials(&tx).await?;
    let aliases = fetch_analyst_aliases(&tx).await?;
    let mut analysts = AnalystRegistry::build_with_embedded_seed(&rep_aggs, &sec_aggs, &printed, &aliases)?;
    analysts.add_teams(&fetch_team_aggs(&tx).await?);
    info!(
        canonical_analysts = analysts.catalog_rows().len(),
        "built deterministic analyst identity registry"
    );
    let (built_partitions, streamed_files) = rebuild_dt_set_in_tx(
        &tx,
        work_dir,
        &dirty_dts,
        &analysts,
        workers,
        if stream_flush { Some(&remote_cfg) } else { None },
    )
    .await?;
    tx.commit().await?;

    finish_and_publish(
        work_dir,
        ephemeral,
        prev_manifest,
        &dirty_dts,
        built_partitions,
        &analysts,
        stream_flush,
        streamed_files,
        current_wm,
        run_id,
        &remote_cfg,
        t0,
    )
}

async fn run_rebuild(
    staging_dir: Option<&Path>,
    lock_file: &Path,
    dt_from: Option<&str>,
    dt_to: Option<&str>,
    full: bool,
    remote_cfg: RemoteSyncConfig,
    workers: Option<usize>,
) -> Result<()> {
    let t0 = Instant::now();
    validate_mode_flags(staging_dir, &remote_cfg)?;
    let _lock = ExclusiveFileLock::acquire(lock_file)?;

    if let Some(f) = dt_from {
        validate_iso_date_arg("--dt-from", f)?;
    }
    if let Some(t) = dt_to {
        validate_iso_date_arg("--dt-to", t)?;
    }
    if let (Some(f), Some(t)) = (dt_from, dt_to) {
        if f > t {
            bail!("--dt-from ({f}) must be <= --dt-to ({t})");
        }
    }

    let prev_manifest = if remote_cfg.dry_run {
        None
    } else {
        // A pushed full rebuild must prune what the *remote* still lists, not the local staging dir.
        let baseline = if full && !remote_cfg.no_push { None } else { staging_dir };
        load_previous_manifest(baseline, &remote_cfg)?
    };

    let pg_cfg = PgConnConfig::from_env();
    let mut client = pg_cfg.connect().await?;
    let tx = begin_readonly_tx(&mut client).await?;

    let current_wm = capture_current_watermarks(&tx).await?;
    let all_dts = fetch_all_dts(&tx).await?;

    let target_dts: BTreeSet<String> = if full || (dt_from.is_none() && dt_to.is_none()) {
        all_dts
    } else {
        all_dts
            .into_iter()
            .filter(|dt| {
                if dt == "_unknown" {
                    return false;
                }
                if let Some(from) = dt_from {
                    if dt.as_str() < from {
                        return false;
                    }
                }
                if let Some(to) = dt_to {
                    if dt.as_str() > to {
                        return false;
                    }
                }
                true
            })
            .collect()
    };

    let mode = if staging_dir.is_none() {
        "direct-remote-ephemeral"
    } else {
        "local-staging"
    };

    if remote_cfg.dry_run {
        tx.commit().await?;
        let rsync_preview = format_rsync_preview(staging_dir, &remote_cfg, true);
        info!(
            elapsed_ms = t0.elapsed().as_millis(),
            mode,
            target_dts = target_dts.len(),
            dt_from = ?dt_from,
            dt_to = ?dt_to,
            full,
            rsync_cmd = %rsync_preview,
            "dry-run rebuild plan (no local or remote mutations performed)"
        );
        return Ok(());
    }

    let ephemeral = staging_dir.is_none();
    let temp_guard = if ephemeral {
        Some(TempRunDir::create_default()?)
    } else {
        None
    };
    let work_dir = staging_dir.unwrap_or_else(|| temp_guard.as_ref().unwrap().path());
    let stream_flush = ephemeral && target_dts.len() > DT_BATCH_SIZE;
    if stream_flush {
        ensure_remote_base_dirs(&remote_cfg.host, &remote_cfg.remote_root)?;
    }

    let run_id = new_run_id(if full { "rebuild-full" } else { "rebuild" });
    let (rep_aggs, sec_aggs) = fetch_analyst_registry_inputs(&tx).await?;
    let printed = fetch_printed_credentials(&tx).await?;
    let aliases = fetch_analyst_aliases(&tx).await?;
    let mut analysts = AnalystRegistry::build_with_embedded_seed(&rep_aggs, &sec_aggs, &printed, &aliases)?;
    analysts.add_teams(&fetch_team_aggs(&tx).await?);
    info!(
        canonical_analysts = analysts.catalog_rows().len(),
        "built deterministic analyst identity registry"
    );
    let (built_partitions, streamed_files) = rebuild_dt_set_in_tx(
        &tx,
        work_dir,
        &target_dts,
        &analysts,
        workers,
        if stream_flush { Some(&remote_cfg) } else { None },
    )
    .await?;
    tx.commit().await?;

    // If full rebuild and an older manifest existed, include its old dts in rebuilt_dts
    // so vanished historical partitions get pruned cleanly.
    let mut manifest_rebuilt_dts = target_dts;
    if full {
        if let Some(ref m) = prev_manifest {
            for p in &m.partitions {
                manifest_rebuilt_dts.insert(p.dt.clone());
            }
        }
    }

    finish_and_publish(
        work_dir,
        ephemeral,
        prev_manifest,
        &manifest_rebuilt_dts,
        built_partitions,
        &analysts,
        stream_flush,
        streamed_files,
        current_wm,
        run_id,
        &remote_cfg,
        t0,
    )
}

async fn rebuild_dt_set_in_tx(
    tx: &tokio_postgres::Transaction<'_>,
    work_dir: &Path,
    dts: &BTreeSet<String>,
    analysts: &AnalystRegistry,
    workers: Option<usize>,
    stream_remote: Option<&RemoteSyncConfig>,
) -> Result<(Vec<PartitionEntry>, usize)> {
    let catalog = ProductCatalog::global();
    let dt_vec: Vec<String> = dts.iter().cloned().collect();
    let mut all_partitions = Vec::new();
    let mut total_raw = 0usize;
    let mut total_export = 0usize;
    let mut total_streamed = 0usize;

    for (batch_idx, chunk) in dt_vec.chunks(DT_BATCH_SIZE).enumerate() {
        let raw_rows = fetch_admitted_views_for_dts(tx, chunk).await?;
        total_raw += raw_rows.len();

        let export_rows: Vec<ExportRow> = raw_rows
            .par_iter()
            .flat_map_iter(|r| transform_db_row(catalog, analysts, r))
            .collect();
        total_export += export_rows.len();

        let written = write_partitions_parallel(work_dir, export_rows, workers)?;

        if let Some(rcfg) = stream_remote {
            let pushed = push_partition_batch_to_remote(work_dir, rcfg, &written)?;
            total_streamed += pushed;
            let views_dir = work_dir.join(VIEWS_REL_PREFIX);
            if views_dir.exists() {
                std::fs::remove_dir_all(&views_dir).with_context(|| {
                    format!(
                        "failed to clean streamed batch dir {}",
                        views_dir.display()
                    )
                })?;
            }
            info!(
                batch = batch_idx + 1,
                dts_in_batch = chunk.len(),
                raw_views = raw_rows.len(),
                written_partitions = written.len(),
                streamed_to_remote = pushed,
                "wrote and streamed dt batch directly to remote (local batch temp cleaned)"
            );
        } else {
            info!(
                batch = batch_idx + 1,
                dts_in_batch = chunk.len(),
                raw_views = raw_rows.len(),
                written_partitions = written.len(),
                "wrote dt batch to staging dir"
            );
        }

        all_partitions.extend(written);
    }

    info!(
        total_dts = dts.len(),
        total_raw_views = total_raw,
        total_export_rows = total_export,
        total_partitions_written = all_partitions.len(),
        streamed_files = total_streamed,
        "completed partition build"
    );
    Ok((all_partitions, total_streamed))
}

#[allow(clippy::too_many_arguments)]
fn finish_and_publish(
    work_dir: &Path,
    ephemeral: bool,
    prev_manifest: Option<Manifest>,
    rebuilt_dts: &BTreeSet<String>,
    built_partitions: Vec<PartitionEntry>,
    analysts: &AnalystRegistry,
    partitions_already_pushed: bool,
    streamed_files: usize,
    current_wm: Watermarks,
    run_id: String,
    remote_cfg: &RemoteSyncConfig,
    t0: Instant,
) -> Result<()> {
    let catalog = ProductCatalog::global();
    let catalog_entry = write_catalog_parquet(work_dir, catalog)?;
    let analysts_catalog_entry = write_analysts_catalog_parquet(work_dir, analysts)?;

    let mut manifest = prev_manifest.unwrap_or_else(|| Manifest::empty(run_id.clone()));
    let newly_deleted = manifest.apply_rebuilt_dts(
        rebuilt_dts,
        built_partitions.clone(),
        catalog_entry,
        analysts_catalog_entry,
        current_wm,
        run_id,
    );

    let removed_local = if ephemeral {
        0
    } else {
        remove_local_deleted_partitions(work_dir, &newly_deleted)?
    };
    manifest.write_atomic(work_dir)?;

    let partitions_to_push: &[PartitionEntry] = if partitions_already_pushed {
        &[]
    } else {
        &built_partitions
    };
    let mut remote_summary = push_to_remote(
        work_dir,
        remote_cfg,
        partitions_to_push,
        &newly_deleted,
        true,
    )?;
    if partitions_already_pushed {
        remote_summary.pushed_files += streamed_files;
    }

    info!(
        elapsed_ms = t0.elapsed().as_millis(),
        mode = if ephemeral {
            "direct-remote-ephemeral"
        } else {
            "local-staging"
        },
        rebuilt_dts = rebuilt_dts.len(),
        written_partitions = built_partitions.len(),
        removed_local_partitions = removed_local,
        manifest_partitions = manifest.partition_count,
        manifest_total_rows = manifest.total_rows,
        remote_pushed_files = remote_summary.pushed_files,
        remote_pruned = remote_summary.pruned_partitions,
        manifest_swapped = remote_summary.manifest_swapped,
        "export pipeline complete"
    );
    Ok(())
}

fn run_verify(
    staging_dir: Option<&Path>,
    remote_host: &str,
    remote_root: &str,
    sample_limit: Option<usize>,
) -> Result<()> {
    let t0 = Instant::now();
    if let Some(dir) = staging_dir {
        let report = verify_staging_dir(dir, sample_limit)?;
        info!(
            elapsed_ms = t0.elapsed().as_millis(),
            mode = "local-staging",
            staging_dir = %dir.display(),
            checked_partitions = report.checked_partitions,
            total_manifest_partitions = report.total_manifest_partitions,
            verified_rows = report.verified_rows,
            catalog_rows = report.catalog_rows,
            analysts_catalog_rows = report.analysts_catalog_rows,
            orphan_files = report.orphan_files,
            "verify passed: exact 49-col Arrow schema, analyst attribution invariants, ZSTD compression, row counts, sort order, and SHA-256 checksums match _manifest.json"
        );
    } else {
        let report = verify_remote_dataset(remote_host, remote_root, sample_limit)?;
        info!(
            elapsed_ms = t0.elapsed().as_millis(),
            mode = "direct-remote",
            host = %report.host,
            remote_root = %report.remote_root,
            checked_partitions = report.checked_partitions,
            total_manifest_partitions = report.total_manifest_partitions,
            verified_rows = report.verified_rows,
            total_manifest_rows = report.total_manifest_rows,
            catalog_rows = report.catalog_rows,
            analysts_catalog_rows = report.analysts_catalog_rows,
            orphan_files = report.orphan_files,
            tmp_files = report.tmp_files,
            par1_checked_files = report.par1_checked_files,
            "remote verify passed: remote _manifest.json, exact byte sizes, 0 .tmp/orphan files, sha256sum, and PAR1 magic bytes verified"
        );
    }
    Ok(())
}

fn validate_iso_date_arg(flag: &str, val: &str) -> Result<()> {
    chrono::NaiveDate::parse_from_str(val, "%Y-%m-%d")
        .with_context(|| format!("{flag} must be YYYY-MM-DD, got {val:?}"))?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_push_without_staging_dir_is_rejected() {
        let cfg = RemoteSyncConfig {
            host: DEFAULT_REMOTE_HOST.to_owned(),
            remote_root: DEFAULT_REMOTE_ROOT.to_owned(),
            dry_run: false,
            no_push: true,
        };
        let err = validate_mode_flags(None, &cfg).unwrap_err();
        assert!(err.to_string().contains("--staging-dir"));

        // Explicit --staging-dir allows --no-push
        assert!(validate_mode_flags(Some(Path::new("/tmp/stage")), &cfg).is_ok());

        // Default direct-to-remote without --no-push is allowed
        let cfg_push = RemoteSyncConfig {
            no_push: false,
            ..cfg
        };
        assert!(validate_mode_flags(None, &cfg_push).is_ok());
    }
}
