-- GovAI — Integracja bramki z zewnętrznymi aplikacjami (OpenAI-compatible)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   agents.allowed_models  — modele, które aplikacja może wybrać polem "model" żądania
--                            (model_id agenta jest zawsze dozwolony; pusta lista = tylko model_id)
--   agents.pii_mode        — mask (domyślnie, dotychczasowe zachowanie) | audit | block
--   providers.api_version  — api-version Azure OpenAI (provider_type = 'azure'); NULL = domyślna bramki
--
-- Tabele mają już RLS (015) — nowe kolumny nie wymagają zmian polityk.
-- Idempotentna.

ALTER TABLE agents ADD COLUMN IF NOT EXISTS allowed_models TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS pii_mode TEXT NOT NULL DEFAULT 'mask';

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'agents_pii_mode_check' AND conrelid = 'agents'::regclass
    ) THEN
        ALTER TABLE agents ADD CONSTRAINT agents_pii_mode_check
            CHECK (pii_mode IN ('mask', 'audit', 'block'));
    END IF;
END $$;

-- Istniejący agenci: lista dozwolonych modeli = ich model (jawnie widoczne w UI).
UPDATE agents SET allowed_models = ARRAY[model_id]
WHERE allowed_models = '{}' AND model_id IS NOT NULL AND model_id <> '';

ALTER TABLE providers ADD COLUMN IF NOT EXISTS api_version TEXT;
