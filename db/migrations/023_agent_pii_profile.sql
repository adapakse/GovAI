-- GovAI — Profil PII agenta (plan local-gateway, E1.6; projekt docs/local-gateway-design.md §8)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   agents.pii_profile — JSONB, NULL = profil wyprowadzony z pii_mode (dotychczasowe zachowanie).
--     {
--       "template":    "b2b_enrichment" | "conversation_analysis" | "travel_documents" | "employee_assistant" | "strict" | "custom",
--       "default":     "allow" | "audit" | "pseudonymize" | "mask" | "block",
--       "by_category": {"business_id": "allow", "person_contact": "pseudonymize", ...},
--       "by_source":   {"tool": {"person_contact": "allow"}, ...},
--       "allowlist":   ["nazwa produktu", ...],
--       "shadow":      true | false   -- tryb cienia: skan i audyt, bez transformacji i blokady
--     }
--   Walidacja wartości w API (routers/agents.py); baza pilnuje tylko typu obiektu.
--   Tabela ma RLS (015) — nowa kolumna nie wymaga zmian polityk. Idempotentna.

ALTER TABLE agents ADD COLUMN IF NOT EXISTS pii_profile JSONB;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'agents_pii_profile_object' AND conrelid = 'agents'::regclass
    ) THEN
        ALTER TABLE agents ADD CONSTRAINT agents_pii_profile_object
            CHECK (pii_profile IS NULL OR jsonb_typeof(pii_profile) = 'object');
    END IF;
END $$;
