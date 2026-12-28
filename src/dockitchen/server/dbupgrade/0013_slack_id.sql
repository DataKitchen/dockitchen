-- Human review before publishing (0.7): `slack_id` is the person's Slack member ID (U012AB3CD), so a review request's
-- Slack message tags them (<@U012AB3CD>). Null: none, and the message names them in plain words.
ALTER TABLE account ADD COLUMN slack_id text;
