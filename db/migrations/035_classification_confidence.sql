-- 035: Pewność klasyfikacji AI Act — flaga do weryfikacji przez człowieka (2026-12-21).
--   agents.classification_confidence — high | medium | low (z klasyfikatora; NULL dla agentów sprzed migracji)
--   agents.classification_note       — jedno zdanie: co wymaga weryfikacji (np. przypadek graniczny Aneksu III,
--                                      „high” bez kategorii Aneksu III, błąd klasyfikatora)
-- Powód: klasyfikator LLM oceniał scoring firm B2B („CRM – Wzbogacanie danych prospektów”) jako wysokie ryzyko;
-- oprócz doprecyzowania promptu panel ma pokazywać, którym klasyfikacjom warto się przyjrzeć. To nie jest ręczna
-- akceptacja klasyfikacji (decyzja 2026-12-02: bez takiej funkcji) — tylko oznaczenie. Idempotentna.

ALTER TABLE agents ADD COLUMN IF NOT EXISTS classification_confidence VARCHAR(10);
ALTER TABLE agents ADD COLUMN IF NOT EXISTS classification_note       TEXT;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agents_classification_confidence_check') THEN
        ALTER TABLE agents ADD CONSTRAINT agents_classification_confidence_check
            CHECK (classification_confidence IS NULL OR classification_confidence IN ('high', 'medium', 'low'));
    END IF;
END $$;

COMMENT ON COLUMN agents.classification_confidence IS
    'Pewność automatycznej klasyfikacji AI Act: high | medium | low. low = do weryfikacji przez człowieka.';
COMMENT ON COLUMN agents.classification_note IS
    'Uwaga klasyfikatora dla przeglądającego: co w klasyfikacji wymaga weryfikacji.';

-- ── Jednorazowe porządki w istniejących rejestrach (wszystkie organizacje; migracja idzie rolą govai,
--    która omija RLS — to jedyne miejsce, gdzie taka operacja hurtowa jest dopuszczalna) ─────────────

-- 1. Nadzór człowieka (art. 14) dotyczy wyłącznie wysokiego ryzyka. Klasyfikator oznaczał flagą także
--    systemy minimal/limited (np. transkrypcja rozmów z centrali), co zawyżało samoocenę art. 14/26 ust. 2
--    i liczbę „wymaga nadzoru” w raportach. Od tej wersji klasyfikator tego nie robi (strażnik w kodzie);
--    tu czyścimy wpisy sprzed zmiany. Agenci high/unacceptable zostają bez zmian.
UPDATE agents
   SET requires_oversight = false,
       updated_at = NOW()
 WHERE requires_oversight
   AND risk_level IN ('minimal', 'limited');

-- 2. Wycofani agenci bez historii (duplikaty z ponownej rejestracji, pomyłkowe wpisy) — te same warunki,
--    co DELETE /agents/{id} w API: tylko status retired, bez wpisów w dzienniku audytu i kolejce nadzoru.
--    Agent z historią zostaje wycofany (AI Act art. 12, 19, 26 ust. 6 — dokumentacja i logi), a raport
--    organizacji od tej wersji nie liczy wycofanych do stanu rejestru. Klucze API takich agentów są
--    dezaktywowane (FK api_keys.agent_id → SET NULL); polityki i alerty budżetowe usuwa kaskada.
UPDATE api_keys
   SET active = false
 WHERE agent_id IN (
       SELECT a.id FROM agents a
        WHERE a.status = 'retired'
          AND NOT EXISTS (SELECT 1 FROM audit_log      l WHERE l.agent_id = a.id)
          AND NOT EXISTS (SELECT 1 FROM oversight_queue q WHERE q.agent_id = a.id));

DELETE FROM agents a
 WHERE a.status = 'retired'
   AND NOT EXISTS (SELECT 1 FROM audit_log      l WHERE l.agent_id = a.id)
   AND NOT EXISTS (SELECT 1 FROM oversight_queue q WHERE q.agent_id = a.id);
