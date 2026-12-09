-- Pilot only: source-date-bound day outlooks. This does not replace the active
-- v3 view or its GIN index. The caller supplies a verified document as-of date.
CREATE OR REPLACE FUNCTION ima_reports.digest_v2_horizon_v4_pilot(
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
        reference := '首日';
    END IF;
    IF reference IS NULL THEN
        RETURN result;
    END IF;
    RETURN result || jsonb_build_object('horizon_group','short_term',
        'time_reference_role','outlook','time_reference_text',reference,
        'time_granularity','day');
END $$;
