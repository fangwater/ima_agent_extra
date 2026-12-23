use std::sync::Arc;

use arrow_schema::{DataType, Field, Schema};

pub const DATASET_NAME: &str = "cn-futures-views-extra";
pub const SCHEMA_NAME: &str = "subjective_views";
pub const VIEWS_REL_PREFIX: &str = "subjective_views";
pub const CATALOG_REL_PATH: &str = "_catalog/products.parquet";
pub const ANALYSTS_CATALOG_REL_PATH: &str = "_catalog/analysts.parquet";
pub const MANIFEST_REL_PATH: &str = "_manifest.json";

/// High-cardinality free-text columns where Parquet dictionary encoding is disabled.
pub const NO_DICT_COLUMNS: &[&str] = &["statement", "quote", "report_title"];

/// Maximum row group size for Parquet output (128K rows).
pub const MAX_ROW_GROUP_SIZE: usize = 131_072;

/// Exact 49-column Arrow schema for `subjective_views` matching
/// `docs/subjective_views_parquet_design.md` and `frontend-v2/public/parquet-spec/preview.json`.
pub fn subjective_views_schema() -> Arc<Schema> {
    let element_field = Arc::new(Field::new("element", DataType::Utf8, true));
    let analyst_id_elem = Arc::new(Field::new("element", DataType::Utf8, true));

    Arc::new(Schema::new(vec![
        // 1. commodity (8)
        Field::new("product_code", DataType::Utf8, false),
        Field::new("product_name", DataType::Utf8, false),
        Field::new("sector", DataType::Utf8, false),
        Field::new("exchange", DataType::Utf8, true),
        Field::new("subject", DataType::Utf8, false),
        Field::new("contract", DataType::Utf8, true),
        Field::new("product_routing_kind", DataType::Utf8, false),
        Field::new("subject_chain_node", DataType::Utf8, true),
        // 2. time_pit (2)
        Field::new("dt", DataType::Utf8, false),
        Field::new("effective_trading_day", DataType::Date32, true),
        // 3. stance (12)
        Field::new("kind", DataType::Utf8, false),
        Field::new("stance_type", DataType::Utf8, false),
        Field::new("topic_slot", DataType::Utf8, false),
        Field::new("assertion_role", DataType::Utf8, false),
        Field::new("view_role", DataType::Utf8, false),
        Field::new("metric_direction", DataType::Utf8, false),
        Field::new("price_implication", DataType::Utf8, false),
        Field::new("price_direction", DataType::Utf8, true),
        Field::new("price_level", DataType::Utf8, false),
        Field::new("conviction", DataType::Utf8, false),
        Field::new("view_score", DataType::Float32, true),
        Field::new("driver_tags", DataType::List(element_field), false),
        // 4. strategy (7)
        Field::new("strategy_action", DataType::Utf8, false),
        Field::new("entry_zone", DataType::Utf8, true),
        Field::new("stop_loss", DataType::Utf8, true),
        Field::new("target_zone", DataType::Utf8, true),
        Field::new("long_leg", DataType::Utf8, true),
        Field::new("short_leg", DataType::Utf8, true),
        Field::new("is_option_order", DataType::Boolean, false),
        // 5. horizon (7)
        Field::new("horizon_group", DataType::Utf8, false),
        Field::new("time_reference_role", DataType::Utf8, false),
        Field::new("time_granularity", DataType::Utf8, false),
        Field::new("horizon_text", DataType::Utf8, true),
        Field::new("horizon_start", DataType::Date32, true),
        Field::new("horizon_end", DataType::Date32, true),
        Field::new("condition_text", DataType::Utf8, true),
        // 6. attribution (3 original)
        Field::new("institution", DataType::Utf8, true),
        Field::new("attribution_kind", DataType::Utf8, false),
        Field::new("report_title", DataType::Utf8, true),
        // 7. evidence (2)
        Field::new("statement", DataType::Utf8, false),
        Field::new("quote", DataType::Utf8, false),
        // 8. append-only nullable analyst & third-party attribution columns (7)
        Field::new("analyst_id", DataType::Utf8, true),
        Field::new("analyst_name", DataType::Utf8, true),
        Field::new("analyst_ids", DataType::List(analyst_id_elem), true),
        Field::new("analyst_cardinality", DataType::Int16, true),
        Field::new("analyst_id_tier", DataType::Utf8, true),
        Field::new("analyst_credit_source", DataType::Utf8, true),
        Field::new("cited_source_name", DataType::Utf8, true),
        // 9. inferred author of a team-signed report; never mixed into `analyst_id`
        Field::new("analyst_id_inferred", DataType::Utf8, true),
    ]))
}

