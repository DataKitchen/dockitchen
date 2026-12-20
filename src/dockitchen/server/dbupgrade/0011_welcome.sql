-- The Welcome screen (Task 48d): `welcome_dismissed` is true once the person ticked "Don't show this again" and closed
-- it. Every account an earlier version made starts at false, so each person sees the welcome once after the upgrade.
ALTER TABLE account ADD COLUMN welcome_dismissed boolean NOT NULL DEFAULT false;
