-- 037: Ocena i dowody (krok 1f przebudowy; plan Ricardo: COMP-02/04/05, CRO-03/05, BOARD-04).
--
-- Obowiązki systemu AI w trzech kolumnach: deklaracja właściciela (yes/partial/no/na), walidacja compliance
-- (pending/validated/rejected) i dowody. Biblioteka dowodów (pliki z wersjami, recenzją i datą ważności,
-- mapowane na wiele wymagań), działania naprawcze (jedna tabela zadań z właścicielem, terminem i zamknięciem
-- z uzasadnieniem) oraz rejestr ryzyk (prawdopodobieństwo × wpływ, postępowanie, akceptacja).
--
-- Jednostką oceny jest system AI (032), nie agent: wymagania wynikają z poziomu ryzyka systemu (max z komponentów).
-- Dotychczasowa samo-deklaracja agenta (agents.compliance_decl) zostaje jako źródło zastępcze, gdy system nie ma
-- własnej deklaracji — API czyta ją tylko do odczytu.
--
-- Dowody są dopisywane: nowa wersja zastępuje poprzednią (supersedes_id), nic nie jest usuwane — dowód powiązany
-- z decyzją akceptacji ma być trwały jak audyt. Plik w bazie (storage = 'db', limit evidence.max_file_mb);
-- magazyn obiektowy (Azure Blob, storage = 'blob') przez tę samą kolumnę storage_ref w kolejnym kroku.
--
-- Idempotentna (IF NOT EXISTS, CREATE OR REPLACE, DO $$).

-- ── Uprawnienia w szablonach ról kancelarii (katalog z 031 ma już kody assess.*) ─────────────────────────────────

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
            'compliance.validate','evidence.manage','remediation.manage','risk.assess','risk.accept']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage','lifecycle.submit','lifecycle.approve_technical','lifecycle.approve_production',
            'evidence.manage','remediation.manage']),
        ('compliance_officer', 'Compliance officer', ARRAY['audit.read','users.read','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','risk.assess']),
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
            'evidence.manage','remediation.manage']),
        ('compliance', 'Compliance', ARRAY['audit.read','users.read','requirements.manage','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage']),
        ('cro', 'CRO', ARRAY['audit.read','users.read','lifecycle.approve_risk','risk.assess','incidents.manage','remediation.manage']),
        ('ceo', 'CEO / zarząd', ARRAY['audit.read','risk.accept','decisions.record','lifecycle.approve_production']),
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

-- ── Parametr: limit pliku dowodu ──────────────────────────────────────────────────────────────────────────────────

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('evidence.max_file_mb', '20'::jsonb, 'number', 'compliance',
        'Maksymalny rozmiar pliku dowodu (MB)',
        'Dowody zgodności (dokumenty, wyniki testów) przechowywane w bibliotece dowodów systemu AI; większe pliki są odrzucane.',
        'MB', 1, 100)
ON CONFLICT (key) DO NOTHING;

-- ── Obowiązki systemu: deklaracja + walidacja ─────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS system_obligations (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id         UUID NOT NULL,
    requirement_id    UUID NOT NULL REFERENCES ai_act_requirements(id) ON DELETE CASCADE,
    declared_status   TEXT NOT NULL CHECK (declared_status IN ('yes', 'partial', 'no', 'na')),
    declared_note     TEXT,
    declared_by       UUID REFERENCES users(id) ON DELETE SET NULL,
    declared_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    validation_status TEXT NOT NULL DEFAULT 'pending' CHECK (validation_status IN ('pending', 'validated', 'rejected')),
    validation_note   TEXT,
    validated_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    validated_at      TIMESTAMPTZ,
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, system_id, requirement_id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);
ALTER TABLE system_obligations ENABLE ROW LEVEL SECURITY;
ALTER TABLE system_obligations FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'system_obligations' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON system_obligations USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON system_obligations TO govai_app;

