-- 044: Etap 2a „Dojrzałość kontroli” — incydenty (CRO-05, CTO-06/07) i wskaźniki ryzyka KRI z progami,
-- naruszeniami i alertami anomalii (CRO-04). Idempotentna.
--
-- Incydent: waga, rodzaj, status z historią (incident_events), skutek, przyczyna źródłowa, eskalacja, zamknięcie
-- z dowodem (dla critical/major) i maker–checker przy zamykaniu krytycznych; containment = zawieszenie agenta
-- przez istniejący mechanizm statusu. Działania naprawcze mogą wskazywać incydent (remediation_actions.incident_id).
-- KRI: katalog wskaźników liczonych z audytu, rejestru i zadań (kod + zakres + okno + progi), historia wartości,
-- naruszenia (próg albo anomalia = skok ponad k × mediana poprzednich okien), opcjonalnie automatyczny incydent.

-- ── Uprawnienia ───────────────────────────────────────────────────────────────────────────────────
INSERT INTO permissions (code, area, sort_order, reserved) VALUES
    ('incidents.close',  'control', 76, false),
    ('kri.manage',       'risk',    77, false)
ON CONFLICT (code) DO UPDATE SET reserved = false;
UPDATE permissions SET reserved = false WHERE code = 'incidents.manage';

CREATE OR REPLACE FUNCTION role_template_permissions(p_profile text)
RETURNS TABLE (role_code text, role_name text, template text, permission_code text)
LANGUAGE sql IMMUTABLE AS $$
    WITH law_firm(role_code, role_name, perms) AS (VALUES
        ('partner', 'Partner', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','oversight.decide','audit.read','users.read','users.manage',
            'users.manage_admins','api_keys.manage','gateways.manage','providers.manage','policies.manage',
            'requirements.manage','requirements.delete','demo.manage',
            'lifecycle.submit','lifecycle.approve_classification','lifecycle.approve_technical','lifecycle.approve_risk',
            'lifecycle.approve_production',
            'compliance.validate','evidence.manage','remediation.manage','risk.assess','risk.accept',
            'incidents.manage','incidents.close','kri.manage']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage','lifecycle.submit','lifecycle.approve_technical','lifecycle.approve_production',
            'evidence.manage','remediation.manage','incidents.manage']),
        ('compliance_officer', 'Compliance officer', ARRAY['audit.read','users.read','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','risk.assess','incidents.manage','incidents.close']),
        ('associate', 'Associate', ARRAY['agents.register','agents.registry_edit','oversight.decide','audit.read','lifecycle.submit',
            'evidence.manage','remediation.manage']),
        ('reviewer', 'Recenzent', ARRAY['oversight.decide'])
    ),
    bank(role_code, role_name, perms) AS (VALUES
        ('business_owner', 'Właściciel biznesowy', ARRAY['agents.register','agents.registry_edit','audit.read',
            'lifecycle.submit','remediation.manage','evidence.manage']),
        ('cto', 'CTO / IT / CISO', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','audit.read','users.read','api_keys.manage','gateways.manage',
            'providers.manage','policies.manage','settings.edit','lifecycle.submit','lifecycle.approve_technical','incidents.manage',
            'incidents.close','evidence.manage','remediation.manage']),
        ('compliance', 'Compliance', ARRAY['audit.read','users.read','requirements.manage','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','incidents.manage','incidents.close']),
        ('cro', 'CRO', ARRAY['audit.read','users.read','lifecycle.approve_risk','risk.assess','incidents.manage','incidents.close',
            'kri.manage','remediation.manage']),
        ('ceo', 'CEO / zarząd', ARRAY['audit.read','risk.accept','decisions.record','lifecycle.approve_production','incidents.close']),
        ('risk_committee', 'Komitet Ryzyka', ARRAY['audit.read','lifecycle.approve_production','risk.accept','decisions.record']),
        ('board', 'Rada / komitet', ARRAY['board.read','board.question']),
        ('internal_audit', 'Audyt wewnętrzny', ARRAY['audit.read','users.read','internal_audit.read','board.read']),
        ('org_admin', 'Administrator organizacji', ARRAY['users.read','users.manage','users.manage_admins','settings.edit']),
        ('reviewer_bank', 'Recenzent nadzoru', ARRAY['oversight.decide'])
    )
    SELECT role_code, role_name, 'law_firm', unnest(perms) FROM law_firm
    UNION ALL
    SELECT role_code, role_name, 'bank', unnest(perms) FROM bank WHERE p_profile IN ('bank', 'enterprise');
