-- GovAI — Atrybucja bez nagłówków X-GovAI-* („0 zmian w kodzie klienta”, docs/local-gateway-zero-change.md §4, E8.2)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   api_keys.attribution  — etykiety klucza wpisywane do audytu, gdy aplikacja nie wysyła nagłówków:
--                           {"client": "crm-prod", "feature": "call-analysis"}; nagłówki z kodu mają pierwszeństwo.
--   agents.feature_rules  — rozpoznawanie funkcji po komunikacie systemowym, gdy jedna aplikacja woła kilka funkcji
--                           jednym kluczem: [{"match": "prefix|contains|regex", "pattern": "…", "feature": "…"}, …].
-- Idempotentna.

ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS attribution JSONB NOT NULL DEFAULT '{}'::jsonb;
ALTER TABLE agents   ADD COLUMN IF NOT EXISTS feature_rules JSONB;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'api_keys_attribution_object' AND conrelid = 'api_keys'::regclass) THEN
        ALTER TABLE api_keys ADD CONSTRAINT api_keys_attribution_object CHECK (jsonb_typeof(attribution) = 'object');
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'agents_feature_rules_array' AND conrelid = 'agents'::regclass) THEN
        ALTER TABLE agents ADD CONSTRAINT agents_feature_rules_array
            CHECK (feature_rules IS NULL OR jsonb_typeof(feature_rules) = 'array');
    END IF;
END $$;
