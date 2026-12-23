use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File};
use std::io::Read;
use std::path::Path;

use anyhow::{bail, Context, Result};
use arrow_array::cast::AsArray;
use arrow_array::{Array, RecordBatch};
use parquet::arrow::arrow_reader::ParquetRecordBatchReaderBuilder;
use parquet::basic::Compression;
use sha2::{Digest, Sha256};

use crate::manifest::Manifest;
use crate::analyst::TEAM_TIER;
use crate::schema::{
    analysts_catalog_schema, products_catalog_schema, subjective_views_schema,
    ANALYSTS_CATALOG_REL_PATH, CATALOG_REL_PATH, VIEWS_REL_PREFIX,
};
use crate::sync::{
    run_ssh_output, run_ssh_with_stdin_lines, validate_partition_tokens, validate_remote_host,
    validate_remote_root,
};

#[derive(Debug, Clone)]
pub struct VerifyReport {
    pub checked_partitions: usize,
    pub total_manifest_partitions: usize,
    pub verified_rows: u64,
    pub catalog_rows: u64,
    pub analysts_catalog_rows: u64,
    pub orphan_files: usize,
}

#[derive(Debug, Clone)]
pub struct RemoteVerifyReport {
    pub host: String,
    pub remote_root: String,
    pub checked_partitions: usize,
    pub total_manifest_partitions: usize,
    pub verified_rows: u64,
    pub total_manifest_rows: u64,
    pub catalog_rows: u64,
    pub analysts_catalog_rows: u64,
    pub orphan_files: usize,
    pub tmp_files: usize,
    pub par1_checked_files: usize,
}

pub fn sha256_file(path: &Path) -> Result<(String, u64)> {
    let mut file =
        File::open(path).with_context(|| format!("failed to open {} for hashing", path.display()))?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65_536];
    let mut total = 0u64;
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
        total += n as u64;
    }
    let digest = hasher.finalize();
    let mut hex = String::with_capacity(64);
    for b in digest {
        use std::fmt::Write;
        let _ = write!(&mut hex, "{b:02x}");
    }
    Ok((hex, total))
}

pub fn verify_staging_dir(staging_dir: &Path, sample_limit: Option<usize>) -> Result<VerifyReport> {
    let manifest = Manifest::load_if_exists(staging_dir)?
        .with_context(|| format!("_manifest.json not found in {}", staging_dir.display()))?;

    // 1. Verify _catalog/products.parquet
    let catalog = manifest
        .catalog
        .as_ref()
        .context("manifest is missing catalog entry")?;
    let catalog_path = staging_dir.join(&catalog.rel_path);
    verify_parquet_file(
        &catalog_path,
        &products_catalog_schema(),
        catalog.row_count,
        catalog.byte_size,
        &catalog.sha256,
        false,
        None,
    )
    .with_context(|| format!("catalog verification failed: {}", catalog_path.display()))?;

    // 1b. Verify _catalog/analysts.parquet and load canonical analyst_id set for referential check
    let analysts_catalog = manifest
        .analysts_catalog
        .as_ref()
        .context("manifest is missing analysts_catalog entry")?;
    let analysts_catalog_path = staging_dir.join(&analysts_catalog.rel_path);
    verify_parquet_file(
        &analysts_catalog_path,
        &analysts_catalog_schema(),
        analysts_catalog.row_count,
        analysts_catalog.byte_size,
        &analysts_catalog.sha256,
        false,
        None,
    )
    .with_context(|| {
        format!(
            "analysts catalog verification failed: {}",
            analysts_catalog_path.display()
        )
    })?;
    let known_analyst_ids = load_analyst_ids_from_catalog(&analysts_catalog_path)?;

    // 2. Verify partition files (all or sampled)
    let expected_schema = subjective_views_schema();
    let to_check = match sample_limit {
        Some(limit) => manifest.partitions.len().min(limit),
        None => manifest.partitions.len(),
    };

    let mut verified_rows = 0u64;
    for entry in &manifest.partitions[..to_check] {
        let full_path = staging_dir.join(&entry.rel_path);
        verify_parquet_file(
            &full_path,
            &expected_schema,
            entry.row_count,
            entry.byte_size,
            &entry.sha256,
            true,
            Some(&known_analyst_ids),
        )
        .with_context(|| format!("partition verification failed: {}", entry.rel_path))?;
        verified_rows += entry.row_count;
    }

    // 3. Check for orphan .parquet files under subjective_views when verifying full manifest
    let mut orphan_files = 0usize;
    if sample_limit.is_none() {
        let expected_set: BTreeSet<&str> = manifest
            .partitions
            .iter()
            .map(|p| p.rel_path.as_str())
            .collect();
        let views_root = staging_dir.join(VIEWS_REL_PREFIX);
        if views_root.exists() {
            let mut found = Vec::new();
            collect_parquet_files(staging_dir, &views_root, &mut found)?;
            for rel in found {
                if !expected_set.contains(rel.as_str()) {
                    orphan_files += 1;
                }
            }
            if orphan_files > 0 {
                bail!(
                    "found {orphan_files} orphan parquet file(s) under {} not listed in _manifest.json",
                    views_root.display()
                );
            }
        }
    }

    Ok(VerifyReport {
        checked_partitions: to_check,
        total_manifest_partitions: manifest.partitions.len(),
        verified_rows,
        catalog_rows: catalog.row_count,
        analysts_catalog_rows: analysts_catalog.row_count,
        orphan_files,
    })
}

