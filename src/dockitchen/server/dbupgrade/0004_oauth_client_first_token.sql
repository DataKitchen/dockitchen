-- When a client first got a token (Task 18 fix round 1). A client is "unused" only while this is NULL: housekeeping
-- deletes those after 24 hours, and the registration cap counts only those. A client whose token families have
-- expired and been pruned keeps its row, so a client_id Claude Code cached still works after a month away.
ALTER TABLE oauth_client ADD COLUMN first_token_at bigint;
UPDATE oauth_client c SET first_token_at = (SELECT min(t.issued_at) FROM oauth_token t WHERE t.client_id = c.client_id);
CREATE INDEX oauth_client_unused_idx ON oauth_client (client_id_issued_at) WHERE first_token_at IS NULL;
