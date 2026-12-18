CREATE TABLE schema_revision (
    revision integer NOT NULL
);

CREATE TABLE account (
    id uuid PRIMARY KEY,
    user_id text NOT NULL UNIQUE,
    email text NOT NULL UNIQUE,
    name text NOT NULL DEFAULT '',
    method text NOT NULL CHECK (method IN ('google', 'password', 'local')),
    role text NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('active', 'pending', 'disabled')),
    password_hash text,
    totp_secret text,
    created timestamptz NOT NULL DEFAULT now(),
    approved_by text,
    last_sign_in timestamptz
);

CREATE TABLE job (
    id text PRIMARY KEY,
    tool text NOT NULL,
    doc text,
    requester_id text,
    via text NOT NULL DEFAULT 'app' CHECK (via IN ('app', 'mcp')),
    backend text,
    status text NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'done', 'failed', 'cancelled', 'lost', 'paused')),
    estimate_calls integer,
    created timestamptz NOT NULL DEFAULT now(),
    claimed timestamptz,
    started timestamptz,
    finished timestamptz,
    pid integer,
    error text,
    made_commit boolean NOT NULL DEFAULT false,
    cost_usd numeric,
    resets_at timestamptz,
    reported boolean NOT NULL DEFAULT false
);
CREATE INDEX job_status_idx ON job (status);

CREATE TABLE backend_pause (
    backend text PRIMARY KEY,
    until timestamptz NOT NULL,
    reason text
);
