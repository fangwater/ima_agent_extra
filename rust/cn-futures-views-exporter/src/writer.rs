use std::collections::BTreeMap;
use std::fs::{self, File};
use std::path::Path;
use std::sync::Arc;

use anyhow::{Context, Result};
use arrow_array::builder::{
    BooleanBuilder, Date32Builder, Float32Builder, Int16Builder, Int64Builder, ListBuilder,
    StringBuilder,
};
use arrow_array::{ArrayRef, RecordBatch};
use arrow_schema::{DataType, Field};
use chrono::NaiveDate;
use parquet::arrow::ArrowWriter;
use parquet::basic::{Compression, ZstdLevel};
use parquet::file::properties::{EnabledStatistics, WriterProperties};
use parquet::schema::types::ColumnPath;
use rayon::prelude::*;

use crate::analyst::AnalystRegistry;
use crate::catalog::ProductCatalog;
use crate::domain::ExportRow;
use crate::manifest::{CatalogEntry, PartitionEntry};
use crate::schema::{
    analysts_catalog_schema, products_catalog_schema, subjective_views_schema,
    ANALYSTS_CATALOG_REL_PATH, CATALOG_REL_PATH, MAX_ROW_GROUP_SIZE, NO_DICT_COLUMNS,
    VIEWS_REL_PREFIX,
};
use crate::sync::validate_partition_tokens;
use crate::verify::sha256_file;

const UNIX_EPOCH_DAYS_OFFSET: i32 = 719_163; // NaiveDate::from_ymd_opt(1970, 1, 1).num_days_from_ce()

#[inline]
fn naive_date_to_date32(d: NaiveDate) -> i32 {
    use chrono::Datelike;
    d.num_days_from_ce() - UNIX_EPOCH_DAYS_OFFSET
}

fn views_writer_properties() -> Result<WriterProperties> {
    let mut builder = WriterProperties::builder()
        .set_compression(Compression::ZSTD(ZstdLevel::try_new(3)?))
        .set_dictionary_enabled(true)
        .set_statistics_enabled(EnabledStatistics::Page)
        .set_max_row_group_row_count(Some(MAX_ROW_GROUP_SIZE));

    for col in NO_DICT_COLUMNS {
        builder = builder.set_column_dictionary_enabled(ColumnPath::from(*col), false);
    }

    Ok(builder.build())
}

fn catalog_writer_properties() -> Result<WriterProperties> {
    Ok(WriterProperties::builder()
        .set_compression(Compression::ZSTD(ZstdLevel::try_new(3)?))
        .set_dictionary_enabled(true)
        .set_statistics_enabled(EnabledStatistics::Page)
        .build())
}

/// Deterministic sort key:
/// `(product_code, dt, institution, report_title, subject, statement)`.
pub fn sort_export_rows(rows: &mut [ExportRow]) {
    rows.sort_by(|a, b| {
        a.product_code
            .cmp(&b.product_code)
            .then_with(|| a.dt.cmp(&b.dt))
            .then_with(|| {
                a.institution
                    .as_deref()
                    .unwrap_or("")
                    .cmp(b.institution.as_deref().unwrap_or(""))
            })
            .then_with(|| {
                a.report_title
                    .as_deref()
                    .unwrap_or("")
                    .cmp(b.report_title.as_deref().unwrap_or(""))
            })
            .then_with(|| a.subject.cmp(&b.subject))
            .then_with(|| a.statement.cmp(&b.statement))
    });
}