$$;

DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN SELECT id, profile FROM tenants LOOP PERFORM seed_tenant_roles(r.id, r.profile); END LOOP;
END $$;

-- ── Incydenty ─────────────────────────────────────────────────────────────────────────────────────
-- złożony FK (tenant_id, agent_id) wymaga pary unikalnej na agents (users i evidence już ją mają)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agents_tenant_id_id_key') THEN
        ALTER TABLE agents ADD CONSTRAINT agents_tenant_id_id_key UNIQUE (tenant_id, id);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS incidents (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    seq                 INTEGER NOT NULL,                      -- numer w organizacji: INC-0001
    title               TEXT NOT NULL,
    description         TEXT,
    severity            TEXT NOT NULL CHECK (severity IN ('critical', 'major', 'minor')),
    kind                TEXT NOT NULL DEFAULT 'other'
                        CHECK (kind IN ('security', 'pii', 'availability', 'compliance', 'model_behaviour', 'cost', 'other')),
    status              TEXT NOT NULL DEFAULT 'open'
                        CHECK (status IN ('open', 'investigating', 'contained', 'closed', 'rejected')),
    system_id           UUID,
    agent_id            UUID,
    source              TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'kri_breach', 'oversight', 'gateway_event')),
    source_ref          TEXT,
    impact              TEXT,
    affected_count      INTEGER CHECK (affected_count IS NULL OR affected_count >= 0),
    root_cause          TEXT,
    detected_at         TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    contained_at        TIMESTAMPTZ,
    closed_at           TIMESTAMPTZ,
    owner_user_id       UUID,
    escalated_to        TEXT CHECK (escalated_to IS NULL OR escalated_to IN ('cro', 'ceo')),
    escalated_at        TIMESTAMPTZ,
    escalated_by        UUID REFERENCES users(id) ON DELETE SET NULL,
    closure_note        TEXT,
    closure_evidence_id UUID,
    closed_by           UUID REFERENCES users(id) ON DELETE SET NULL,
    contained_agent_id  UUID,                                  -- agent zawieszony z poziomu incydentu (do odwieszenia)
    created_by          UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, seq),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE SET NULL (system_id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE SET NULL (agent_id),
    FOREIGN KEY (tenant_id, contained_agent_id) REFERENCES agents(tenant_id, id) ON DELETE SET NULL (contained_agent_id),
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (owner_user_id),
    FOREIGN KEY (tenant_id, closure_evidence_id) REFERENCES evidence(tenant_id, id) ON DELETE SET NULL (closure_evidence_id)
);
CREATE INDEX IF NOT EXISTS incidents_open_idx ON incidents (tenant_id, status, severity, detected_at DESC);
CREATE INDEX IF NOT EXISTS incidents_source_idx ON incidents (tenant_id, source, source_ref);
ALTER TABLE incidents ENABLE ROW LEVEL SECURITY;
ALTER TABLE incidents FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'incidents' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON incidents USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS incident_events (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    incident_id   UUID NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('created', 'status', 'escalated', 'contained', 'released', 'updated', 'action', 'note')),
    from_status   TEXT,
    to_status     TEXT,
    note          TEXT,
    payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
    user_id       UUID REFERENCES users(id) ON DELETE SET NULL,
    user_name     TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, incident_id) REFERENCES incidents(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS incident_events_idx ON incident_events (tenant_id, incident_id, created_at);
ALTER TABLE incident_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE incident_events FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'incident_events' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON incident_events USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;

ALTER TABLE remediation_actions ADD COLUMN IF NOT EXISTS incident_id UUID;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'remediation_actions_incident_fkey') THEN
        ALTER TABLE remediation_actions ADD CONSTRAINT remediation_actions_incident_fkey
            FOREIGN KEY (tenant_id, incident_id) REFERENCES incidents(tenant_id, id) ON DELETE SET NULL (incident_id);
    END IF;
END $$;

