-- 036: motyw interfejsu użytkownika (jasny domyślny / ciemny), krok 1c przebudowy panelu.
-- NULL = domyślny motyw (jasny). Analogicznie do users.locale.

ALTER TABLE users ADD COLUMN IF NOT EXISTS theme TEXT;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_theme_check') THEN
        ALTER TABLE users ADD CONSTRAINT users_theme_check CHECK (theme IS NULL OR theme IN ('light', 'dark'));
    END IF;
END $$;

COMMENT ON COLUMN users.theme IS 'Motyw interfejsu wybrany przez użytkownika: light | dark; NULL = domyślny (jasny)';