/// Build an Arrow `RecordBatch` matching the exact 49-column `subjective_views` schema.
pub fn build_views_record_batch(rows: &[ExportRow]) -> Result<RecordBatch> {
    let n = rows.len();
    let schema = subjective_views_schema();

    // 1. commodity (8)
    let mut product_code = StringBuilder::with_capacity(n, n * 6);
    let mut product_name = StringBuilder::with_capacity(n, n * 12);
    let mut sector = StringBuilder::with_capacity(n, n * 8);
    let mut exchange = StringBuilder::with_capacity(n, n * 6);
    let mut subject = StringBuilder::with_capacity(n, n * 24);
    let mut contract = StringBuilder::with_capacity(n, n * 8);
    let mut product_routing_kind = StringBuilder::with_capacity(n, n * 14);
    let mut subject_chain_node = StringBuilder::with_capacity(n, n * 8);

    // 2. time_pit (2)
    let mut dt = StringBuilder::with_capacity(n, n * 10);
    let mut effective_trading_day = Date32Builder::with_capacity(n);

    // 3. stance (12)
    let mut kind = StringBuilder::with_capacity(n, n * 10);
    let mut stance_type = StringBuilder::with_capacity(n, n * 18);
    let mut topic_slot = StringBuilder::with_capacity(n, n * 12);
    let mut assertion_role = StringBuilder::with_capacity(n, n * 16);
    let mut view_role = StringBuilder::with_capacity(n, n * 18);
    let mut metric_direction = StringBuilder::with_capacity(n, n * 14);
    let mut price_implication = StringBuilder::with_capacity(n, n * 10);
    let mut price_direction = StringBuilder::with_capacity(n, n * 8);
    let mut price_level = StringBuilder::with_capacity(n, n * 8);
    let mut conviction = StringBuilder::with_capacity(n, n * 10);
    let mut view_score = Float32Builder::with_capacity(n);
    let mut driver_tags = ListBuilder::new(StringBuilder::new()).with_field(Arc::new(Field::new(
        "element",
        DataType::Utf8,
        true,
    )));

    // 4. strategy (7)
    let mut strategy_action = StringBuilder::with_capacity(n, n * 10);
    let mut entry_zone = StringBuilder::with_capacity(n, n * 8);
    let mut stop_loss = StringBuilder::with_capacity(n, n * 8);
    let mut target_zone = StringBuilder::with_capacity(n, n * 8);
    let mut long_leg = StringBuilder::with_capacity(n, n * 8);
    let mut short_leg = StringBuilder::with_capacity(n, n * 8);
    let mut is_option_order = BooleanBuilder::with_capacity(n);

    // 5. horizon (7)
    let mut horizon_group = StringBuilder::with_capacity(n, n * 12);
    let mut time_reference_role = StringBuilder::with_capacity(n, n * 12);
    let mut time_granularity = StringBuilder::with_capacity(n, n * 12);
    let mut horizon_text = StringBuilder::with_capacity(n, n * 12);
    let mut horizon_start = Date32Builder::with_capacity(n);
    let mut horizon_end = Date32Builder::with_capacity(n);
    let mut condition_text = StringBuilder::with_capacity(n, n * 8);

    // 6. attribution (3)
    let mut institution = StringBuilder::with_capacity(n, n * 16);
    let mut attribution_kind = StringBuilder::with_capacity(n, n * 12);
    let mut report_title = StringBuilder::with_capacity(n, n * 48);

    // 7. evidence (2)
    let mut statement = StringBuilder::with_capacity(n, n * 120);
    let mut quote = StringBuilder::with_capacity(n, n * 180);

    // 8. append-only nullable analyst & third-party attribution (7)
    let mut analyst_id = StringBuilder::with_capacity(n, n * 14);
    let mut analyst_name = StringBuilder::with_capacity(n, n * 10);
    let mut analyst_ids = ListBuilder::new(StringBuilder::new()).with_field(Arc::new(Field::new(
        "element",
        DataType::Utf8,
        true,
    )));
    let mut analyst_cardinality = Int16Builder::with_capacity(n);
    let mut analyst_id_tier = StringBuilder::with_capacity(n, n * 14);
    let mut analyst_id_inferred = StringBuilder::with_capacity(n, n * 2);
    let mut analyst_credit_source = StringBuilder::with_capacity(n, n * 16);
    let mut cited_source_name = StringBuilder::with_capacity(n, n * 8);

    for row in rows {
        product_code.append_value(&row.product_code);
        product_name.append_value(&row.product_name);
        sector.append_value(&row.sector);
        exchange.append_option(row.exchange.as_deref());
        subject.append_value(&row.subject);
        contract.append_option(row.contract.as_deref());
        product_routing_kind.append_value(&row.product_routing_kind);
        subject_chain_node.append_option(row.subject_chain_node.as_deref());

        dt.append_value(&row.dt);
        effective_trading_day.append_option(row.effective_trading_day.map(naive_date_to_date32));

        kind.append_value(&row.kind);
        stance_type.append_value(&row.stance_type);
        topic_slot.append_value(&row.topic_slot);
        assertion_role.append_value(&row.assertion_role);
        view_role.append_value(&row.view_role);
        metric_direction.append_value(&row.metric_direction);
        price_implication.append_value(&row.price_implication);
        price_direction.append_option(row.price_direction.as_deref());
        price_level.append_value(&row.price_level);
        conviction.append_value(&row.conviction);
        view_score.append_option(row.view_score);
        for tag in &row.driver_tags {
            driver_tags.values().append_value(tag);
        }
        driver_tags.append(true);

        strategy_action.append_value(&row.strategy_action);
        entry_zone.append_option(row.entry_zone.as_deref());
        stop_loss.append_option(row.stop_loss.as_deref());
        target_zone.append_option(row.target_zone.as_deref());
        long_leg.append_option(row.long_leg.as_deref());
        short_leg.append_option(row.short_leg.as_deref());
        is_option_order.append_value(row.is_option_order);

        horizon_group.append_value(&row.horizon_group);
        time_reference_role.append_value(&row.time_reference_role);
        time_granularity.append_value(&row.time_granularity);
        horizon_text.append_option(row.horizon_text.as_deref());
        horizon_start.append_option(row.horizon_start.map(naive_date_to_date32));
        horizon_end.append_option(row.horizon_end.map(naive_date_to_date32));
        condition_text.append_option(row.condition_text.as_deref());

        institution.append_option(row.institution.as_deref());
        attribution_kind.append_value(&row.attribution_kind);
        report_title.append_option(row.report_title.as_deref());

        statement.append_value(&row.statement);
        quote.append_value(&row.quote);

        analyst_id.append_option(row.analyst_id.as_deref());
        analyst_name.append_option(row.analyst_name.as_deref());
        match &row.analyst_ids {
            Some(ids) => {
                for aid in ids {
                    analyst_ids.values().append_value(aid);
                }
                analyst_ids.append(true);
            }
            None => analyst_ids.append(false),
        }
        analyst_cardinality.append_option(row.analyst_cardinality);
        analyst_id_tier.append_option(row.analyst_id_tier.as_deref());
        analyst_id_inferred.append_option(row.analyst_id_inferred.as_deref());
        analyst_credit_source.append_option(row.analyst_credit_source.as_deref());
        cited_source_name.append_option(row.cited_source_name.as_deref());
    }

    let columns: Vec<ArrayRef> = vec![
        Arc::new(product_code.finish()),
        Arc::new(product_name.finish()),
        Arc::new(sector.finish()),
        Arc::new(exchange.finish()),
        Arc::new(subject.finish()),
        Arc::new(contract.finish()),
        Arc::new(product_routing_kind.finish()),
        Arc::new(subject_chain_node.finish()),
        Arc::new(dt.finish()),
        Arc::new(effective_trading_day.finish()),
        Arc::new(kind.finish()),
        Arc::new(stance_type.finish()),
        Arc::new(topic_slot.finish()),
        Arc::new(assertion_role.finish()),
        Arc::new(view_role.finish()),
        Arc::new(metric_direction.finish()),
        Arc::new(price_implication.finish()),
        Arc::new(price_direction.finish()),
        Arc::new(price_level.finish()),
        Arc::new(conviction.finish()),
        Arc::new(view_score.finish()),
        Arc::new(driver_tags.finish()),
        Arc::new(strategy_action.finish()),
        Arc::new(entry_zone.finish()),
        Arc::new(stop_loss.finish()),
        Arc::new(target_zone.finish()),
        Arc::new(long_leg.finish()),
        Arc::new(short_leg.finish()),
        Arc::new(is_option_order.finish()),
        Arc::new(horizon_group.finish()),
        Arc::new(time_reference_role.finish()),
        Arc::new(time_granularity.finish()),
        Arc::new(horizon_text.finish()),
        Arc::new(horizon_start.finish()),
        Arc::new(horizon_end.finish()),
        Arc::new(condition_text.finish()),
        Arc::new(institution.finish()),
        Arc::new(attribution_kind.finish()),
        Arc::new(report_title.finish()),
        Arc::new(statement.finish()),
        Arc::new(quote.finish()),
        Arc::new(analyst_id.finish()),
        Arc::new(analyst_name.finish()),
        Arc::new(analyst_ids.finish()),
        Arc::new(analyst_cardinality.finish()),
        Arc::new(analyst_id_tier.finish()),
        Arc::new(analyst_credit_source.finish()),
        Arc::new(cited_source_name.finish()),
        Arc::new(analyst_id_inferred.finish()),
    ];

    RecordBatch::try_new(schema, columns).context("failed to build 49-column Arrow RecordBatch")
}

