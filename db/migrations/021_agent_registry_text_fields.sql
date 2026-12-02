-- 021 — Pola rejestru agenta bez sztucznych limitów długości (2026-12-02: rejestracja systemów
-- Worktrips padała 500 na VARCHAR(100) w gdpr_legal_basis). Limity pilnuje walidacja API.
-- ALTER TYPE na TEXT jest idempotentny (ponowne uruchomienie nic nie zmienia).
ALTER TABLE agents
    ALTER COLUMN gdpr_legal_basis TYPE TEXT,
    ALTER COLUMN intended_users   TYPE TEXT,
    ALTER COLUMN geographic_scope TYPE TEXT,
    ALTER COLUMN model_version    TYPE TEXT;