fn load_analyst_ids_from_catalog(path: &Path) -> Result<BTreeSet<String>> {
    let file = File::open(path)?;
    let reader = ParquetRecordBatchReaderBuilder::try_new(file)?.build()?;
    let mut ids = BTreeSet::new();
    let mut prev: Option<String> = None;
    for batch_res in reader {
        let batch = batch_res?;
        let col = batch
            .column_by_name("analyst_id")
            .context("analysts catalog missing analyst_id")?
            .as_string::<i32>();
        for i in 0..batch.num_rows() {
            let aid = col.value(i).to_owned();
            if let Some(ref p) = prev {
                if &aid <= p {
                    bail!("analysts catalog not strictly sorted ascending at {aid:?} after {p:?}");
                }
            }
            prev = Some(aid.clone());
            ids.insert(aid);
        }
    }
    Ok(ids)
}

fn verify_parquet_file(
    path: &Path,
    expected_schema: &arrow_schema::Schema,
    expected_rows: u64,
    expected_bytes: u64,
    expected_sha256: &str,
    check_views_invariants: bool,
    known_analyst_ids: Option<&BTreeSet<String>>,
) -> Result<()> {
    if !path.exists() {
        bail!("missing file {}", path.display());
    }
    let (actual_sha, actual_bytes) = sha256_file(path)?;
    if actual_bytes != expected_bytes {
        bail!(
            "byte_size mismatch: expected {expected_bytes}, actual {actual_bytes}"
        );
    }
    if actual_sha != expected_sha256 {
        bail!(
            "sha256 mismatch: expected {expected_sha256}, actual {actual_sha}"
        );
    }

    let file = File::open(path)?;
    let builder = ParquetRecordBatchReaderBuilder::try_new(file)
        .context("failed to read Parquet footer")?;

    // Check schema 1:1 (names, order, types, nullability)
    let actual_schema = builder.schema();
    if actual_schema.fields().len() != expected_schema.fields().len() {
        bail!(
            "schema field count mismatch: expected {}, actual {}",
            expected_schema.fields().len(),
            actual_schema.fields().len()
        );
    }
    for (exp, act) in expected_schema.fields().iter().zip(actual_schema.fields().iter()) {
        if exp.name() != act.name()
            || exp.data_type() != act.data_type()
            || exp.is_nullable() != act.is_nullable()
        {
            bail!(
                "schema field mismatch: expected {:?}, actual {:?}",
                exp,
                act
            );
        }
    }

    // Check ZSTD compression on every column chunk + row count in metadata
    let meta = builder.metadata();
    let meta_rows = meta.file_metadata().num_rows() as u64;
    if meta_rows != expected_rows {
        bail!("metadata row_count mismatch: expected {expected_rows}, actual {meta_rows}");
    }
    for rg in meta.row_groups() {
        for col in rg.columns() {
            match col.compression() {
                Compression::ZSTD(_) => {}
                other => {
                    bail!(
                        "column {} is compressed with {:?}, expected ZSTD",
                        col.column_path().string(),
                        other
                    );
                }
            }
        }
    }

    // Stream-read every batch to confirm decodability, exact row count, and deterministic sort order
    let reader = builder.build()?;
    let mut read_rows = 0u64;
    let mut prev_sort_key: Option<(String, String, String, String, String, String)> = None;
    for batch_res in reader {
        let batch = batch_res?;
        read_rows += batch.num_rows() as u64;
        if check_views_invariants {
            verify_batch_sort_order(&batch, &mut prev_sort_key)?;
            verify_batch_attribution_invariants(&batch, known_analyst_ids)?;
        }
    }
    if read_rows != expected_rows {
        bail!("decoded row count mismatch: expected {expected_rows}, actual {read_rows}");
    }
    Ok(())
}