/// Atomically write one `(product_code, dt)` partition via `.tmp` + flush + `fs::rename`.
pub fn write_partition_atomic(
    staging_dir: &Path,
    product_code: &str,
    dt: &str,
    mut rows: Vec<ExportRow>,
) -> Result<PartitionEntry> {
    validate_partition_tokens(product_code, dt)?;
    sort_export_rows(&mut rows);

    let rel_path = format!("{VIEWS_REL_PREFIX}/product={product_code}/dt={dt}/part-000.parquet");
    let final_path = staging_dir.join(&rel_path);
    let part_dir = final_path
        .parent()
        .context("partition path missing parent dir")?;
    fs::create_dir_all(part_dir)
        .with_context(|| format!("failed to create partition dir {}", part_dir.display()))?;

    let tmp_path = part_dir.join("part-000.parquet.tmp");
    let batch = build_views_record_batch(&rows)?;
    let props = views_writer_properties()?;
    {
        let file = File::create(&tmp_path)
            .with_context(|| format!("failed to create temp parquet {}", tmp_path.display()))?;
        let mut writer = ArrowWriter::try_new(file, batch.schema(), Some(props))?;
        writer.write(&batch)?;
        let file = writer.into_inner()?;
        file.sync_all()?;
    }

    fs::rename(&tmp_path, &final_path).with_context(|| {
        format!(
            "failed to rename {} -> {}",
            tmp_path.display(),
            final_path.display()
        )
    })?;

    let (sha256, byte_size) = sha256_file(&final_path)?;
    Ok(PartitionEntry {
        product_code: product_code.to_owned(),
        dt: dt.to_owned(),
        rel_path,
        row_count: rows.len() as u64,
        byte_size,
        sha256,
    })
}

