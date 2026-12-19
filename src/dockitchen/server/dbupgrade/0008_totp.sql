-- Authenticator-app codes (Task 29). `totp_secret` (0001) holds the secret sealed under the instance's token key
-- (`totp.seal`), never the base32 text. `totp_last_step` is the 30-second step of the last code accepted: a code at or
-- before it is refused, so each code is used once.
ALTER TABLE account ADD COLUMN totp_last_step bigint;
