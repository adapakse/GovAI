-- 045: Etap 2b „Dojrzałość kontroli” — symulator polityk, zdrowie dostawców z testem przełączenia,
--      odporność bramki (ponowienia, wyłącznik, przełączenie), oś czasu wywołań.
--
--   policy_test_cases          przypadki testowe symulatora (organizacja): przykładowa rozmowa + oczekiwany wynik;
--                              uruchamiane ręcznie i po każdej zmianie polityk / profilu PII agenta
--   policy_simulations         dziennik użycia symulatora (kto, kiedy, który agent, wynik) — audyt zmian, nie ruchu
--   provider_health_checks     historia sprawdzeń dostawcy (sonda albo ocena z ruchu)
--   provider_failover_tests    wyniki testu przełączenia („dostawca X niedostępny”)
--   providers.*                próbkowanie i automatyczne sterowanie is_healthy (histereza)
--   agents.failover_allowed    czy bramka może przełączyć wywołanie na kolejnego dozwolonego dostawcę / model
--   app_settings gateway.*     parametry ponowień i wyłącznika obwodu (bramka czyta migawkę parametrów)
--
-- Idempotentna. Tabele organizacji: tenant_id z bazy, RLS, złożone FK.

-- ── Symulator polityk ─────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS policy_test_cases (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    agent_id        UUID NOT NULL,
    name            TEXT NOT NULL,
    messages        JSONB NOT NULL,                          -- rozmowa w formacie OpenAI
    model           TEXT,                                    -- pole "model" żądania (NULL = model agenta)
    expected        TEXT NOT NULL CHECK (expected IN ('allowed', 'blocked', 'oversight_required')),
    expected_pii    TEXT[] NOT NULL DEFAULT '{}',            -- typy encji, które mają zostać wykryte (podzbiór)
    last_result     TEXT CHECK (last_result IN ('pass', 'fail', 'error')),
    last_outcome    TEXT,                                    -- faktyczny wynik ostatniego przebiegu
    last_detail     JSONB,                                   -- kroki ostatniego przebiegu (bez treści rozmowy)
    last_run_at     TIMESTAMPTZ,
    created_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS policy_test_cases_agent_idx ON policy_test_cases (tenant_id, agent_id);
ALTER TABLE policy_test_cases ENABLE ROW LEVEL SECURITY;
ALTER TABLE policy_test_cases FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'policy_test_cases' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON policy_test_cases USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON policy_test_cases TO govai_app;

CREATE TABLE IF NOT EXISTS policy_simulations (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    agent_id        UUID,
    user_id         UUID REFERENCES users(id) ON DELETE SET NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('manual', 'test_case', 'auto')),   -- auto = po zmianie polityk/profilu
    outcome         TEXT,
    overrides       TEXT[] NOT NULL DEFAULT '{}',            -- które elementy nadpisano (policies, pii_profile, pii_mode)
    summary         JSONB NOT NULL DEFAULT '{}'::jsonb,      -- kroki bez treści rozmowy
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS policy_simulations_idx ON policy_simulations (tenant_id, created_at DESC);
ALTER TABLE policy_simulations ENABLE ROW LEVEL SECURITY;
ALTER TABLE policy_simulations FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'policy_simulations' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON policy_simulations USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT ON policy_simulations TO govai_app;

-- ── Zdrowie dostawców ─────────────────────────────────────────────────────────

ALTER TABLE providers ADD COLUMN IF NOT EXISTS health_probe_enabled    BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS health_probe_interval_s INTEGER NOT NULL DEFAULT 300;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS auto_health             BOOLEAN NOT NULL DEFAULT true;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS consecutive_failures    INTEGER NOT NULL DEFAULT 0;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS consecutive_successes   INTEGER NOT NULL DEFAULT 0;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS last_probe_at           TIMESTAMPTZ;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS last_probe_latency_ms   INTEGER;
ALTER TABLE providers ADD COLUMN IF NOT EXISTS last_probe_error        TEXT;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'providers_health_probe_interval_check') THEN
        ALTER TABLE providers ADD CONSTRAINT providers_health_probe_interval_check CHECK (health_probe_interval_s BETWEEN 30 AND 86400);
    END IF;