/// Group rows by `(product_code, dt)` and write all partitions in parallel via Rayon.
pub fn write_partitions_parallel(
    staging_dir: &Path,
    rows: Vec<ExportRow>,
    workers: Option<usize>,
) -> Result<Vec<PartitionEntry>> {
    let mut grouped: BTreeMap<(String, String), Vec<ExportRow>> = BTreeMap::new();
    for row in rows {
        grouped
            .entry((row.product_code.clone(), row.dt.clone()))
            .or_default()
            .push(row);
    }

    let items: Vec<((String, String), Vec<ExportRow>)> = grouped.into_iter().collect();

    let run = || -> Result<Vec<PartitionEntry>> {
        let mut results: Vec<PartitionEntry> = items
            .into_par_iter()
            .map(|((pcode, dt), part_rows)| {
                write_partition_atomic(staging_dir, &pcode, &dt, part_rows)
            })
            .collect::<Result<Vec<_>>>()?;
        results.sort_by(|a, b| {
            a.product_code
                .cmp(&b.product_code)
                .then_with(|| a.dt.cmp(&b.dt))
        });
        Ok(results)
    };

    if let Some(n) = workers.filter(|&w| w > 0) {
        let pool = rayon::ThreadPoolBuilder::new()
            .num_threads(n)
            .build()
            .context("failed to build rayon thread pool")?;
        pool.install(run)
    } else {
        run()
    }
}

/// Atomically write `_catalog/products.parquet` (sorted by `product_code ASC`).
pub fn write_catalog_parquet(staging_dir: &Path, catalog: &ProductCatalog) -> Result<CatalogEntry> {
    let mut entries = catalog.all_products_sorted();
    entries.sort_by(|a, b| a.code.cmp(&b.code));

    let n = entries.len();
    let mut product_code = StringBuilder::with_capacity(n, n * 8);
    let mut product_name = StringBuilder::with_capacity(n, n * 16);
    let mut sector = StringBuilder::with_capacity(n, n * 12);
    let mut exchange = StringBuilder::with_capacity(n, n * 8);
    let mut is_fallback_bucket = BooleanBuilder::with_capacity(n);

    for p in &entries {
        product_code.append_value(&p.code);
        product_name.append_value(&p.name);
        sector.append_value(&p.sector);
        exchange.append_option(p.exchange.as_deref());
        is_fallback_bucket.append_value(p.is_fallback_bucket());
    }

    let schema = products_catalog_schema();
    let batch = RecordBatch::try_new(
        schema,
        vec![
            Arc::new(product_code.finish()),
            Arc::new(product_name.finish()),
            Arc::new(sector.finish()),
            Arc::new(exchange.finish()),
            Arc::new(is_fallback_bucket.finish()),
        ],
    )?;

    let final_path = staging_dir.join(CATALOG_REL_PATH);
    let cat_dir = final_path.parent().context("catalog path missing parent")?;
    fs::create_dir_all(cat_dir)?;
    let tmp_path = cat_dir.join("products.parquet.tmp");

    let props = catalog_writer_properties()?;
    {
        let file = File::create(&tmp_path)?;
        let mut writer = ArrowWriter::try_new(file, batch.schema(), Some(props))?;
        writer.write(&batch)?;
        let file = writer.into_inner()?;
        file.sync_all()?;
    }
    fs::rename(&tmp_path, &final_path)?;

    let (sha256, byte_size) = sha256_file(&final_path)?;
    Ok(CatalogEntry {
        rel_path: CATALOG_REL_PATH.to_owned(),
        row_count: n as u64,
        byte_size,
        sha256,
    })
}

