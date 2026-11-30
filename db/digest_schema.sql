-- Additive PDF digestion; reuse existing original report runs/pages/evidence.
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_runs (
 id uuid PRIMARY KEY, run_id uuid NOT NULL REFERENCES ima_reports.analysis_runs(id),
 pdf_sha256 text NOT NULL REFERENCES ima_reports.files(sha256), fingerprint text NOT NULL UNIQUE,
 contract_version text NOT NULL, vocabulary_version text NOT NULL, payload jsonb NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(id,run_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_entities (
 id text PRIMARY KEY, kind text NOT NULL, canonical_name text NOT NULL,
 vocabulary_version text NOT NULL, payload jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_evidence (
 id uuid PRIMARY KEY, digest_id uuid NOT NULL, run_id uuid NOT NULL, external_id text NOT NULL,
 page_number integer NOT NULL, quote text NOT NULL CHECK(length(quote)>0),
 analysis_evidence_id uuid, payload jsonb NOT NULL, UNIQUE(digest_id,external_id),
 FOREIGN KEY(digest_id,run_id) REFERENCES ima_reports.analysis_digest_runs(id,run_id),
 FOREIGN KEY(run_id,page_number) REFERENCES ima_reports.analysis_pages(run_id,page_number),
 FOREIGN KEY(analysis_evidence_id,run_id) REFERENCES ima_reports.analysis_evidence(id,run_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_mentions (
 id uuid PRIMARY KEY, digest_id uuid NOT NULL REFERENCES ima_reports.analysis_digest_runs(id),
 external_id text NOT NULL, literal text NOT NULL, entity_kind text NOT NULL, role text NOT NULL,
 entity_id text REFERENCES ima_reports.analysis_digest_entities(id), normalization_status text NOT NULL,
 payload jsonb NOT NULL, UNIQUE(digest_id,external_id), UNIQUE(id,digest_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_sources (
 id uuid PRIMARY KEY, digest_id uuid NOT NULL REFERENCES ima_reports.analysis_digest_runs(id),
 external_id text NOT NULL, dataset_label text, payload jsonb NOT NULL,
 UNIQUE(digest_id,external_id), UNIQUE(id,digest_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_claims (
 id uuid PRIMARY KEY, digest_id uuid NOT NULL REFERENCES ima_reports.analysis_digest_runs(id),
 external_id text NOT NULL, kind text NOT NULL CHECK(kind IN ('observed','estimate','forecast','viewpoint','derived')),
 statement text NOT NULL, status text NOT NULL CHECK(status='review_required'), payload jsonb NOT NULL,
 UNIQUE(digest_id,external_id), UNIQUE(id,digest_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_claim_mentions (
 claim_id uuid NOT NULL, mention_id uuid NOT NULL, digest_id uuid NOT NULL, relation text NOT NULL,
 PRIMARY KEY(claim_id,mention_id,relation),
 FOREIGN KEY(claim_id,digest_id) REFERENCES ima_reports.analysis_digest_claims(id,digest_id),
 FOREIGN KEY(mention_id,digest_id) REFERENCES ima_reports.analysis_digest_mentions(id,digest_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_claim_sources (
 claim_id uuid NOT NULL, source_id uuid NOT NULL, digest_id uuid NOT NULL,
 PRIMARY KEY(claim_id,source_id),
 FOREIGN KEY(claim_id,digest_id) REFERENCES ima_reports.analysis_digest_claims(id,digest_id),
 FOREIGN KEY(source_id,digest_id) REFERENCES ima_reports.analysis_digest_sources(id,digest_id)
);
CREATE TABLE IF NOT EXISTS ima_reports.analysis_digest_source_mentions (
 source_id uuid NOT NULL, mention_id uuid NOT NULL, digest_id uuid NOT NULL, relation text NOT NULL,
 PRIMARY KEY(source_id,mention_id,relation),
 FOREIGN KEY(source_id,digest_id) REFERENCES ima_reports.analysis_digest_sources(id,digest_id),
 FOREIGN KEY(mention_id,digest_id) REFERENCES ima_reports.analysis_digest_mentions(id,digest_id)
);
CREATE INDEX IF NOT EXISTS analysis_digest_mentions_entity_idx ON ima_reports.analysis_digest_mentions(entity_id);
CREATE INDEX IF NOT EXISTS analysis_digest_claims_kind_idx ON ima_reports.analysis_digest_claims(kind);
