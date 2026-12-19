-- The audit log (Task 23): sign-ins, denials, token use, publishes, settings changes and model spend. No foreign
-- key on account_id: the trail outlives the account it names. The migration is numbered 0006 because 0005 is Task 20's.
CREATE TABLE audit_log (
    id bigserial PRIMARY KEY,
    at timestamptz NOT NULL DEFAULT now(),
    action text NOT NULL,
    account_id uuid,
    user_id text,
    fields jsonb NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX audit_log_at_idx ON audit_log (at);
CREATE INDEX audit_log_action_idx ON audit_log (action, at);

-- When an OAuth access token last wrote a `token_used` row: at most one per token per UTC hour.
-- IF NOT EXISTS because Task 20's personal-token table may add the same column to this table.
ALTER TABLE oauth_token ADD COLUMN IF NOT EXISTS last_used timestamptz;
