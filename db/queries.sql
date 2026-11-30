-- Reports about copper at SHFE in a date range.
SELECT title, report_date, file_path, confidence
FROM ima_reports.catalog
WHERE exchanges @> ARRAY['上海期货交易所']
  AND products @> ARRAY['铜']
  AND report_date BETWEEN DATE '2026-11-01' AND DATE '2026-11-10'
ORDER BY report_date DESC, title;

-- Candidates with deleted originals remain visible in the database.
SELECT title, report_date FROM ima_reports.catalog WHERE source_deleted ORDER BY report_date DESC;

-- Totals by local exchange category, without double-counting multi-exchange reports.
SELECT exchange_folder, count(*) AS candidates, count(sha256) AS downloaded,
       count(*) FILTER (WHERE cloud_verified IS TRUE) AS cloud_verified
FROM ima_reports.catalog GROUP BY exchange_folder ORDER BY exchange_folder;