/// Atomically write `_catalog/analysts.parquet` (sorted by `analyst_id ASC`).
pub fn write_analysts_catalog_parquet(
    staging_dir: &Path,
    analysts: &AnalystRegistry,
) -> Result<CatalogEntry> {
    let entries = analysts.catalog_rows();
    let n = entries.len();

    let mut analyst_id = StringBuilder::with_capacity(n, n * 16);
    let mut canonical_name = StringBuilder::with_capacity(n, n * 12);
    let mut id_tier = StringBuilder::with_capacity(n, n * 16);
    let mut cert_z = StringBuilder::with_capacity(n, n * 10);
    let mut cert_f = StringBuilder::with_capacity(n, n * 10);
    let mut cert_s = StringBuilder::with_capacity(n, n * 14);
    let mut institutions = ListBuilder::new(StringBuilder::new()).with_field(Arc::new(Field::new(
        "element",
        DataType::Utf8,
        true,
    )));
    let mut first_seen_dt = StringBuilder::with_capacity(n, n * 10);
    let mut last_seen_dt = StringBuilder::with_capacity(n, n * 10);
    let mut report_count = Int64Builder::with_capacity(n);

    for row in entries {
        analyst_id.append_value(&row.analyst_id);
        canonical_name.append_value(&row.canonical_name);
        id_tier.append_value(&row.id_tier);
        cert_z.append_option(row.cert_z.as_deref());
        cert_f.append_option(row.cert_f.as_deref());
        cert_s.append_option(row.cert_s.as_deref());
        for inst in &row.institutions {
            institutions.values().append_value(inst);
        }
        institutions.append(true);
        first_seen_dt.append_option(row.first_seen_dt.as_deref());
        last_seen_dt.append_option(row.last_seen_dt.as_deref());
        report_count.append_value(row.report_count);
    }

    let schema = analysts_catalog_schema();
    let batch = RecordBatch::try_new(
        schema,
        vec![
            Arc::new(analyst_id.finish()),
            Arc::new(canonical_name.finish()),
            Arc::new(id_tier.finish()),
            Arc::new(cert_z.finish()),
            Arc::new(cert_f.finish()),
            Arc::new(cert_s.finish()),
            Arc::new(institutions.finish()),
            Arc::new(first_seen_dt.finish()),
            Arc::new(last_seen_dt.finish()),
            Arc::new(report_count.finish()),
        ],
    )?;

    let final_path = staging_dir.join(ANALYSTS_CATALOG_REL_PATH);
    let cat_dir = final_path
        .parent()
        .context("analysts catalog path missing parent")?;
    fs::create_dir_all(cat_dir)?;
    let tmp_path = cat_dir.join("analysts.parquet.tmp");

    let props = catalog_writer_properties()?;
    {
        let file = File::create(&tmp_path)?;
        let mut writer = ArrowWriter::try_new(file, batch.schema(), Some(props))?;
        writer.write(&batch)?;
        let file = writer.into_inner()?;
        file.sync_all()?;
    }
    fs::rename(&tmp_path, &final_path)?;

    let (sha256, byte_size) = sha256_file(&final_path)?;
    Ok(CatalogEntry {
        rel_path: ANALYSTS_CATALOG_REL_PATH.to_owned(),
        row_count: n as u64,
        byte_size,
        sha256,
    })
}