-- ── KRI ───────────────────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS kris (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    code              TEXT NOT NULL CHECK (code IN ('blocked_ratio', 'pii_detections', 'cost_eur', 'error_ratio',
                                                   'oversight_pending_age_h', 'actions_overdue', 'evidence_expired',
                                                   'high_risk_without_validation')),
    name              TEXT NOT NULL,
    category          TEXT NOT NULL CHECK (category IN ('technical', 'compliance', 'risk')),
    scope             TEXT NOT NULL DEFAULT 'tenant' CHECK (scope IN ('tenant', 'system', 'agent')),
    scope_id          UUID,
    time_window       TEXT NOT NULL DEFAULT '24h' CHECK (time_window IN ('1h', '24h', '7d', '30d')),
    direction         TEXT NOT NULL DEFAULT 'above' CHECK (direction IN ('above', 'below')),
    warn_threshold    NUMERIC(14, 4),
    critical_threshold NUMERIC(14, 4),
    anomaly_factor    NUMERIC(6, 2) NOT NULL DEFAULT 3,          -- skok > k × mediana poprzednich okien
    anomaly_windows   INTEGER NOT NULL DEFAULT 7 CHECK (anomaly_windows BETWEEN 3 AND 30),
    anomaly_enabled   BOOLEAN NOT NULL DEFAULT true,
    auto_incident     BOOLEAN NOT NULL DEFAULT false,
    enabled           BOOLEAN NOT NULL DEFAULT true,
    is_default        BOOLEAN NOT NULL DEFAULT false,
    owner_user_id     UUID,
    last_value        NUMERIC(14, 4),
    last_status       TEXT CHECK (last_status IS NULL OR last_status IN ('ok', 'warn', 'critical')),
    last_computed_at  TIMESTAMPTZ,
    created_by        UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (owner_user_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS kris_default_idx ON kris (tenant_id, code) WHERE is_default;
ALTER TABLE kris ENABLE ROW LEVEL SECURITY;
ALTER TABLE kris FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'kris' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON kris USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS kri_values (
    id            BIGSERIAL PRIMARY KEY,
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    kri_id        UUID NOT NULL,
    computed_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    value         NUMERIC(14, 4) NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('ok', 'warn', 'critical')),
    FOREIGN KEY (tenant_id, kri_id) REFERENCES kris(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS kri_values_idx ON kri_values (tenant_id, kri_id, computed_at DESC);
ALTER TABLE kri_values ENABLE ROW LEVEL SECURITY;
ALTER TABLE kri_values FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'kri_values' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON kri_values USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS kri_breaches (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    kri_id          UUID NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'threshold' CHECK (kind IN ('threshold', 'anomaly')),
    level           TEXT NOT NULL CHECK (level IN ('warn', 'critical')),
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'resolved')),
    started_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ended_at        TIMESTAMPTZ,
    peak_value      NUMERIC(14, 4) NOT NULL,
    threshold       NUMERIC(14, 4),
    baseline        NUMERIC(14, 4),                            -- mediana poprzednich okien (anomalia)
    acknowledged_by UUID REFERENCES users(id) ON DELETE SET NULL,
    acknowledged_at TIMESTAMPTZ,
    resolved_by     UUID REFERENCES users(id) ON DELETE SET NULL,
    note            TEXT,
    incident_id     UUID,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, kri_id) REFERENCES kris(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, incident_id) REFERENCES incidents(tenant_id, id) ON DELETE SET NULL (incident_id)
);
CREATE INDEX IF NOT EXISTS kri_breaches_open_idx ON kri_breaches (tenant_id, status, started_at DESC);
ALTER TABLE kri_breaches ENABLE ROW LEVEL SECURITY;
ALTER TABLE kri_breaches FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'kri_breaches' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON kri_breaches USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;

GRANT SELECT, INSERT, UPDATE, DELETE ON incidents, incident_events, kris, kri_values, kri_breaches TO govai_app;
GRANT USAGE, SELECT ON SEQUENCE kri_values_id_seq TO govai_app;

COMMENT ON TABLE incidents IS 'Incydenty (etap 2a): waga, rodzaj, status z historią, eskalacja, zamknięcie z dowodem, containment agenta';
COMMENT ON TABLE kris IS 'Wskaźniki ryzyka KRI: kod, zakres, okno, progi, detektor anomalii; wartości w kri_values, naruszenia w kri_breaches';
