-- Personal access tokens (Task 20) live in oauth_token, the "same token table" as OAuth tokens (C14). A PAT has no OAuth
-- client, so client_id becomes nullable (B4) rather than every PAT sharing a made-up client row that the unused-client
-- prune and the client cascade would then have to be taught about. Existing rows are kind 'oauth'.
-- A PAT row stores only the SHA-256 of the whole token (token_hash); its other NOT NULL columns get inert values
-- (family_id = id, aud = '', jti = 'pat-<id>'). Expiry is issued_at + expires_in; revoking sets access_revoked_at.
ALTER TABLE oauth_token ALTER COLUMN client_id DROP NOT NULL;
ALTER TABLE oauth_token ADD COLUMN kind text NOT NULL DEFAULT 'oauth' CHECK (kind IN ('oauth', 'pat'));
ALTER TABLE oauth_token ADD COLUMN name text;
ALTER TABLE oauth_token ADD COLUMN token_hash text UNIQUE;
ALTER TABLE oauth_token ADD COLUMN last_used bigint;
ALTER TABLE oauth_token ADD COLUMN revoked_by text;
ALTER TABLE oauth_token ADD COLUMN warned_at bigint;        -- when the expiry warning was logged: one per token
ALTER TABLE oauth_token ADD CONSTRAINT oauth_token_kind_shape CHECK (
    (kind = 'oauth' AND client_id IS NOT NULL AND token_hash IS NULL)
    OR (kind = 'pat' AND client_id IS NULL AND token_hash IS NOT NULL AND name IS NOT NULL));
CREATE INDEX oauth_token_pat_idx ON oauth_token (account_id) WHERE kind = 'pat';
