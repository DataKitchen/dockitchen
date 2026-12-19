-- OAuth clients, authorization codes and tokens (Task 17). Codes and refresh tokens are stored only as SHA-256
-- hashes; an access token's row stores its jti, never the token. Times are epoch seconds, as authlib keeps them.

CREATE TABLE oauth_client (
    id uuid PRIMARY KEY,
    client_id varchar(48) NOT NULL UNIQUE,
    client_secret varchar(120),
    client_id_issued_at bigint NOT NULL DEFAULT 0,
    client_secret_expires_at bigint NOT NULL DEFAULT 0,
    client_metadata text
);

CREATE TABLE oauth_code (
    id uuid PRIMARY KEY,
    code_hash text NOT NULL UNIQUE,
    client_id varchar(48) NOT NULL REFERENCES oauth_client (client_id) ON DELETE CASCADE,
    account_id uuid NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    redirect_uri text NOT NULL DEFAULT '',
    response_type text NOT NULL DEFAULT '',
    scope text NOT NULL DEFAULT '',
    nonce text,
    acr text,
    amr text,
    auth_time bigint NOT NULL,
    code_challenge text NOT NULL,
    code_challenge_method varchar(48),
    resource text
);
CREATE INDEX oauth_code_client_idx ON oauth_code (client_id);

CREATE TABLE oauth_token (
    id uuid PRIMARY KEY,
    client_id varchar(48) NOT NULL REFERENCES oauth_client (client_id) ON DELETE CASCADE,
    account_id uuid NOT NULL REFERENCES account (id) ON DELETE CASCADE,
    family_id uuid NOT NULL,
    parent_id uuid REFERENCES oauth_token (id) ON DELETE SET NULL,
    code_hash text,
    scope text NOT NULL DEFAULT '',
    aud text NOT NULL,
    jti text NOT NULL UNIQUE,
    issued_at bigint NOT NULL,
    expires_in integer NOT NULL,
    access_revoked_at bigint NOT NULL DEFAULT 0,
    refresh_hash text UNIQUE,
    family_issued_at bigint NOT NULL,
    rotated_at bigint,
    refresh_revoked_at bigint NOT NULL DEFAULT 0
);
CREATE INDEX oauth_token_family_idx ON oauth_token (family_id);
CREATE INDEX oauth_token_account_idx ON oauth_token (account_id);
CREATE INDEX oauth_token_client_idx ON oauth_token (client_id);
CREATE INDEX oauth_token_parent_idx ON oauth_token (parent_id);
CREATE INDEX oauth_token_code_idx ON oauth_token (code_hash);
