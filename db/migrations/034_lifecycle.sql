-- 034: Cykl życia systemu AI z akceptacjami — krok 1d przebudowy (plan z 18.12.2026, decyzje: organ domyślny
-- „Komitet Ryzyka”, kworum 1, maker–checker po tożsamości, flaga allow_self_approval dla demo).
--   ai_systems.lifecycle_stage  — proposed | assessment | pilot | production | rejected | retired (obok statusu operacyjnego)
--   tenants.lifecycle_enforced  — czy bramka egzekwuje etapy (domyślnie NIE: istniejący klienci bez zmian)
--   tenants.allow_self_approval — demo: ta sama osoba może złożyć i zatwierdzić (prezentacje)
--   api_keys.pilot              — klucz pilotażowy: jedyny, którym etap „pilot” przyjmuje ruch
--   approval_templates          — bramki akceptacji per organizacja, poziom ryzyka i etap docelowy (z szablonu profilu)
--   approval_requests           — wniosek o przejście do etapu, z migawką bramek i ich stanem
--   approval_decisions          — decyzje przy bramkach (tylko dopisywanie)
-- Istniejące systemy dostają etap production z adnotacją legacy_unapproved (przeniesione bez akceptacji).
-- Nowe systemy: API tworzy proposed; agent rejestrowany po staremu dostaje system proposed tylko w organizacji
-- z egzekwowaniem, inaczej production (zgodność wsteczna). Idempotentna.

ALTER TABLE tenants ADD COLUMN IF NOT EXISTS lifecycle_enforced  BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS allow_self_approval BOOLEAN NOT NULL DEFAULT false;
UPDATE tenants SET allow_self_approval = true WHERE is_demo AND NOT allow_self_approval;

ALTER TABLE ai_systems ADD COLUMN IF NOT EXISTS lifecycle_stage TEXT NOT NULL DEFAULT 'production';
ALTER TABLE ai_systems ADD COLUMN IF NOT EXISTS lifecycle_note  TEXT;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ai_systems_lifecycle_stage_check') THEN
        ALTER TABLE ai_systems ADD CONSTRAINT ai_systems_lifecycle_stage_check
            CHECK (lifecycle_stage IN ('proposed', 'assessment', 'pilot', 'production', 'rejected', 'retired'));
    END IF;
END $$;
-- systemy istniejące przed tą migracją: produkcja bez akceptacji (adnotacja do przeglądu)
-- (system zatwierdzony przez wniosek dostaje note = 'approved:<id>', więc ponowne uruchomienie go nie dotknie)
UPDATE ai_systems SET lifecycle_note = 'legacy_unapproved'
 WHERE lifecycle_stage = 'production' AND lifecycle_note IS NULL;
UPDATE ai_systems SET lifecycle_stage = 'retired' WHERE status = 'retired' AND lifecycle_stage <> 'retired';

ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS pilot BOOLEAN NOT NULL DEFAULT false;

-- Ustawienia cyklu życia organizacji czytane poza RLS tabeli tenants (API w kontekście organizacji, bramka).
CREATE OR REPLACE FUNCTION tenant_lifecycle_settings(p_tenant uuid)
RETURNS TABLE (lifecycle_enforced boolean, allow_self_approval boolean)
LANGUAGE sql STABLE SECURITY DEFINER AS $$
    SELECT coalesce(t.lifecycle_enforced, false), coalesce(t.allow_self_approval, false)
      FROM tenants t WHERE t.id = p_tenant
$$;
GRANT EXECUTE ON FUNCTION tenant_lifecycle_settings(uuid) TO govai_app;

-- Zmiana ustawień cyklu życia organizacji z API (settings.edit); NULL = bez zmiany.
CREATE OR REPLACE FUNCTION set_tenant_lifecycle_settings(p_tenant uuid, p_enforced boolean, p_self_approval boolean)
RETURNS TABLE (lifecycle_enforced boolean, allow_self_approval boolean)
LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF p_tenant IS DISTINCT FROM current_tenant_id() AND NOT is_platform() THEN
        RAISE EXCEPTION 'lifecycle settings: tenant mismatch' USING ERRCODE = '42501';
    END IF;
    UPDATE tenants t
       SET lifecycle_enforced  = coalesce(p_enforced, t.lifecycle_enforced),
           allow_self_approval = coalesce(p_self_approval, t.allow_self_approval)
     WHERE t.id = p_tenant;
    RETURN QUERY SELECT t.lifecycle_enforced, t.allow_self_approval FROM tenants t WHERE t.id = p_tenant;
END $$;
GRANT EXECUTE ON FUNCTION set_tenant_lifecycle_settings(uuid, boolean, boolean) TO govai_app;

-- ── Tabele akceptacji ────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS approval_templates (
    id            UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    risk_level    risk_level NOT NULL,
    target_stage  TEXT NOT NULL CHECK (target_stage IN ('pilot', 'production')),
    gates         JSONB NOT NULL DEFAULT '[]',   -- [{gate, permission, min_approvals}]
    blocked       BOOLEAN NOT NULL DEFAULT false, -- etap niedostępny (ryzyko niedopuszczalne)
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, risk_level, target_stage)
);