/// Arrow schema for `_catalog/products.parquet`.
pub fn products_catalog_schema() -> Arc<Schema> {
    Arc::new(Schema::new(vec![
        Field::new("product_code", DataType::Utf8, false),
        Field::new("product_name", DataType::Utf8, false),
        Field::new("sector", DataType::Utf8, false),
        Field::new("exchange", DataType::Utf8, true),
        Field::new("is_fallback_bucket", DataType::Boolean, false),
    ]))
}

/// Arrow schema for `_catalog/analysts.parquet`.
pub fn analysts_catalog_schema() -> Arc<Schema> {
    let inst_elem = Arc::new(Field::new("element", DataType::Utf8, true));
    Arc::new(Schema::new(vec![
        Field::new("analyst_id", DataType::Utf8, false),
        Field::new("canonical_name", DataType::Utf8, false),
        Field::new("id_tier", DataType::Utf8, false),
        Field::new("cert_z", DataType::Utf8, true),
        Field::new("cert_f", DataType::Utf8, true),
        Field::new("cert_s", DataType::Utf8, true),
        Field::new("institutions", DataType::List(inst_elem), false),
        Field::new("first_seen_dt", DataType::Utf8, true),
        Field::new("last_seen_dt", DataType::Utf8, true),
        Field::new("report_count", DataType::Int64, false),
    ]))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn schema_has_exact_49_columns_in_append_only_order() {
        let schema = subjective_views_schema();
        assert_eq!(schema.fields().len(), 49);
        let names: Vec<&str> = schema.fields().iter().map(|f| f.name().as_str()).collect();
        assert_eq!(
            names,
            vec![
                "product_code",
                "product_name",
                "sector",
                "exchange",
                "subject",
                "contract",
                "product_routing_kind",
                "subject_chain_node",
                "dt",
                "effective_trading_day",
                "kind",
                "stance_type",
                "topic_slot",
                "assertion_role",
                "view_role",
                "metric_direction",
                "price_implication",
                "price_direction",
                "price_level",
                "conviction",
                "view_score",
                "driver_tags",
                "strategy_action",
                "entry_zone",
                "stop_loss",
                "target_zone",
                "long_leg",
                "short_leg",
                "is_option_order",
                "horizon_group",
                "time_reference_role",
                "time_granularity",
                "horizon_text",
                "horizon_start",
                "horizon_end",
                "condition_text",
                "institution",
                "attribution_kind",
                "report_title",
                "statement",
                "quote",
                "analyst_id",
                "analyst_name",
                "analyst_ids",
                "analyst_cardinality",
                "analyst_id_tier",
                "analyst_credit_source",
                "cited_source_name",
                "analyst_id_inferred",
            ]
        );
        // Every appended column (indices 41..49) must be nullable for v1 backwards compatibility.
        for f in &schema.fields()[41..] {
            assert!(
                f.is_nullable(),
                "appended v1 column {} must be nullable",
                f.name()
            );
        }
        let dt_field = schema.field_with_name("driver_tags").unwrap();
        assert!(!dt_field.is_nullable());
        match dt_field.data_type() {
            DataType::List(inner) => {
                assert_eq!(inner.name(), "element");
                assert_eq!(inner.data_type(), &DataType::Utf8);
                assert!(inner.is_nullable());
            }
            other => panic!("expected List, got {other:?}"),
        }
        let aids_field = schema.field_with_name("analyst_ids").unwrap();
        assert!(aids_field.is_nullable());
        match aids_field.data_type() {
            DataType::List(inner) => {
                assert_eq!(inner.name(), "element");
                assert_eq!(inner.data_type(), &DataType::Utf8);
                assert!(inner.is_nullable());
            }
            other => panic!("expected List, got {other:?}"),
        }
    }

    #[test]
    fn catalog_schemas_have_expected_columns() {
        let schema = products_catalog_schema();
        assert_eq!(schema.fields().len(), 5);
        assert_eq!(schema.field(0).name(), "product_code");
        assert_eq!(schema.field(4).name(), "is_fallback_bucket");
        assert_eq!(schema.field(4).data_type(), &DataType::Boolean);

        let a_schema = analysts_catalog_schema();
        assert_eq!(a_schema.fields().len(), 10);
        assert_eq!(a_schema.field(0).name(), "analyst_id");
        assert_eq!(a_schema.field(9).name(), "report_count");
        assert_eq!(a_schema.field(9).data_type(), &DataType::Int64);
    }
}
