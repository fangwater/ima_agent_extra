-- Preserve existing author credits and exclude pending tail-signed source annotations.
CREATE OR REPLACE VIEW ima_reports.digest_v2_analyst_credits AS
SELECT i.pdf_sha256,i.institution,i.analyst_name,i.analyst_cert,i.author_display,
       i.doc_report_date,i.pdf_created_at,i.source_available_at,
       r.products,r.views_total AS credited_views,false AS is_section
FROM ima_reports.digest_v2_latest_runs r JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
UNION ALL
SELECT i.pdf_sha256,i.institution,v.section_byline_v1->>'name',v.section_byline_v1->>'cert',
       concat_ws(' · ',i.institution,v.section_byline_v1->>'name'),
       i.doc_report_date,i.pdf_created_at,i.source_available_at,
       array_agg(DISTINCT v.target_product),count(*)::int,true
FROM ima_reports.digest_v2_views v JOIN ima_reports.digest_v2_latest_runs r USING(run_id)
JOIN ima_reports.digest_v2_report_identities i ON i.pdf_sha256=r.pdf_sha256
WHERE v.section_byline_v1 IS NOT NULL AND i.analyst_name IS NULL
AND (COALESCE(v.section_byline_v1->>'version','') <> 'tail-signed-product-section-v1'
     OR v.review_status IN ('verified','code_validated'))
GROUP BY i.pdf_sha256,v.section_byline_v1->>'name',v.section_byline_v1->>'cert';
