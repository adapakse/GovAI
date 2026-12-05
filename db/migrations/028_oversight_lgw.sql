-- GovAI — Nadzór wariant A dla Local Gateway (plan local-gateway, E4; projekt docs/local-gateway-design.md §9, D15)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   oversight_queue.gateway_id — bramka, w której lokalnym dzienniku treści leży treść sprawy (NULL = bramka
--                                hostowana); panel pokazuje „Pokaż treść” tylko dla spraw z bramki.
--   gateways.content_url       — adres strony podglądu treści bramki w sieci klienta (ustawia administrator),
--                                np. https://lgw.firma.local:8001 — platforma nigdy nie woła tego adresu,
--                                tylko buduje link dla przeglądarki recenzenta.
--   gateway_commands           — nowe polecenie `oversight_decision` (decyzja recenzenta z Core do bramki).
-- Idempotentna.

ALTER TABLE oversight_queue ADD COLUMN IF NOT EXISTS gateway_id UUID;
CREATE INDEX IF NOT EXISTS idx_oversight_gateway ON oversight_queue (gateway_id) WHERE gateway_id IS NOT NULL;

ALTER TABLE gateways ADD COLUMN IF NOT EXISTS content_url TEXT;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_constraint
               WHERE conname = 'gateway_commands_command_check' AND conrelid = 'gateway_commands'::regclass) THEN
        ALTER TABLE gateway_commands DROP CONSTRAINT gateway_commands_command_check;
    END IF;
    ALTER TABLE gateway_commands ADD CONSTRAINT gateway_commands_command_check
        CHECK (command IN ('reload', 'restart', 'flush', 'set_log_level', 'diagnostics', 'oversight_decision'));
END $$;
