-- 049: Sonda zdrowia domyślnie tylko dla dostawców platformy; naprawa dostawców organizacji wyłączonych przez sondę.
--
-- Incydent INT 22–25.12.2026: po 046 (sonda domyślnie włączona) sonda z infrastruktury GOVai próbowała połączyć się
-- z zasobem Azure OpenAI Worktrips z prywatnym endpointem (osiągalnym tylko z sieci klienta, przez Local Gateway),
-- dostawała ConnectError i po 3 przebiegach oznaczyła dostawcę jako chorego. Pakiet bramki lokalnej zawierał tylko
-- zdrowych dostawców, więc bramka w HTCD straciła dostawcę dla agentów Worktrips.
--
-- Zasady od teraz:
--   * dostawcy platformy (tenant_id NULL) — sonda włączona (GOVai ma do nich dostęp i klucze);
--   * dostawcy organizacji — sonda domyślnie wyłączona; organizacja włącza ją świadomie, gdy GOVai ma dostęp sieciowy
--     do zasobu (inaczej ocena z ruchu);
--   * pakiet bramki lokalnej nie filtruje dostawców po zdrowiu widzianym z platformy (zmiana w kodzie, nie tutaj).
-- Idempotentna.

ALTER TABLE providers ALTER COLUMN health_probe_enabled SET DEFAULT false;

UPDATE providers
   SET health_probe_enabled = true
 WHERE tenant_id IS NULL AND active AND health_probe_enabled = false AND last_probe_at IS NULL;

-- Dostawcy organizacji: wyłączenie sondy włączonej przez 046 i przywrócenie stanu „zdrowy” tym, których wyłączyła
-- sonda (ślad: błąd ostatniej sondy). Ręcznie oznaczonych jako chorych bez sondy nie ruszamy.
UPDATE providers
   SET is_healthy = true, consecutive_failures = 0, consecutive_successes = 0, last_health_check_at = NOW()
 WHERE tenant_id IS NOT NULL AND is_healthy = false AND last_probe_error IS NOT NULL;

UPDATE providers
   SET health_probe_enabled = false
 WHERE tenant_id IS NOT NULL AND health_probe_enabled = true;
