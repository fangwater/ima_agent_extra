-- Additive analysis schema. Existing catalog tables and PDF bytes are untouched.
CREATE TABLE IF NOT EXISTS ima_reports.analysis_schema_versions (
    version integer PRIMARY KEY, installed_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_runs (
    id uuid PRIMARY KEY,
    sha256 text NOT NULL REFERENCES ima_reports.files(sha256),
    fingerprint text NOT NULL CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    parser_version text NOT NULL,
    status text NOT NULL CHECK (status IN ('partial','complete','failed')),
    provenance jsonb NOT NULL DEFAULT '{}',
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (sha256,fingerprint)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_pages (
    run_id uuid NOT NULL REFERENCES ima_reports.analysis_runs(id),
    page_number integer NOT NULL CHECK (page_number > 0),
    width numeric NOT NULL CHECK (width > 0),
    height numeric NOT NULL CHECK (height > 0),
    text_body text NOT NULL,
    text_sha256 text NOT NULL CHECK (text_sha256 ~ '^[0-9a-f]{64}$'),
    assets jsonb NOT NULL DEFAULT '{}',
    layout jsonb NOT NULL DEFAULT '{}',
    status text NOT NULL,
    PRIMARY KEY (run_id,page_number)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_evidence (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL,
    external_id text NOT NULL,
    page_number integer NOT NULL,
    quote text,
    bbox jsonb,
    method text NOT NULL,
    details jsonb NOT NULL DEFAULT '{}',
    UNIQUE (run_id,external_id),
    UNIQUE (id,run_id),
    FOREIGN KEY (run_id,page_number) REFERENCES ima_reports.analysis_pages(run_id,page_number),
    CHECK ((quote IS NOT NULL AND length(quote) > 0) OR bbox IS NOT NULL),
    CHECK (bbox IS NULL OR (jsonb_typeof(bbox)='array' AND jsonb_array_length(bbox)=4))
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_claims (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES ima_reports.analysis_runs(id),
    external_id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('observation','estimate','forecast','viewpoint','event','derived_inference')),
    status text NOT NULL CHECK (status IN ('candidate','review_required','verified','rejected')),
    statement text NOT NULL,
    payload jsonb NOT NULL,
    UNIQUE (run_id,external_id), UNIQUE (id,run_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_claim_evidence (
    claim_id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    run_id uuid NOT NULL,
    PRIMARY KEY (claim_id,evidence_id),
    FOREIGN KEY (claim_id,run_id) REFERENCES ima_reports.analysis_claims(id,run_id),
    FOREIGN KEY (evidence_id,run_id) REFERENCES ima_reports.analysis_evidence(id,run_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_summaries (
    run_id uuid PRIMARY KEY REFERENCES ima_reports.analysis_runs(id),
    payload jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_report_charts (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES ima_reports.analysis_runs(id),
    external_id text NOT NULL,
    page_number integer NOT NULL,
    title text NOT NULL DEFAULT '',
    payload jsonb NOT NULL,
    UNIQUE (run_id,external_id),
    FOREIGN KEY (run_id,page_number) REFERENCES ima_reports.analysis_pages(run_id,page_number)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_metrics (
    code text PRIMARY KEY CHECK (code <> ''),
    name text NOT NULL,
    definition text NOT NULL CHECK (definition <> ''),
    standard_unit text NOT NULL CHECK (standard_unit <> ''),
    metadata jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_series (
    id uuid PRIMARY KEY,
    fingerprint text NOT NULL UNIQUE CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    metric_code text NOT NULL REFERENCES ima_reports.analysis_metrics(code),
    unit text NOT NULL CHECK (unit <> ''),
    dimensions jsonb NOT NULL,
    source jsonb NOT NULL,
    standardization_level text NOT NULL DEFAULT 'source_scoped'
        CHECK (standardization_level IN ('source_scoped','fully_standardized')),
    comparability text NOT NULL DEFAULT 'unverified' CHECK (comparability IN ('unverified','verified')),
    created_at timestamptz NOT NULL DEFAULT now(),
    CHECK (dimensions ?& ARRAY['subject','region','grade','scope','frequency','method']),
    CHECK (source ?& ARRAY['publisher','dataset'])
);
ALTER TABLE ima_reports.analysis_series ADD COLUMN IF NOT EXISTS standardization_level text
    NOT NULL DEFAULT 'source_scoped' CHECK (standardization_level IN ('source_scoped','fully_standardized'));
ALTER TABLE ima_reports.analysis_series ADD COLUMN IF NOT EXISTS comparability text
    NOT NULL DEFAULT 'unverified' CHECK (comparability IN ('unverified','verified'));
CREATE TABLE IF NOT EXISTS ima_reports.analysis_observation_slots (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    series_id uuid NOT NULL REFERENCES ima_reports.analysis_series(id),
    period_start date NOT NULL,
    period_end date NOT NULL,
    kind text NOT NULL CHECK (kind IN ('observation','estimate','forecast')),
    context jsonb NOT NULL DEFAULT '{}',
    selected_version_id bigint,
    manual_locked boolean NOT NULL DEFAULT false,
    CHECK (period_end >= period_start),
    UNIQUE (series_id,period_start,period_end,kind,context)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_observation_versions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slot_id bigint NOT NULL REFERENCES ima_reports.analysis_observation_slots(id),
    version integer NOT NULL CHECK (version > 0),
    value numeric NOT NULL,
    raw_value text NOT NULL,
    raw_unit text NOT NULL,
    quality_kind text NOT NULL CHECK (quality_kind IN ('source_exact','digitized_estimate','manual_judgment')),
    origin text NOT NULL CHECK (origin IN ('report','manual','source')),
    provenance jsonb NOT NULL,
    source_available_at timestamptz,
    known_at timestamptz NOT NULL DEFAULT now(),
    supersedes_id bigint REFERENCES ima_reports.analysis_observation_versions(id),
    UNIQUE (slot_id,version),
    UNIQUE (slot_id,value,quality_kind),
    UNIQUE (id,slot_id)
);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='analysis_slot_selection_fk'
                   AND conrelid='ima_reports.analysis_observation_slots'::regclass) THEN
        ALTER TABLE ima_reports.analysis_observation_slots ADD CONSTRAINT analysis_slot_selection_fk
        FOREIGN KEY (selected_version_id,id)
        REFERENCES ima_reports.analysis_observation_versions(id,slot_id);
    END IF;
END $$;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='analysis_version_supersedes_slot_fk'
                   AND conrelid='ima_reports.analysis_observation_versions'::regclass) THEN
        ALTER TABLE ima_reports.analysis_observation_versions ADD CONSTRAINT analysis_version_supersedes_slot_fk
        FOREIGN KEY (supersedes_id,slot_id)
        REFERENCES ima_reports.analysis_observation_versions(id,slot_id);
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS ima_reports.analysis_observation_citations (
    observation_id bigint NOT NULL REFERENCES ima_reports.analysis_observation_versions(id),
    evidence_id uuid NOT NULL REFERENCES ima_reports.analysis_evidence(id),
    claim_id uuid REFERENCES ima_reports.analysis_claims(id),
    established_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (observation_id,evidence_id)
);
-- Old associations conservatively become known at this migration, rather than
-- inventing an earlier citation time from the much older document run time.
ALTER TABLE ima_reports.analysis_observation_citations ADD COLUMN IF NOT EXISTS
    established_at timestamptz NOT NULL DEFAULT now();
CREATE TABLE IF NOT EXISTS ima_reports.analysis_claim_series_mappings (
    id uuid PRIMARY KEY,
    run_id uuid NOT NULL REFERENCES ima_reports.analysis_runs(id),
    claim_id uuid NOT NULL,
    candidate_id text NOT NULL,
    series_id uuid NOT NULL REFERENCES ima_reports.analysis_series(id),
    identity jsonb NOT NULL,
    actor text NOT NULL CHECK (actor <> ''),
    reason text NOT NULL CHECK (reason <> ''),
    evidence_ids jsonb NOT NULL,
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (claim_id,run_id) REFERENCES ima_reports.analysis_claims(id,run_id),
    UNIQUE (claim_id,candidate_id,series_id)
);
-- Values are deduplicated, but every distinct publication/receipt is retained.
-- In particular A -> B -> A must retain the second publication of A.
CREATE TABLE IF NOT EXISTS ima_reports.analysis_observation_events (
    fingerprint text PRIMARY KEY CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    observation_id bigint NOT NULL REFERENCES ima_reports.analysis_observation_versions(id),
    event_type text NOT NULL CHECK (event_type IN ('first_receipt','additional_citation','revision_receipt','manual_correction')),
    source_available_at timestamptz,
    known_at timestamptz NOT NULL DEFAULT now(),
    provenance jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_reviews (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity_type text NOT NULL,
    entity_id text NOT NULL,
    action text NOT NULL,
    actor text NOT NULL CHECK (actor <> ''),
    reason text NOT NULL CHECK (reason <> ''),
    payload jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_conflicts (
    slot_id bigint NOT NULL REFERENCES ima_reports.analysis_observation_slots(id),
    observation_id bigint NOT NULL REFERENCES ima_reports.analysis_observation_versions(id),
    status text NOT NULL DEFAULT 'unresolved' CHECK (status IN ('unresolved','manual_selected','revision')),
    reason text NOT NULL,
    PRIMARY KEY (slot_id,observation_id),
    CONSTRAINT analysis_conflict_slot_fk FOREIGN KEY (observation_id,slot_id)
        REFERENCES ima_reports.analysis_observation_versions(id,slot_id)
);
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname='analysis_conflict_slot_fk'
                   AND conrelid='ima_reports.analysis_conflicts'::regclass) THEN
        ALTER TABLE ima_reports.analysis_conflicts ADD CONSTRAINT analysis_conflict_slot_fk
        FOREIGN KEY (observation_id,slot_id)
        REFERENCES ima_reports.analysis_observation_versions(id,slot_id);
    END IF;
END $$;
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_templates (
    code text NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    title text NOT NULL,
    config jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (code,version)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_bindings (
    chart_code text NOT NULL,
    chart_version integer NOT NULL,
    series_id uuid NOT NULL REFERENCES ima_reports.analysis_series(id),
    panel text NOT NULL DEFAULT 'main',
    axis text NOT NULL CHECK (axis IN ('left','right')),
    label text NOT NULL,
    PRIMARY KEY (chart_code,chart_version,series_id),
    FOREIGN KEY (chart_code,chart_version) REFERENCES ima_reports.analysis_chart_templates(code,version)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_matches (
    report_chart_id uuid NOT NULL REFERENCES ima_reports.analysis_report_charts(id),
    chart_code text NOT NULL,
    chart_version integer NOT NULL,
    status text NOT NULL CHECK (status IN ('candidate','verified','rejected')),
    rationale text NOT NULL,
    PRIMARY KEY (report_chart_id,chart_code,chart_version),
    FOREIGN KEY (chart_code,chart_version) REFERENCES ima_reports.analysis_chart_templates(code,version)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_chart_renders (
    id uuid PRIMARY KEY,
    chart_code text NOT NULL,
    chart_version integer NOT NULL,
    snapshot jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (chart_code,chart_version) REFERENCES ima_reports.analysis_chart_templates(code,version)
);
CREATE INDEX IF NOT EXISTS analysis_runs_sha_idx ON ima_reports.analysis_runs(sha256);
CREATE INDEX IF NOT EXISTS analysis_observation_known_idx ON ima_reports.analysis_observation_versions(known_at);
INSERT INTO ima_reports.analysis_schema_versions(version) VALUES (1) ON CONFLICT DO NOTHING;
