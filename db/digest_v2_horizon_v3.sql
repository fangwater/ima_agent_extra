-- Analytical horizon v3. Preserve v1 and all raw/review fields.
CREATE OR REPLACE FUNCTION ima_reports.digest_v2_horizon_v3(v ima_reports.digest_v2_views)
RETURNS jsonb LANGUAGE plpgsql IMMUTABLE PARALLEL SAFE AS $$
DECLARE
    result jsonb := ima_reports.digest_v2_horizon_v1(v);
    q text;
    s text;
    source_text text;
    product text := nullif(v.target_product,'');
    marker text;
BEGIN
    IF v.review_status NOT IN ('verified','code_validated')
       OR v.evidence->>'page_number' IS DISTINCT FROM v.page_number::text
       OR v.quote IS NULL OR v.statement IS NULL THEN
        RETURN result;
    END IF;
    q := regexp_replace(v.quote,'[[:space:]]','','g');
    s := regexp_replace(v.statement,'[[:space:]]','','g');
    source_text := regexp_replace(coalesce(v.evidence->>'matched_text',''),'[[:space:]]','','g');
    IF length(q)<8 OR strpos(source_text,q)=0 THEN
        RETURN result;
    END IF;

    -- An observed change during the current week is lookback, even in a weekly
    -- report. Do not convert a comparison with last week or a future plan.
    IF result->>'time_reference_role'='unspecified'
       AND v.stance_type='fundamental_driver'
       AND v.topic_slot IN ('inventory','supply','demand','cost_profit','basis_spread')
       AND q ~ '^[◆●•]*本周' AND strpos(s,'本周')>0
       AND (v.horizon_text IS NULL OR v.horizon_text='' OR v.horizon_text='本周')
       AND q !~ '(上周|下周|短期|中期|长期|昨日|明日|本周[一二三四五六日天初末底])'
       AND s !~ '(上周|下周|短期|中期|长期|昨日|明日)'
       AND q !~ '(预计|预估|预期|有望|或将|或有|或呈|或维持|或继续|或小幅|可能|将会|计划|建议|关注|后期|未来|后续|如果|若|一旦|待兑现)'
       AND s !~ '(预计|预估|预期|有望|或将|或有|或呈|或维持|或继续|或小幅|可能|将会|计划|建议|关注|后期|未来|后续|如果|若|一旦|待兑现)'
       AND q ~ '(已|环比|同比|较上|比上|出现|继续|延续|累计|实际|截至|下行|回落|上涨|下跌|增加|减少|下降|上升|去库|累库|走强|走弱)'
       AND s ~ '(已|环比|同比|较上|比上|出现|继续|延续|累计|实际|截至|下行|回落|上涨|下跌|增加|减少|下降|上升|去库|累库|走强|走弱)' THEN
        RETURN result || jsonb_build_object('horizon_group','unspecified',
            'time_reference_role','lookback','time_reference_text','本周',
            'time_granularity','week');
    END IF;

    -- Direct product-price outlooks can differ from the author's short quote
    -- only by harmless connective wording (e.g. “以震荡为主”).
    IF result->>'horizon_group'='unspecified' AND product IS NOT NULL
       AND v.stance_type='price_outlook' AND v.assertion_role='forecast_or_view'
       AND v.attribution_kind='author'
       AND q !~ '(上周|下周|中期|长期|昨日|明日|此前|曾|回顾|本周[一二三四五六日天初末底])'
       AND s !~ '(上周|下周|中期|长期|昨日|明日|此前|曾|回顾)'
       AND q ~ '(震荡|偏强|偏弱|上涨|下跌|上行|下行|承压|走强|走弱|回落|反弹)'
       AND strpos(s,product)>0 THEN
        IF left(q,2)='短期' AND strpos(s,'短期')>0
           AND (v.horizon_text IS NULL OR v.horizon_text='' OR v.horizon_text='短期')
           AND (strpos(q,'短期'||product||'价')=1
                OR strpos(q,'短期'||product||'价格')=1
                OR strpos(q,'短期'||product||'期价')=1
                OR strpos(q,'短期'||product||'期货价格')=1) THEN
            marker := '短期';
        ELSIF left(q,4)='预计本周' AND strpos(s,'本周')>0
           AND (v.horizon_text IS NULL OR v.horizon_text='' OR v.horizon_text='本周')
           AND (strpos(q,'预计本周'||product||'价')=1
                OR strpos(q,'预计本周'||product||'价格')=1
                OR strpos(q,'预计本周'||product||'期价')=1
                OR strpos(q,'预计本周'||product||'期货价格')=1) THEN
            marker := '本周';
        END IF;
        IF marker IS NOT NULL THEN
            RETURN result || jsonb_build_object('horizon_group','short_term',
                'time_reference_role','outlook','time_reference_text',marker,
                'time_granularity',CASE WHEN marker='本周' THEN 'week' ELSE 'unspecified' END);
        END IF;
    END IF;
    RETURN result;
END $$;

-- Run outside a transaction. The old v1 index remains available until readback.
CREATE INDEX CONCURRENTLY IF NOT EXISTS digest_v2_views_horizon_v3_gin
    ON ima_reports.digest_v2_views USING gin
    (ima_reports.digest_v2_horizon_v3(digest_v2_views.*) jsonb_path_ops);

CREATE OR REPLACE VIEW ima_reports.digest_v2_view_horizons AS
SELECT v.*, ima_reports.digest_v2_horizon_v3(v) AS horizon_info
FROM ima_reports.digest_v2_views v;