fn verify_batch_sort_order(
    batch: &RecordBatch,
    prev: &mut Option<(String, String, String, String, String, String)>,
) -> Result<()> {
    let product_code = batch
        .column_by_name("product_code")
        .context("missing product_code")?
        .as_string::<i32>();
    let dt = batch
        .column_by_name("dt")
        .context("missing dt")?
        .as_string::<i32>();
    let institution = batch
        .column_by_name("institution")
        .context("missing institution")?
        .as_string::<i32>();
    let report_title = batch
        .column_by_name("report_title")
        .context("missing report_title")?
        .as_string::<i32>();
    let subject = batch
        .column_by_name("subject")
        .context("missing subject")?
        .as_string::<i32>();
    let statement = batch
        .column_by_name("statement")
        .context("missing statement")?
        .as_string::<i32>();

    for i in 0..batch.num_rows() {
        let cur = (
            product_code.value(i).to_owned(),
            dt.value(i).to_owned(),
            if institution.is_null(i) {
                String::new()
            } else {
                institution.value(i).to_owned()
            },
            if report_title.is_null(i) {
                String::new()
            } else {
                report_title.value(i).to_owned()
            },
            subject.value(i).to_owned(),
            statement.value(i).to_owned(),
        );
        if let Some(p) = prev.as_ref() {
            if &cur < p {
                bail!("deterministic sort order violation at row {i}");
            }
        }
        *prev = Some(cur);
    }
    Ok(())
}

