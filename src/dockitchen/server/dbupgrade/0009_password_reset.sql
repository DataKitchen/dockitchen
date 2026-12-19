-- Admin account operations (Task 30). `must_change_password`: an admin reset this account's password, and the
-- temporary password it was given signs in only to `POST /signin/password`, which sets a new one and clears the flag
-- (B16 ruling 5). `google_sub`: Google's stable id for the person (the ID token's `sub`); a returning Google user is
-- matched on it first, and on email only while no account holds that sub, so a changed or recycled address never
-- moves a person to another account.
ALTER TABLE account ADD COLUMN must_change_password boolean NOT NULL DEFAULT false;
ALTER TABLE account ADD COLUMN google_sub text UNIQUE;