CREATE TABLE IF NOT EXISTS approval_requests (
    id                UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id         UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id         UUID NOT NULL,
    target_stage      TEXT NOT NULL CHECK (target_stage IN ('pilot', 'production')),
    status            TEXT NOT NULL DEFAULT 'pending'
                      CHECK (status IN ('pending', 'approved', 'rejected', 'returned', 'cancelled')),
    requested_by      UUID,
    passport_version  INTEGER NOT NULL,
    risk_level        risk_level NOT NULL,
    gates             JSONB NOT NULL DEFAULT '[]',   -- migawka szablonu + stan: [{gate, permission, min_approvals, approvals, status}]
    note              TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at        TIMESTAMPTZ,
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_approval_requests_system ON approval_requests (tenant_id, system_id, created_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS approval_requests_one_pending
    ON approval_requests (tenant_id, system_id) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS approval_decisions (
    id          BIGSERIAL PRIMARY KEY,
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    request_id  UUID NOT NULL,
    gate        TEXT NOT NULL,
    user_id     UUID,
    user_email  TEXT,
    decision    TEXT NOT NULL CHECK (decision IN ('approve', 'reject', 'return', 'reservation')),
    comment     TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (tenant_id, request_id) REFERENCES approval_requests(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_approval_decisions_request ON approval_decisions (tenant_id, request_id, created_at);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['approval_templates', 'approval_requests', 'approval_decisions'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                          USING (tenant_id = current_tenant_id() OR is_platform())
                          WITH CHECK (tenant_id = current_tenant_id() OR is_platform())$p$, t);
    END LOOP;
    GRANT SELECT, INSERT, UPDATE, DELETE ON approval_templates TO govai_app;
    GRANT SELECT, INSERT, UPDATE ON approval_requests TO govai_app;
    GRANT SELECT, INSERT ON approval_decisions TO govai_app;          -- decyzje tylko dopisywane
    GRANT USAGE, SELECT ON SEQUENCE approval_decisions_id_seq TO govai_app;
END $$;

-- ── Szablony bramek wg profilu organizacji ───────────────────────────────────
-- law_firm: lekka ścieżka — akceptacja techniczna (IT) na pilota i produkcję dla każdego ryzyka.
-- bank (plan 18.12): minimalne — IT; ograniczone — klasyfikacja (Compliance) + IT, produkcja: organ z mandatu;
--   wysokie — klasyfikacja + IT + ocena ryzyka (CRO), produkcja: Komitet Ryzyka; niedopuszczalne — brak pilota i produkcji.
CREATE OR REPLACE FUNCTION approval_template_gates(p_profile text, p_risk risk_level, p_stage text)
RETURNS TABLE (gates jsonb, blocked boolean) LANGUAGE sql IMMUTABLE AS $$
    WITH g AS (
        SELECT jsonb_build_object('gate', 'classification', 'permission', 'lifecycle.approve_classification', 'min_approvals', 1) AS classification,
               jsonb_build_object('gate', 'technical',      'permission', 'lifecycle.approve_technical',      'min_approvals', 1) AS technical,
               jsonb_build_object('gate', 'risk',           'permission', 'lifecycle.approve_risk',           'min_approvals', 1) AS risk,
               jsonb_build_object('gate', 'production',     'permission', 'lifecycle.approve_production',     'min_approvals', 1) AS production
    )
    SELECT CASE
             WHEN p_risk = 'unacceptable' THEN '[]'::jsonb
             WHEN p_profile NOT IN ('bank', 'enterprise') THEN jsonb_build_array(technical)
             WHEN p_stage = 'pilot' AND p_risk = 'minimal' THEN jsonb_build_array(technical)
             WHEN p_stage = 'pilot' AND p_risk = 'limited' THEN jsonb_build_array(classification, technical)
             WHEN p_stage = 'pilot' THEN jsonb_build_array(classification, technical, risk)
             WHEN p_risk = 'minimal' THEN jsonb_build_array(technical)
             ELSE jsonb_build_array(production)
           END,
           p_risk = 'unacceptable'
      FROM g
$$;

CREATE OR REPLACE FUNCTION seed_approval_templates(p_tenant uuid, p_profile text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    r risk_level; s text;
BEGIN
    FOREACH r IN ARRAY ARRAY['minimal', 'limited', 'high', 'unacceptable']::risk_level[] LOOP
        FOREACH s IN ARRAY ARRAY['pilot', 'production'] LOOP
            INSERT INTO approval_templates (tenant_id, risk_level, target_stage, gates, blocked)
            SELECT p_tenant, r, s, g.gates, g.blocked FROM approval_template_gates(p_profile, r, s) g
            ON CONFLICT (tenant_id, risk_level, target_stage) DO NOTHING;
        END LOOP;
    END LOOP;
END $$;

CREATE OR REPLACE FUNCTION tenants_seed_approval_templates_trg() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    PERFORM seed_approval_templates(NEW.id, NEW.profile);
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS tenants_seed_approval_templates ON tenants;
CREATE TRIGGER tenants_seed_approval_templates AFTER INSERT ON tenants
    FOR EACH ROW EXECUTE FUNCTION tenants_seed_approval_templates_trg();

DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT id, profile FROM tenants LOOP PERFORM seed_approval_templates(r.id, r.profile); END LOOP;
END $$;

-- ── Uprawnienia cyklu życia w szablonie law_firm (031 miał je tylko w bank) ──
CREATE OR REPLACE FUNCTION role_template_permissions(p_profile text)
RETURNS TABLE (role_code text, role_name text, template text, permission_code text)
LANGUAGE sql IMMUTABLE AS $$
    WITH law_firm(role_code, role_name, perms) AS (VALUES
        ('partner', 'Partner', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','oversight.decide','audit.read','users.read','users.manage',
            'users.manage_admins','api_keys.manage','gateways.manage','providers.manage','policies.manage',
            'requirements.manage','requirements.delete','demo.manage',
            'lifecycle.submit','lifecycle.approve_classification','lifecycle.approve_technical','lifecycle.approve_risk',
            'lifecycle.approve_production']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage','lifecycle.submit','lifecycle.approve_technical','lifecycle.approve_production']),
        ('compliance_officer', 'Compliance officer', ARRAY['audit.read','users.read','lifecycle.approve_classification']),
        ('associate', 'Associate', ARRAY['agents.register','agents.registry_edit','oversight.decide','audit.read','lifecycle.submit']),
        ('reviewer', 'Recenzent', ARRAY['oversight.decide'])
    ),
    bank(role_code, role_name, perms) AS (VALUES
        ('business_owner', 'Właściciel biznesowy', ARRAY['agents.register','agents.registry_edit','audit.read',
            'lifecycle.submit','remediation.manage']),
        ('cto', 'CTO / IT / CISO', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','audit.read','users.read','api_keys.manage','gateways.manage',
            'providers.manage','policies.manage','settings.edit','lifecycle.submit','lifecycle.approve_technical','incidents.manage']),
        ('compliance', 'Compliance', ARRAY['audit.read','users.read','requirements.manage','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage']),
        ('cro', 'CRO', ARRAY['audit.read','users.read','lifecycle.approve_risk','risk.assess','incidents.manage']),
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

-- dopisanie nowych uprawnień do już istniejących ról systemowych (seed_tenant_roles jest idempotentny)
DO $$
DECLARE r record;
BEGIN
    FOR r IN SELECT id, profile FROM tenants LOOP PERFORM seed_tenant_roles(r.id, r.profile); END LOOP;
END $$;

-- ── System 1:1 z agenta: etap zależny od egzekwowania w organizacji ──────────
CREATE OR REPLACE FUNCTION ensure_ai_system_for_agent(p_agent uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    a agents%ROWTYPE;
    v_system uuid;
    v_enforced boolean;
BEGIN
    SELECT * INTO a FROM agents WHERE id = p_agent;
    IF a.id IS NULL OR a.tenant_id IS NULL THEN RETURN NULL; END IF;
    IF a.ai_system_id IS NOT NULL THEN RETURN a.ai_system_id; END IF;
    SELECT lifecycle_enforced INTO v_enforced FROM tenant_lifecycle_settings(a.tenant_id);
    INSERT INTO ai_systems (tenant_id, name, description, owner_name, owner_email, owner_user_id,
                            status, lifecycle_stage, created_by, created_at)
    VALUES (a.tenant_id, a.name, a.description, a.owner_name, a.owner_email, a.owner_user_id,
            CASE WHEN a.status = 'retired' THEN 'retired' ELSE 'active' END,
            CASE WHEN a.status = 'retired' THEN 'retired' WHEN coalesce(v_enforced, false) THEN 'proposed' ELSE 'production' END,
            a.created_by, a.created_at)
    RETURNING id INTO v_system;
    UPDATE agents SET ai_system_id = v_system WHERE id = a.id;
    INSERT INTO ai_system_versions (tenant_id, system_id, version, snapshot, changed_fields, note)
    VALUES (a.tenant_id, v_system, 1, ai_system_snapshot(v_system), '{}', 'created_from_agent');
    RETURN v_system;
END $$;

-- Czy agent może przyjmować ruch w świetle cyklu życia (bramka hostowana i pakiet LGW).
CREATE OR REPLACE FUNCTION agent_lifecycle_gate(p_agent uuid)
RETURNS TABLE (lifecycle_stage text, lifecycle_enforced boolean)
LANGUAGE sql STABLE SECURITY DEFINER AS $$
    SELECT coalesce(s.lifecycle_stage, 'production'), coalesce(ls.lifecycle_enforced, false)
      FROM agents a
      LEFT JOIN ai_systems s ON s.id = a.ai_system_id
      LEFT JOIN LATERAL tenant_lifecycle_settings(a.tenant_id) ls ON true
     WHERE a.id = p_agent
$$;
GRANT EXECUTE ON FUNCTION agent_lifecycle_gate(uuid) TO govai_app;