fn verify_batch_attribution_invariants(
    batch: &RecordBatch,
    known_analyst_ids: Option<&BTreeSet<String>>,
) -> Result<()> {
    let attr_kind = batch
        .column_by_name("attribution_kind")
        .context("missing attribution_kind")?
        .as_string::<i32>();
    let analyst_id = batch
        .column_by_name("analyst_id")
        .context("missing analyst_id")?
        .as_string::<i32>();
    let analyst_name = batch
        .column_by_name("analyst_name")
        .context("missing analyst_name")?
        .as_string::<i32>();
    let analyst_ids = batch
        .column_by_name("analyst_ids")
        .context("missing analyst_ids")?
        .as_list::<i32>();
    let analyst_card = batch
        .column_by_name("analyst_cardinality")
        .context("missing analyst_cardinality")?
        .as_primitive::<arrow_array::types::Int16Type>();
    let analyst_tier = batch
        .column_by_name("analyst_id_tier")
        .context("missing analyst_id_tier")?
        .as_string::<i32>();
    let analyst_src = batch
        .column_by_name("analyst_credit_source")
        .context("missing analyst_credit_source")?
        .as_string::<i32>();
    let inferred = batch
        .column_by_name("analyst_id_inferred")
        .context("missing analyst_id_inferred")?
        .as_string::<i32>();
    let cited_name = batch
        .column_by_name("cited_source_name")
        .context("missing cited_source_name")?
        .as_string::<i32>();

    for i in 0..batch.num_rows() {
        let kind = attr_kind.value(i);
        if !inferred.is_null(i) {
            let individual = !analyst_id.is_null(i) && analyst_tier.value(i) != TEAM_TIER;
            if kind != "author" || individual {
                bail!("row {i}: analyst_id_inferred requires an author view without an individual signer");
            }
            if known_analyst_ids.is_some_and(|known| !known.contains(inferred.value(i))) {
                bail!("row {i}: analyst_id_inferred missing from _catalog/analysts.parquet");
            }
        }
        if kind != "author" {
            if !analyst_id.is_null(i)
                || !analyst_name.is_null(i)
                || !analyst_ids.is_null(i)
                || !analyst_card.is_null(i)
                || !analyst_tier.is_null(i)
                || !analyst_src.is_null(i)
            {
                bail!(
                    "row {i}: non-author attribution_kind={kind:?} must have NULL analyst columns"
                );
            }
        } else {
            if !cited_name.is_null(i) {
                bail!("row {i}: author view must have NULL cited_source_name");
            }
            if !analyst_id.is_null(i) {
                let primary = analyst_id.value(i);
                let is_team = primary.starts_with("anl_team_");
                if is_team != (!analyst_tier.is_null(i) && analyst_tier.value(i) == TEAM_TIER) {
                    bail!("row {i}: {primary:?} disagrees with analyst_id_tier");
                }
                if is_team {
                    if analyst_name.is_null(i) || !analyst_ids.is_null(i) || !analyst_card.is_null(i) {
                        bail!("row {i}: team {primary:?} must be named and have NULL analyst_ids/cardinality");
                    }
                    if known_analyst_ids.is_some_and(|known| !known.contains(primary)) {
                        bail!("row {i}: team {primary:?} missing from _catalog/analysts.parquet");
                    }
                    continue;
                }
                if analyst_name.is_null(i)
                    || analyst_ids.is_null(i)
                    || analyst_card.is_null(i)
                    || analyst_tier.is_null(i)
                    || analyst_src.is_null(i)
                {
                    bail!("row {i}: non-null analyst_id={primary:?} missing companion analyst fields");
                }
                let list_val = analyst_ids.value(i);
                let str_vals = list_val.as_string::<i32>();
                let len = str_vals.len();
                let card = analyst_card.value(i) as usize;
                if len == 0 || len != card {
                    bail!(
                        "row {i}: analyst_ids len ({len}) != analyst_cardinality ({card})"
                    );
                }
                if str_vals.value(0) != primary {
                    bail!(
                        "row {i}: analyst_ids[0]={:?} != analyst_id={primary:?}",
                        str_vals.value(0)
                    );
                }
                if let Some(known) = known_analyst_ids {
                    for j in 0..len {
                        let aid = str_vals.value(j);
                        if !known.contains(aid) {
                            bail!(
                                "row {i}: analyst_id {aid:?} missing from _catalog/analysts.parquet"
                            );
                        }
                    }
                }
            } else if !analyst_ids.is_null(i) || !analyst_card.is_null(i) {
                bail!("row {i}: NULL analyst_id must also have NULL analyst_ids and analyst_cardinality");
            }
        }
    }
    Ok(())
}

fn collect_parquet_files(base: &Path, dir: &Path, out: &mut Vec<String>) -> Result<()> {
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let path = entry.path();
        if path.is_dir() {
            collect_parquet_files(base, &path, out)?;
        } else if path.extension().and_then(|s| s.to_str()) == Some("parquet") {
            let rel = path
                .strip_prefix(base)
                .unwrap_or(&path)
                .to_string_lossy()
                .replace('\\', "/");
            out.push(rel);
        }
    }
    Ok(())
}

