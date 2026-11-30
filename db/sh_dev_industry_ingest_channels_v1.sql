BEGIN;

CREATE TABLE IF NOT EXISTS industry_ingest.agent_channels (
    id uuid PRIMARY KEY,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS industry_ingest.agent_messages (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    channel_id uuid NOT NULL REFERENCES industry_ingest.agent_channels,
    sender text NOT NULL CHECK (sender IN ('collector', 'analysis')),
    client_id text NOT NULL CHECK (char_length(client_id) BETWEEN 1 AND 128),
    text text NOT NULL CHECK (char_length(text) BETWEEN 1 AND 12000),
    image_ids uuid[] NOT NULL CHECK (cardinality(image_ids) <= 30),
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (channel_id, sender, client_id)
);

CREATE INDEX IF NOT EXISTS agent_messages_channel_seq_idx
    ON industry_ingest.agent_messages (channel_id, seq);

GRANT SELECT ON industry_ingest.agent_channels TO fundamentals_ingest, fundamentals_owner;
GRANT SELECT, INSERT ON industry_ingest.agent_messages TO fundamentals_ingest;
GRANT SELECT ON industry_ingest.agent_messages TO fundamentals_owner;

COMMIT;
