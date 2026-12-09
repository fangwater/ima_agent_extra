-- Source-date-bound day outlooks. The caller supplies a verified document date.
-- Keep v3 immutable and its expression index for the unmodified branch.
CREATE OR REPLACE FUNCTION ima_reports.digest_v2_horizon_v4(
    v ima_reports.digest_v2_views, source_date date)
RETURNS jsonb LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
    result jsonb := ima_reports.digest_v2_horizon_v3(v);
    q text;
    s text;
    evidence_text text;
    source_horizon text;
    date_match text[];
    candidate_date date;
    offset_days integer;
    reference text;
    year_text text;
    lead_text text;
    full_date_prefix text;
    target_pos integer;
    contract_pos integer;
BEGIN
    IF source_date IS NULL OR result->>'time_reference_role'<>'unspecified'
       OR v.horizon_bucket<>'daily'
       OR v.review_status NOT IN ('verified','code_validated')
       OR v.stance_type<>'price_outlook'
       OR v.assertion_role<>'forecast_or_view'
       OR v.attribution_kind<>'author'
       OR coalesce(v.condition_text,'')<>''
       OR coalesce(v.target_product,'')=''
       OR v.evidence->>'page_number' IS DISTINCT FROM v.page_number::text THEN
        RETURN result;
    END IF;
    q := regexp_replace(coalesce(v.quote,''),'[[:space:]]','','g');
    s := regexp_replace(coalesce(v.statement,''),'[[:space:]]','','g');
    source_horizon := regexp_replace(coalesce(v.horizon_text,''),'[[:space:]]','','g');
    evidence_text := regexp_replace(coalesce(v.evidence->>'matched_text',''),'[[:space:]]','','g');
    IF length(q)<12 OR strpos(evidence_text,q)=0
       OR q ~ '(若|如果|一旦|反之)' OR s ~ '(若|如果|一旦|反之)'
       OR (strpos(q,v.target_product)=0 AND
           (coalesce(v.contract,'')='' OR strpos(q,v.contract)=0))
       OR (strpos(s,v.target_product)=0 AND
           (coalesce(v.contract,'')='' OR strpos(s,v.contract)=0)) THEN
        RETURN result;
    END IF;

    -- Exact dated forecast. The stated day must be the document day or at most
    -- three days ahead, so a prior-day recap or a distant dated contract target
    -- cannot become a short-term outlook.
    date_match := regexp_match(q,'^(?:预期|预计)[，,]?((?:20[0-9]{2}年)?[0-9]{1,2}月[0-9]{1,2}日)');
    IF date_match IS NOT NULL AND strpos(s,date_match[1])>0
       AND (source_horizon='' OR source_horizon=date_match[1])
       AND q ~ '(大概率|预计|预期|将|维持|延续)' THEN
        full_date_prefix := substring(q from '^(?:预期|预计)[，,]?(?:20[0-9]{2}年)?[0-9]{1,2}月[0-9]{1,2}日');
        lead_text := regexp_replace(substr(q,length(full_date_prefix)+1),'^[，,：:]+','');
        target_pos := strpos(left(lead_text,12),v.target_product);
        contract_pos := CASE WHEN coalesce(v.contract,'')<>''
                             THEN strpos(left(lead_text,12),v.contract) ELSE 0 END;
        IF NOT ((target_pos>0 AND left(lead_text,target_pos-1) !~ '[，,。；;]|预计|预期')
                OR (contract_pos>0 AND left(lead_text,contract_pos-1) !~ '[，,。；;]|预计|预期')) THEN
            RETURN result;
        END IF;
        year_text := substring(date_match[1] from '^(20[0-9]{2})年');
        FOR offset_days IN 0..3 LOOP
            candidate_date := source_date + offset_days;
            IF (year_text IS NULL OR year_text::integer=extract(year from candidate_date)::integer)
               AND substring(date_match[1] from '([0-9]{1,2})月')::integer
                   = extract(month from candidate_date)::integer
               AND substring(date_match[1] from '月([0-9]{1,2})日')::integer
                   = extract(day from candidate_date)::integer THEN
                reference := date_match[1];
                EXIT;
            END IF;
        END LOOP;
    END IF;

    -- A first-day listing forecast has a one-day target, unlike publication
    -- frequency. Require the first-day phrase in both source and extracted claim.
    IF reference IS NULL AND source_horizon='首日'
       AND strpos(q,'首日')>0 AND strpos(s,'首日')>0
       AND q ~ '(预计|预期|可能|大概率|将)' AND q !~ '(此前|回顾|当时|曾|已于)' THEN
        IF strpos(left(q,32),v.target_product)>0
           OR (coalesce(v.contract,'')<>'' AND strpos(left(q,32),v.contract)>0) THEN
            reference := '首日';
        END IF;
    END IF;
    IF reference IS NULL THEN
        RETURN result;
    END IF;
    RETURN result || jsonb_build_object('horizon_group','short_term',
        'time_reference_role','outlook','time_reference_text',reference,
        'time_granularity','day');
END $$;

CREATE TABLE IF NOT EXISTS ima_reports.digest_v2_horizon_v4_overrides (
    run_id text NOT NULL,
    item_id text NOT NULL,
    pdf_sha256 text NOT NULL,
    source_date date NOT NULL,
    source_date_basis text NOT NULL,
    source_date_evidence jsonb NOT NULL,
    source_pdf_sha256 text NOT NULL,
    evidence_sha256 text NOT NULL,
    rule_version text NOT NULL DEFAULT 'digest-v2-horizon-v4',
    horizon_info jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id,item_id),
    FOREIGN KEY (run_id,item_id) REFERENCES ima_reports.digest_v2_views(run_id,item_id) ON DELETE CASCADE,
    CHECK (pdf_sha256=source_pdf_sha256),
    CHECK (source_date_basis='pdf_first_page_header'),
    CHECK (horizon_info->>'time_reference_role'='outlook'),
    CHECK (horizon_info->>'time_granularity'='day')
);

CREATE INDEX IF NOT EXISTS digest_v2_horizon_v4_override_json_gin
    ON ima_reports.digest_v2_horizon_v4_overrides USING gin(horizon_info jsonb_path_ops);
CREATE INDEX IF NOT EXISTS digest_v2_horizon_v4_override_sha_idx
    ON ima_reports.digest_v2_horizon_v4_overrides(pdf_sha256);

-- Do not switch the active query view until the sparse backfill and index
-- readback have passed. The final view DDL is deliberately separate below.