fn is_valid_sha256_hex(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

/// Validate manifest metadata safety before sending any paths or digests over SSH.
fn validate_manifest_entries_for_remote(manifest: &Manifest) -> Result<()> {
    let catalog = manifest
        .catalog
        .as_ref()
        .context("remote _manifest.json is missing catalog entry")?;
    if catalog.rel_path != CATALOG_REL_PATH {
        bail!(
            "unexpected catalog rel_path in remote manifest: {:?} (expected {:?})",
            catalog.rel_path,
            CATALOG_REL_PATH
        );
    }
    if !is_valid_sha256_hex(&catalog.sha256) {
        bail!("invalid catalog sha256 in remote manifest: {:?}", catalog.sha256);
    }
    if let Some(acat) = manifest.analysts_catalog.as_ref() {
        if acat.rel_path != ANALYSTS_CATALOG_REL_PATH {
            bail!(
                "unexpected analysts_catalog rel_path in remote manifest: {:?} (expected {:?})",
                acat.rel_path,
                ANALYSTS_CATALOG_REL_PATH
            );
        }
        if !is_valid_sha256_hex(&acat.sha256) {
            bail!(
                "invalid analysts_catalog sha256 in remote manifest: {:?}",
                acat.sha256
            );
        }
    }
    for entry in &manifest.partitions {
        validate_partition_tokens(&entry.product_code, &entry.dt)?;
        let expected_rel = format!(
            "{VIEWS_REL_PREFIX}/product={}/dt={}/part-000.parquet",
            entry.product_code, entry.dt
        );
        if entry.rel_path != expected_rel {
            bail!(
                "unexpected partition rel_path in remote manifest: {:?} (expected {:?})",
                entry.rel_path,
                expected_rel
            );
        }
        if !is_valid_sha256_hex(&entry.sha256) {
            bail!(
                "invalid partition sha256 for {} in remote manifest: {:?}",
                entry.rel_path,
                entry.sha256
            );
        }
    }
    Ok(())
}

/// Audit the remote `find . \( -name '*.parquet' -o -name '*.tmp' \) -type f -printf '%P\t%s\n'`
/// output against the remote manifest:
/// - 0 leftover `.tmp` files anywhere under remote_root
/// - `_catalog/products.parquet` exists with exact byte size
/// - Every partition listed in `_manifest.json` exists with exact byte size
/// - 0 orphan `.parquet` files under `subjective_views/`
pub fn audit_remote_inventory(manifest: &Manifest, find_stdout: &str) -> Result<()> {
    let catalog = manifest
        .catalog
        .as_ref()
        .context("remote _manifest.json is missing catalog entry")?;

    let mut tmp_files = Vec::new();
    let mut found_parquet: BTreeMap<String, u64> = BTreeMap::new();

    for raw_line in find_stdout.lines() {
        let line = raw_line.trim_end_matches('\r');
        if line.is_empty() {
            continue;
        }
        let Some((rel, size_str)) = line.rsplit_once('\t') else {
            bail!("unexpected line from remote find inventory: {line:?}");
        };
        if rel.ends_with(".tmp") {
            tmp_files.push(rel.to_owned());
            continue;
        }
        if rel.ends_with(".parquet") {
            let size: u64 = size_str
                .parse()
                .with_context(|| format!("invalid byte size {size_str:?} for remote file {rel}"))?;
            found_parquet.insert(rel.to_owned(), size);
        }
    }

    if !tmp_files.is_empty() {
        let sample: Vec<&str> = tmp_files.iter().take(10).map(String::as_str).collect();
        bail!(
            "found {} leftover .tmp file(s) on remote (sample: {:?})",
            tmp_files.len(),
            sample
        );
    }

    // Check catalog existence and exact byte size
    match found_parquet.get(&catalog.rel_path) {
        None => bail!("missing remote catalog file {}", catalog.rel_path),
        Some(&actual_bytes) if actual_bytes != catalog.byte_size => {
            bail!(
                "remote catalog byte_size mismatch for {}: expected {}, actual {}",
                catalog.rel_path,
                catalog.byte_size,
                actual_bytes
            );
        }
        Some(_) => {}
    }

    // Check analysts catalog existence and exact byte size when declared in manifest
    if let Some(acat) = manifest.analysts_catalog.as_ref() {
        match found_parquet.get(&acat.rel_path) {
            None => bail!("missing remote analysts catalog file {}", acat.rel_path),
            Some(&actual_bytes) if actual_bytes != acat.byte_size => {
                bail!(
                    "remote analysts catalog byte_size mismatch for {}: expected {}, actual {}",
                    acat.rel_path,
                    acat.byte_size,
                    actual_bytes
                );
            }
            Some(_) => {}
        }
    }

    // Check every manifest partition exists with exact byte size
    let mut expected_views: BTreeSet<&str> = BTreeSet::new();
    let mut missing_partitions = Vec::new();
    let mut size_mismatches = Vec::new();
    for entry in &manifest.partitions {
        expected_views.insert(entry.rel_path.as_str());
        match found_parquet.get(&entry.rel_path) {
            None => missing_partitions.push(entry.rel_path.as_str()),
            Some(&actual_bytes) if actual_bytes != entry.byte_size => {
                size_mismatches.push(format!(
                    "{} (expected {}, actual {})",
                    entry.rel_path, entry.byte_size, actual_bytes
                ));
            }
            Some(_) => {}
        }
    }
    if !missing_partitions.is_empty() {
        let sample: Vec<&str> = missing_partitions.iter().take(10).copied().collect();
        bail!(
            "missing {} remote partition file(s) listed in _manifest.json (sample: {:?})",
            missing_partitions.len(),
            sample
        );
    }
    if !size_mismatches.is_empty() {
        let sample: Vec<&str> = size_mismatches.iter().take(10).map(String::as_str).collect();
        bail!(
            "found {} remote partition byte_size mismatch(es) (sample: {:?})",
            size_mismatches.len(),
            sample
        );
    }

    // Check 0 orphan .parquet files under subjective_views/
    let views_prefix = format!("{VIEWS_REL_PREFIX}/");
    let orphans: Vec<&str> = found_parquet
        .keys()
        .filter(|rel| rel.starts_with(&views_prefix) && !expected_views.contains(rel.as_str()))
        .map(String::as_str)
        .collect();
    if !orphans.is_empty() {
        let sample: Vec<&str> = orphans.iter().take(10).copied().collect();
        bail!(
            "found {} orphan .parquet file(s) under remote {VIEWS_REL_PREFIX} not listed in _manifest.json (sample: {:?})",
            orphans.len(),
            sample
        );
    }

    Ok(())
}

/// Verify the dataset directly on `host:remote_root` over SSH without any local Parquet cache:
/// 1. Fetch and parse remote `_manifest.json`
/// 2. Check all expected partition files & `_catalog/products.parquet` exist with exact byte sizes,
///    0 leftover `.tmp` files, and 0 orphan `.parquet` files
/// 3. Run `sha256sum -c` on remote (all partitions or `--sample-limit N`, plus catalog)
/// 4. Check Parquet `PAR1` header + footer magic bytes on the verified remote files
pub fn verify_remote_dataset(
    host: &str,
    remote_root: &str,
    sample_limit: Option<usize>,
) -> Result<RemoteVerifyReport> {
    validate_remote_host(host)?;
    let remote_root = validate_remote_root(remote_root)?;

    let manifest = Manifest::load_from_remote_if_exists(host, &remote_root)?
        .with_context(|| format!("_manifest.json not found on {host}:{remote_root}"))?;
    validate_manifest_entries_for_remote(&manifest)?;

    let catalog = manifest
        .catalog
        .as_ref()
        .context("remote _manifest.json is missing catalog entry")?;

    // 1. Inventory scan: existence, exact byte sizes, 0 .tmp, 0 orphan .parquet
    let find_cmd = format!(
        "cd '{remote_root}' && find . \\( -name '*.parquet' -o -name '*.tmp' \\) -type f -printf '%P\\t%s\\n'"
    );
    let find_out = run_ssh_output(host, &find_cmd)?;
    if !find_out.status.success() {
        let stderr = String::from_utf8_lossy(&find_out.stderr);
        bail!(
            "remote inventory find failed on {host}:{remote_root} ({}): {}",
            find_out.status,
            stderr.trim()
        );
    }
    let find_stdout = String::from_utf8(find_out.stdout)
        .context("remote inventory find output was not valid UTF-8")?;
    audit_remote_inventory(&manifest, &find_stdout)?;

    // 2. Select files for remote sha256sum + PAR1 magic verification
    let to_check = match sample_limit {
        Some(limit) => manifest.partitions.len().min(limit),
        None => manifest.partitions.len(),
    };
    let mut sha_lines = Vec::with_capacity(to_check + 2);
    let mut rel_lines = Vec::with_capacity(to_check + 2);
    sha_lines.push(format!("{}  {}", catalog.sha256, catalog.rel_path));
    rel_lines.push(catalog.rel_path.clone());
    let analysts_catalog_rows = if let Some(acat) = manifest.analysts_catalog.as_ref() {
        sha_lines.push(format!("{}  {}", acat.sha256, acat.rel_path));
        rel_lines.push(acat.rel_path.clone());
        acat.row_count
    } else {
        0
    };

    let mut verified_rows = 0u64;
    for entry in &manifest.partitions[..to_check] {
        sha_lines.push(format!("{}  {}", entry.sha256, entry.rel_path));
        rel_lines.push(entry.rel_path.clone());
        verified_rows += entry.row_count;
    }

    // 3. Remote sha256sum -c --quiet -
    let sha_cmd = format!("cd '{remote_root}' && sha256sum -c --quiet -");
    let sha_out = run_ssh_with_stdin_lines(host, &sha_cmd, &sha_lines)?;
    if !sha_out.status.success() {
        let stdout = String::from_utf8_lossy(&sha_out.stdout);
        let stderr = String::from_utf8_lossy(&sha_out.stderr);
        bail!(
            "remote sha256sum verification failed on {host}:{remote_root} ({}): stdout={} stderr={}",
            sha_out.status,
            stdout.trim(),
            stderr.trim()
        );
    }

    // 4. Remote PAR1 header & footer magic bytes check on all checked files (catalog + sampled/all partitions)
    let par1_py = concat!(
        "import os,sys\n",
        "root=sys.argv[1]\n",
        "bad=[]\n",
        "n=0\n",
        "for line in sys.stdin:\n",
        "    rel=line.strip()\n",
        "    if not rel: continue\n",
        "    p=os.path.join(root,rel)\n",
        "    with open(p,\"rb\") as f:\n",
        "        f.seek(0,2); sz=f.tell()\n",
        "        if sz<8: bad.append(f\"{rel}: size={sz}\")\n",
        "        else:\n",
        "            f.seek(0); h=f.read(4); f.seek(-4,2); t=f.read(4)\n",
        "            if h!=b\"PAR1\" or t!=b\"PAR1\": bad.append(f\"{rel}: head={h!r} tail={t!r}\")\n",
        "    n+=1\n",
        "if bad: sys.stderr.write(chr(10).join(bad[:20])+chr(10)); sys.exit(1)\n",
        "print(n)"
    );
    let par1_cmd = format!("python3 -c '{par1_py}' '{remote_root}'");
    let par1_out = run_ssh_with_stdin_lines(host, &par1_cmd, &rel_lines)?;
    if !par1_out.status.success() {
        let stderr = String::from_utf8_lossy(&par1_out.stderr);
        bail!(
            "remote PAR1 magic byte verification failed on {host}:{remote_root} ({}): {}",
            par1_out.status,
            stderr.trim()
        );
    }
    let par1_checked_files: usize = String::from_utf8_lossy(&par1_out.stdout)
        .trim()
        .parse()
        .with_context(|| {
            format!(
                "unexpected PAR1 verifier output: {:?}",
                String::from_utf8_lossy(&par1_out.stdout)
            )
        })?;
    if par1_checked_files != rel_lines.len() {
        bail!(
            "remote PAR1 verifier checked {} files, expected {}",
            par1_checked_files,
            rel_lines.len()
        );
    }

    Ok(RemoteVerifyReport {
        host: host.to_owned(),
        remote_root,
        checked_partitions: to_check,
        total_manifest_partitions: manifest.partitions.len(),
        verified_rows,
        total_manifest_rows: manifest.total_rows,
        catalog_rows: catalog.row_count,
        analysts_catalog_rows,
        orphan_files: 0,
        tmp_files: 0,
        par1_checked_files,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::manifest::{CatalogEntry, PartitionEntry, Watermarks};

    fn sample_manifest() -> Manifest {
        let mut m = Manifest::empty("test-run".to_owned());
        let mut dts = BTreeSet::new();
        dts.insert("2026-12-08".to_owned());
        m.apply_rebuilt_dts(
            &dts,
            vec![PartitionEntry {
                product_code: "rb".to_owned(),
                dt: "2026-12-08".to_owned(),
                rel_path: "subjective_views/product=rb/dt=2026-12-08/part-000.parquet"
                    .to_owned(),
                row_count: 10,
                byte_size: 4096,
                sha256: "a".repeat(64),
            }],
            CatalogEntry {
                rel_path: CATALOG_REL_PATH.to_owned(),
                row_count: 83,
                byte_size: 2048,
                sha256: "b".repeat(64),
            },
            CatalogEntry {
                rel_path: ANALYSTS_CATALOG_REL_PATH.to_owned(),
                row_count: 1400,
                byte_size: 8192,
                sha256: "c".repeat(64),
            },
            Watermarks::default(),
            "test-run".to_owned(),
        );
        m
    }

    #[test]
    fn audit_remote_inventory_passes_on_exact_match_and_catches_anomalies() {
        let m = sample_manifest();
        let good = "_catalog/products.parquet\t2048\n\
                    _catalog/analysts.parquet\t8192\n\
                    subjective_views/product=rb/dt=2026-12-08/part-000.parquet\t4096\n";
        assert!(audit_remote_inventory(&m, good).is_ok());

        // Leftover .tmp file fails
        let with_tmp = format!("{good}_manifest.json.tmp\t123\n");
        assert!(audit_remote_inventory(&m, &with_tmp).is_err());

        // Byte size mismatch fails
        let bad_size = "_catalog/products.parquet\t2048\n\
                        _catalog/analysts.parquet\t8192\n\
                        subjective_views/product=rb/dt=2026-12-08/part-000.parquet\t9999\n";
        assert!(audit_remote_inventory(&m, bad_size).is_err());

        // Missing analysts catalog fails
        let missing_acat = "_catalog/products.parquet\t2048\n\
                            subjective_views/product=rb/dt=2026-12-08/part-000.parquet\t4096\n";
        assert!(audit_remote_inventory(&m, missing_acat).is_err());

        // Missing partition fails
        let missing = "_catalog/products.parquet\t2048\n\
                       _catalog/analysts.parquet\t8192\n";
        assert!(audit_remote_inventory(&m, missing).is_err());

        // Orphan .parquet fails
        let orphan = format!(
            "{good}subjective_views/product=cu/dt=2026-12-08/part-000.parquet\t512\n"
        );
        assert!(audit_remote_inventory(&m, &orphan).is_err());
    }
}