-- ── Biblioteka dowodów ────────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS evidence (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id       UUID NOT NULL,
    title           TEXT NOT NULL,
    kind            TEXT NOT NULL DEFAULT 'document'
                    CHECK (kind IN ('document', 'test_result', 'policy', 'certificate', 'assessment', 'other')),
    description     TEXT,
    file_name       TEXT NOT NULL,
    mime_type       TEXT NOT NULL DEFAULT 'application/octet-stream',
    size_bytes      BIGINT NOT NULL CHECK (size_bytes >= 0),
    sha256          TEXT NOT NULL,
    storage         TEXT NOT NULL DEFAULT 'db' CHECK (storage IN ('db', 'blob')),
    storage_ref     TEXT,
    content         BYTEA,
    version         INTEGER NOT NULL DEFAULT 1,
    supersedes_id   UUID REFERENCES evidence(id) ON DELETE SET NULL,
    status          TEXT NOT NULL DEFAULT 'current' CHECK (status IN ('current', 'superseded', 'withdrawn')),
    valid_until     DATE,
    review_status   TEXT NOT NULL DEFAULT 'pending' CHECK (review_status IN ('pending', 'accepted', 'rejected')),
    review_note     TEXT,
    reviewed_by     UUID REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at     TIMESTAMPTZ,
    uploaded_by     UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS evidence_system_idx ON evidence (tenant_id, system_id, status);
ALTER TABLE evidence ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'evidence' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON evidence USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
-- bez DELETE: dowody są dopisywane (wersje, wycofanie), nigdy kasowane (REVOKE, bo ALTER DEFAULT PRIVILEGES daje ALL)
GRANT SELECT, INSERT, UPDATE ON evidence TO govai_app;
REVOKE DELETE, TRUNCATE ON evidence FROM govai_app;

CREATE TABLE IF NOT EXISTS evidence_requirements (
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    evidence_id     UUID NOT NULL,
    requirement_id  UUID NOT NULL REFERENCES ai_act_requirements(id) ON DELETE CASCADE,
    PRIMARY KEY (tenant_id, evidence_id, requirement_id),
    FOREIGN KEY (tenant_id, evidence_id) REFERENCES evidence(tenant_id, id) ON DELETE CASCADE
);
ALTER TABLE evidence_requirements ENABLE ROW LEVEL SECURITY;
ALTER TABLE evidence_requirements FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'evidence_requirements' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON evidence_requirements USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON evidence_requirements TO govai_app;

-- ── Działania naprawcze ───────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS remediation_actions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id       UUID NOT NULL,
    requirement_id  UUID REFERENCES ai_act_requirements(id) ON DELETE SET NULL,
    risk_id         UUID,
    title           TEXT NOT NULL,
    description     TEXT,
    severity        TEXT NOT NULL DEFAULT 'major' CHECK (severity IN ('critical', 'major', 'minor')),
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'done', 'cancelled')),
    source          TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('manual', 'gap', 'validation', 'risk', 'incident')),
    owner_user_id   UUID REFERENCES users(id) ON DELETE SET NULL,
    due_date        DATE,
    closure_note    TEXT,
    closed_by       UUID REFERENCES users(id) ON DELETE SET NULL,
    closed_at       TIMESTAMPTZ,
    created_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS remediation_actions_open_idx ON remediation_actions (tenant_id, status, due_date);
ALTER TABLE remediation_actions ENABLE ROW LEVEL SECURITY;
ALTER TABLE remediation_actions FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'remediation_actions' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON remediation_actions USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON remediation_actions TO govai_app;

-- ── Rejestr ryzyk ─────────────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS risks (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id       UUID NOT NULL,
    title           TEXT NOT NULL,
    description     TEXT,
    category        TEXT NOT NULL DEFAULT 'operational'
                    CHECK (category IN ('legal', 'operational', 'model', 'data', 'security', 'ethical', 'financial')),
    likelihood      SMALLINT NOT NULL CHECK (likelihood BETWEEN 1 AND 5),
    impact          SMALLINT NOT NULL CHECK (impact BETWEEN 1 AND 5),
    score           SMALLINT GENERATED ALWAYS AS (likelihood * impact) STORED,
    treatment       TEXT NOT NULL DEFAULT 'mitigate' CHECK (treatment IN ('accept', 'mitigate', 'transfer', 'avoid')),
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'mitigating', 'accepted', 'closed')),
    owner_user_id   UUID REFERENCES users(id) ON DELETE SET NULL,
    review_date     DATE,
    accepted_by     UUID REFERENCES users(id) ON DELETE SET NULL,
    accepted_at     TIMESTAMPTZ,
    acceptance_note TEXT,
    created_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);
ALTER TABLE risks ENABLE ROW LEVEL SECURITY;
ALTER TABLE risks FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'risks' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON risks USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON risks TO govai_app;

-- działanie naprawcze może wynikać z ryzyka (FK dopiero po utworzeniu tabeli risks)
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'remediation_actions_risk_fkey') THEN
        ALTER TABLE remediation_actions ADD CONSTRAINT remediation_actions_risk_fkey
            FOREIGN KEY (tenant_id, risk_id) REFERENCES risks(tenant_id, id) ON DELETE SET NULL;
    END IF;
END $$;

COMMENT ON TABLE system_obligations IS 'Obowiązki systemu AI: deklaracja właściciela i walidacja compliance per wymaganie AI Act (037)';
COMMENT ON TABLE evidence IS 'Biblioteka dowodów zgodności systemu AI: pliki z wersjami, recenzją i datą ważności; dopisywana, bez kasowania (037)';
COMMENT ON TABLE remediation_actions IS 'Działania naprawcze i zobowiązania systemu AI: właściciel, termin, ważność, zamknięcie z uzasadnieniem (037)';
COMMENT ON TABLE risks IS 'Rejestr ryzyk systemu AI: prawdopodobieństwo × wpływ, postępowanie, akceptacja (037)';