END $$;
-- para unikalna do złożonych FK (dostawcy platformy mają tenant_id NULL — FK z organizacji wskazują tylko własnych)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'providers_tenant_id_id_key') THEN
        ALTER TABLE providers ADD CONSTRAINT providers_tenant_id_id_key UNIQUE (tenant_id, id);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS provider_health_checks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    provider_id     UUID NOT NULL REFERENCES providers(id) ON DELETE CASCADE,   -- własny dostawca organizacji
    checked_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    source          TEXT NOT NULL CHECK (source IN ('probe', 'traffic', 'manual')),
    ok              BOOLEAN NOT NULL,
    latency_ms      INTEGER,
    status_code     INTEGER,
    error           TEXT,                                    -- klasa błędu bez treści odpowiedzi dostawcy
    detail          JSONB NOT NULL DEFAULT '{}'::jsonb,      -- np. okno ruchu: wywołania, błędy
    UNIQUE (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS provider_health_checks_idx ON provider_health_checks (tenant_id, provider_id, checked_at DESC);
ALTER TABLE provider_health_checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE provider_health_checks FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'provider_health_checks' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON provider_health_checks USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, DELETE ON provider_health_checks TO govai_app;

CREATE TABLE IF NOT EXISTS provider_failover_tests (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    provider_id     UUID NOT NULL REFERENCES providers(id) ON DELETE CASCADE,
    run_by          UUID REFERENCES users(id) ON DELETE SET NULL,
    run_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sensitivity     TEXT NOT NULL DEFAULT 'internal',
    covered         INTEGER NOT NULL DEFAULT 0,
    uncovered       INTEGER NOT NULL DEFAULT 0,
    unaffected      INTEGER NOT NULL DEFAULT 0,
    result          JSONB NOT NULL,                          -- plan per agent (z bramki, dry-run)
    UNIQUE (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS provider_failover_tests_idx ON provider_failover_tests (tenant_id, provider_id, run_at DESC);
ALTER TABLE provider_failover_tests ENABLE ROW LEVEL SECURITY;
ALTER TABLE provider_failover_tests FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'provider_failover_tests' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON provider_failover_tests USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT ON provider_failover_tests TO govai_app;

-- KRI (044) „agenci bez planu awaryjnego” — z ostatniego testu przełączenia każdego dostawcy; rozszerzenie listy kodów.
-- Wartość liczy repositories/kri_repository.compute, definicja w services/kri.py; posiew domyślny dopisze go
-- istniejącym organizacjom przy najbliższym przebiegu (seed_defaults jest idempotentny po kodzie).
DO $$ BEGIN
    IF to_regclass('public.kris') IS NOT NULL THEN
        ALTER TABLE kris DROP CONSTRAINT IF EXISTS kris_code_check;
        ALTER TABLE kris ADD CONSTRAINT kris_code_check CHECK (code IN (
            'blocked_ratio', 'pii_detections', 'cost_eur', 'error_ratio', 'oversight_pending_age_h', 'actions_overdue',
            'evidence_expired', 'high_risk_without_validation', 'providers_without_failover'));
    END IF;
END $$;

-- ── Odporność bramki ──────────────────────────────────────────────────────────

ALTER TABLE agents ADD COLUMN IF NOT EXISTS failover_allowed BOOLEAN NOT NULL DEFAULT true;
COMMENT ON COLUMN agents.failover_allowed IS 'Przy awarii dostawcy bramka może przełączyć wywołanie na kolejnego dozwolonego dostawcę / model agenta (045)';

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value) VALUES
    ('gateway.retry_max', '2'::jsonb, 'number', 'gateway', 'Ponowienia u dostawcy',
     'Ile razy bramka ponawia wywołanie u tego samego dostawcy po błędzie przejściowym (429, 5xx, przekroczenie czasu), zanim przełączy się na kolejnego.', NULL, 0, 5),
    ('gateway.retry_base_ms', '300'::jsonb, 'number', 'gateway', 'Pierwsze odczekanie przed ponowieniem (ms)',
     'Odstęp przed pierwszym ponowieniem; każde kolejne czeka dwa razy dłużej.', 'ms', 50, 5000),
    ('gateway.breaker_failures', '5'::jsonb, 'number', 'gateway', 'Wyłącznik obwodu: porażki w oknie',
     'Po tylu porażkach w oknie bramka przestaje wysyłać ruch do dostawcy (wyłącznik otwarty) i od razu przełącza na kolejnego.', NULL, 1, 50),
    ('gateway.breaker_window_s', '60'::jsonb, 'number', 'gateway', 'Wyłącznik obwodu: okno (s)',
     'Okno, w którym liczone są porażki dostawcy.', 's', 10, 3600),
    ('gateway.breaker_open_s', '30'::jsonb, 'number', 'gateway', 'Wyłącznik obwodu: czas otwarcia (s)',
     'Po tym czasie bramka wykonuje jedną próbę u dostawcy; sukces zamyka wyłącznik, porażka otwiera go ponownie.', 's', 5, 3600),
    ('providers.traffic_error_ratio', '0.5'::jsonb, 'number', 'gateway', 'Zdrowie z ruchu: próg odsetka błędów',
     'Dostawca bez sondy jest uznawany za chory, gdy w ostatnich 15 minutach odsetek błędów jego wywołań przekroczy ten próg (przy co najmniej 5 wywołaniach).', NULL, 0.1, 1)
ON CONFLICT (key) DO NOTHING;
