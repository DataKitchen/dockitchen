-- Password accounts and requests to join (Task 28). A request is an account row in state 'pending' (C14), made by
-- POST /signin/join: `username` is the name it signs in with besides its email (lowercase, unique, NULL for accounts
-- that never chose one), `join_reason` what the person wrote to the admins, `requested_at` when it asked (pending rows
-- older than 30 days are deleted by housekeeping, C18).
ALTER TABLE account ADD COLUMN username text UNIQUE;
ALTER TABLE account ADD COLUMN join_reason text;
ALTER TABLE account ADD COLUMN requested_at timestamptz;
ALTER TABLE account ADD CONSTRAINT account_username_lower CHECK (username = lower(username));
CREATE INDEX account_pending_idx ON account (requested_at) WHERE state = 'pending';
