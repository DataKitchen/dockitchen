CREATE TABLE web_session (
    id_hash text PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    created timestamptz NOT NULL DEFAULT now(),
    last_seen timestamptz NOT NULL DEFAULT now(),
    expires timestamptz NOT NULL,
    revoked timestamptz
);
CREATE INDEX web_session_account_idx ON web_session (account_id);
CREATE INDEX web_session_expires_idx ON web_session (expires);
