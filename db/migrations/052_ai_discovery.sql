-- 052: Odkrywanie systemów AI w subskrypcjach Azure klienta (etap 3c; decyzja Adama 28.12.2026 — opcja 2).
--
-- Skan wykonuje Local Gateway (≥ 0.5.0) w sieci klienta, tożsamością klienta z rolą Reader; do platformy trafiają
-- wyłącznie metadane zasobów (POST /edge/v1/discovery). GOVai nie przechowuje poświadczeń Azure klienta.
--   discovery_runs        — przebiegi (bramka, zakresy, status, liczniki, błędy uprawnień per zakres — bez tokenów)
--   discovered_resources  — zasoby AI (konto Azure OpenAI / AI Services, obszar AI Foundry/ML, wyszukiwanie, bot)
--                           ze wdrożeniami modeli; status new|linked|ignored|gone, powiązanie z systemem AI/dostawcą
--   gateways.discovery_*  — stan odkrywania zgłaszany w heartbeacie (włączone, liczba zakresów, ostatni przebieg)
--   gateway_commands      — nowe polecenie discovery_scan (skan na żądanie z panelu)
--   KRI unmanaged_ai_resources — katalog domyślny + uzupełnienie istniejących organizacji (jak 047/050/051)
-- Idempotentna. Tabele organizacji: tenant_id z bazy, RLS, złożone FK z ON DELETE SET NULL (kolumna).

CREATE TABLE IF NOT EXISTS discovery_runs (
    id              UUID PRIMARY KEY,                              -- run_id nadany przez bramkę
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    gateway_id      UUID,
    source          TEXT NOT NULL DEFAULT 'azure' CHECK (source IN ('azure')),
    scopes          TEXT[] NOT NULL DEFAULT '{}',                  -- zakresy skonfigurowane w bramce
    scanned_scopes  TEXT[] NOT NULL DEFAULT '{}',                  -- zakresy przeskanowane bez błędu
    errors          JSONB NOT NULL DEFAULT '[]'::jsonb,            -- [{scope, code}] — bez szczegółów tokenów
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    parts_expected  INTEGER NOT NULL DEFAULT 1,
    parts_received  INTEGER NOT NULL DEFAULT 0,
    resources_total INTEGER NOT NULL DEFAULT 0,
    new_resources   INTEGER NOT NULL DEFAULT 0,
    gone_resources  INTEGER NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'receiving' CHECK (status IN ('receiving', 'completed', 'partial', 'failed')),
    received_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, gateway_id) REFERENCES gateways(tenant_id, id) ON DELETE SET NULL (gateway_id)
);
CREATE INDEX IF NOT EXISTS discovery_runs_tenant_idx ON discovery_runs (tenant_id, received_at DESC);

CREATE TABLE IF NOT EXISTS discovered_resources (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    source                TEXT NOT NULL DEFAULT 'azure' CHECK (source IN ('azure')),
    resource_id           TEXT NOT NULL,                           -- identyfikator ARM (małe litery)
    resource_type         TEXT NOT NULL,
    kind                  TEXT,
    name                  TEXT NOT NULL,
    location              TEXT,
    subscription_id       TEXT,
    resource_group        TEXT,
    endpoint              TEXT,
    endpoint_host         TEXT,                                    -- host z endpointu — dopasowanie do dostawców
    public_network_access TEXT,
    private_endpoints     INTEGER NOT NULL DEFAULT 0,
    local_auth_enabled    BOOLEAN,
    created_in_azure_at   TEXT,
    deployments           JSONB NOT NULL DEFAULT '[]'::jsonb,       -- [{name, model, version, format, sku, capacity}]
    tags                  JSONB NOT NULL DEFAULT '{}'::jsonb,
    first_seen_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_run_id           UUID,
    gateway_id            UUID,
    status                TEXT NOT NULL DEFAULT 'new' CHECK (status IN ('new', 'linked', 'ignored', 'gone')),
    status_before_gone    TEXT,
    ai_system_id          UUID,
    provider_id           UUID,
    note                  TEXT,
    decided_by            UUID,
    decided_at            TIMESTAMPTZ,
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, source, resource_id),
    FOREIGN KEY (tenant_id, ai_system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE SET NULL (ai_system_id),
    FOREIGN KEY (tenant_id, gateway_id)   REFERENCES gateways(tenant_id, id)   ON DELETE SET NULL (gateway_id),
    FOREIGN KEY (tenant_id, decided_by)   REFERENCES users(tenant_id, id)      ON DELETE SET NULL (decided_by)
);
CREATE INDEX IF NOT EXISTS discovered_resources_status_idx ON discovered_resources (tenant_id, status);
CREATE INDEX IF NOT EXISTS discovered_resources_host_idx ON discovered_resources (tenant_id, endpoint_host);

