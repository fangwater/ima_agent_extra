-- Sparse override join keeps ordinary report/item filters on the base table.
-- Horizon-filtered library queries need a separate indexed route.
CREATE OR REPLACE VIEW ima_reports.digest_v2_view_horizons AS
SELECT v.*, coalesce(o.horizon_info, ima_reports.digest_v2_horizon_v3(v)) AS horizon_info
FROM ima_reports.digest_v2_views v
LEFT JOIN LATERAL (
    SELECT o.horizon_info
    FROM ima_reports.digest_v2_horizon_v4_overrides o
    WHERE o.run_id=v.run_id AND o.item_id=v.item_id
    LIMIT 1
) o ON true;
