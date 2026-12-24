-- Your own voice (0.6.2): `voice` is the person's favorite voice (writers/<name>), the one a document they start is
-- written in when they pick none and its template does not lock its voice. Null: no favorite (the template's voice).
ALTER TABLE account ADD COLUMN voice text;
