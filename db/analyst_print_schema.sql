-- Additive evidence printed in source PDFs. Dropping these tables restores the previous
-- attribution; no extraction, review or identity row is modified by them.
CREATE TABLE IF NOT EXISTS ima_reports.analyst_print_evidence (
    pdf_sha256 text NOT NULL REFERENCES ima_reports.files(sha256) ON DELETE CASCADE,
    run_id     text NOT NULL DEFAULT '',
    item_id    text NOT NULL DEFAULT '',          -- '' = report-level roster
    method     text NOT NULL CHECK (method IN ('roster','section','duty')),
    status     text NOT NULL CHECK (status IN ('complete','team')),
    people     jsonb NOT NULL DEFAULT '[]'::jsonb, -- [{"name":..., "codes":[...]}], printed order
    version    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (pdf_sha256, run_id, item_id),
    CHECK ((method = 'roster') = (item_id = '')),
    CHECK ((status = 'complete') = (jsonb_array_length(people) BETWEEN 1 AND 5))
);
CREATE INDEX IF NOT EXISTS analyst_print_evidence_view_idx
    ON ima_reports.analyst_print_evidence (run_id, item_id) WHERE item_id <> '';
CREATE TABLE IF NOT EXISTS ima_reports.analyst_print_credentials (
    code        text NOT NULL,
    name        text NOT NULL,
    institution text NOT NULL,
    documents   integer NOT NULL CHECK (documents > 0),
    replaces    text,                              -- owner previously inferred by a legacy parser
    version     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (code, institution)
);

-- One person printed with several credentials (reprinted, renewed or copied signature templates).
CREATE TABLE IF NOT EXISTS ima_reports.analyst_print_aliases (
    institution text NOT NULL,
    name        text NOT NULL,
    code        text NOT NULL,
    canonical   text NOT NULL CHECK (canonical <> code),  -- the person's own, earliest credential
    proof       text NOT NULL CHECK (proof IN ('colleague','contact','product')),
    reports     integer NOT NULL,
    version     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (institution, name, code)
);

-- The credential each published analyst ID was first built from. Rows are only ever added.
CREATE TABLE IF NOT EXISTS ima_reports.analyst_published_codes (
    institution text NOT NULL,
    name        text NOT NULL,
    code        text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (institution, name)
);

-- Inferred authors of team-signed reports. Kept apart from printed evidence on purpose.
CREATE TABLE IF NOT EXISTS ima_reports.analyst_team_inference (
    pdf_sha256 text NOT NULL REFERENCES ima_reports.files(sha256) ON DELETE CASCADE,
    run_id     text NOT NULL,
    item_id    text NOT NULL,
    people     jsonb NOT NULL CHECK (jsonb_array_length(people) = 1),
    support    integer NOT NULL CHECK (support >= 10),  -- solo printed reports in the window
    version    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, item_id)
);

-- Reports signed by a team instead of individuals; '' = the institution's research team.
CREATE TABLE IF NOT EXISTS ima_reports.analyst_print_teams (
    pdf_sha256 text PRIMARY KEY REFERENCES ima_reports.files(sha256) ON DELETE CASCADE,
    team       text NOT NULL,
    version    text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- Publisher read from the PDF's legal company name, only where the identity has none.
CREATE TABLE IF NOT EXISTS ima_reports.report_print_institutions (
    pdf_sha256  text PRIMARY KEY REFERENCES ima_reports.files(sha256) ON DELETE CASCADE,
    institution text NOT NULL,
    version     text NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);
