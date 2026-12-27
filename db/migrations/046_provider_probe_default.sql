-- 046: Sonda zdrowia dostawców domyślnie włączona (decyzja Adama 22.12.2026).
--
-- Sonda nie generuje tokenów: odpytuje listę modeli (GET …/models, /v1/models, /v1beta/models, /api/tags),
-- więc nie pojawia się na fakturze dostawcy; kosztem jest około 288 zapytań na dobę na dostawcę przy interwale
-- 300 s, liczonych przez część dostawców do limitu zapytań. Sygnał ruchu (odsetek błędów z 15 min) zostaje
-- uzupełnieniem, bo lista modeli odpowiada także wtedy, gdy samo generowanie nie działa.
--
-- Nowi dostawcy dostają sondę z domyślnej wartości kolumny; istniejący aktywni — jednorazowo tutaj.
-- Organizacja może ją wyłączyć per dostawca (PATCH /providers/{id}/probe). Idempotentna: drugie nałożenie
-- niczego nie zmienia, bo rejestr schema_migrations nie uruchamia jej ponownie, a UPDATE dotyczy tylko
-- dostawców, którzy nigdy nie byli sondowani (last_probe_at IS NULL) — nie nadpisze świadomego wyłączenia.

ALTER TABLE providers ALTER COLUMN health_probe_enabled SET DEFAULT true;

UPDATE providers
   SET health_probe_enabled = true
 WHERE health_probe_enabled = false
   AND last_probe_at IS NULL
   AND active;