-- providers ma wiersze platformy (tenant_id NULL), więc powiązanie z dostawcą to zwykły FK + kontrola w API
-- (tylko dostawca własny organizacji — klucze obce nie podlegają RLS, zasada z CLAUDE.md).
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'discovered_resources_provider_fk') THEN
        ALTER TABLE discovered_resources ADD CONSTRAINT discovered_resources_provider_fk
            FOREIGN KEY (provider_id) REFERENCES providers(id) ON DELETE SET NULL;
    END IF;
END $$;

ALTER TABLE discovery_runs ENABLE ROW LEVEL SECURITY;
ALTER TABLE discovery_runs FORCE ROW LEVEL SECURITY;
ALTER TABLE discovered_resources ENABLE ROW LEVEL SECURITY;
ALTER TABLE discovered_resources FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'discovery_runs' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON discovery_runs
            USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'discovered_resources' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON discovered_resources
            USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON discovery_runs, discovered_resources TO govai_app;

-- ── Bramki: stan odkrywania z heartbeatu ─────────────────────────────────────────────────────────────────────
ALTER TABLE gateways ADD COLUMN IF NOT EXISTS discovery_enabled   BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE gateways ADD COLUMN IF NOT EXISTS discovery_scopes    INTEGER NOT NULL DEFAULT 0;
ALTER TABLE gateways ADD COLUMN IF NOT EXISTS discovery_last_run  TIMESTAMPTZ;

-- ── Polecenie discovery_scan ─────────────────────────────────────────────────────────────────────────────────
DO $$ BEGIN
    ALTER TABLE gateway_commands DROP CONSTRAINT IF EXISTS gateway_commands_command_check;
    ALTER TABLE gateway_commands ADD CONSTRAINT gateway_commands_command_check
        CHECK (command IN ('reload', 'restart', 'flush', 'set_log_level', 'diagnostics', 'oversight_decision',
                           'discovery_scan'));
END $$;

-- ── KRI: niezarządzane zasoby AI (katalog domyślny + uzupełnienie istniejących organizacji) ─────────────────
DO $$ BEGIN
    IF to_regclass('public.kris') IS NOT NULL THEN
        ALTER TABLE kris DROP CONSTRAINT IF EXISTS kris_code_check;
        ALTER TABLE kris ADD CONSTRAINT kris_code_check CHECK (code IN (
            'blocked_ratio', 'pii_detections', 'cost_eur', 'error_ratio', 'oversight_pending_age_h', 'actions_overdue',
            'evidence_expired', 'high_risk_without_validation', 'providers_without_failover', 'commitments_overdue',
            'tools_unreviewed_write_execute', 'keys_overdue_rotation', 'unmanaged_ai_resources'));
        INSERT INTO kris (tenant_id, code, name, category, time_window, direction, warn_threshold, critical_threshold,
                          anomaly_enabled, auto_incident, is_default)
        SELECT t.tenant_id, 'unmanaged_ai_resources',
               COALESCE('{"pl":"Niezarządzane zasoby AI","en":"Unmanaged AI resources","de":"Nicht verwaltete KI-Ressourcen","it":"Risorse di IA non gestite","es":"Recursos de IA no gestionados","fr":"Ressources d’IA non gérées","ro":"Resurse de IA negestionate","ru":"Неуправляемые ресурсы ИИ","sl":"Neupravljani viri UI","hr":"Neupravljani resursi UI","pt":"Recursos de IA não geridos"}'::jsonb ->> tenant_default_locale(t.tenant_id),
                        'Niezarządzane zasoby AI'),
               'technical', '24h', 'above', 1, 5, false, false, true
          FROM (SELECT DISTINCT tenant_id FROM kris WHERE is_default) t
         WHERE NOT EXISTS (SELECT 1 FROM kris x WHERE x.tenant_id = t.tenant_id AND x.code = 'unmanaged_ai_resources' AND x.is_default);
    END IF;
END $$;

COMMENT ON TABLE discovered_resources IS 'Zasoby AI odkryte w subskrypcjach Azure klienta przez Local Gateway (tylko metadane, 052)';
COMMENT ON TABLE discovery_runs IS 'Przebiegi odkrywania zasobów AI wykonane przez Local Gateway klienta (052)';
