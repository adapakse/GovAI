-- 031: Model uprawnień — fundament przebudowy (krok 1a planu z 18.12.2026).
--   permissions        — katalog uprawnień platformy (kod area.action), wspólny dla wszystkich organizacji
--   tenants.profile    — szablon ról organizacji: law_firm (dotychczasowe 5 ról), bank (role bankowe), enterprise
--   roles              — role organizacji (RLS); is_system = utworzone z szablonu; code = identyfikator stały
--   role_permissions   — uprawnienia roli
--   org_units          — jednostki organizacyjne (drzewo w ramach organizacji) do zakresu ról
--   user_roles         — przypisania ról użytkownikom (wiele na użytkownika), opcjonalnie w zakresie jednostki
--                        i z datą ważności (delegacje, zastępstwa)
-- Zgodność wsteczna: kolumna users.role zostaje; trigger utrzymuje w user_roles przypisanie roli systemowej
-- o kodzie równym users.role, więc konta tworzone po staremu (API, testy, seedy) dostają uprawnienia bez zmian
-- w kodzie wywołującym. Każda organizacja dostaje role law_firm (kody = wartości enum user_role), a profil
-- bank/enterprise dokłada swoje role. API sprawdza require_permission(...) = suma uprawnień aktywnych ról.
-- Idempotentna.

-- ── Katalog uprawnień ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS permissions (
    code        TEXT PRIMARY KEY,                 -- area.action, np. agents.register
    area        TEXT NOT NULL,
    sort_order  INT  NOT NULL DEFAULT 0,
    reserved    BOOLEAN NOT NULL DEFAULT false    -- zdefiniowane dla kolejnych kroków planu, jeszcze nieegzekwowane
);
GRANT SELECT ON permissions TO govai_app;

INSERT INTO permissions (code, area, sort_order, reserved) VALUES
    -- rejestr systemów AI / agentów
    ('agents.register',          'agents',      10, false),
    ('agents.registry_edit',     'agents',      11, false),
    ('agents.gateway_settings',  'agents',      12, false),
    ('agents.status',            'agents',      13, false),
    ('agents.delete',            'agents',      14, false),
    ('agents.transfer',          'agents',      15, false),
    ('budgets.edit',             'agents',      16, false),
    -- nadzór człowieka i dziennik
    ('oversight.decide',         'oversight',   20, false),
    ('audit.read',               'audit',       30, false),
    -- administracja organizacji
    ('users.read',               'admin',       39, false),
    ('users.manage',             'admin',       40, false),
    ('users.manage_admins',      'admin',       41, false),  -- tworzenie/zmiana kont administratorów (partner)
    ('api_keys.manage',          'admin',       42, false),
    ('gateways.manage',          'admin',       43, false),
    ('providers.manage',         'admin',       44, false),
    ('policies.manage',          'admin',       45, false),
    ('requirements.manage',      'admin',       46, false),
    ('requirements.delete',      'admin',       47, false),
    ('settings.edit',            'admin',       48, false),
    ('demo.manage',              'admin',       49, false),
    -- cykl życia i akceptacje (krok 1d)
    ('lifecycle.submit',                 'lifecycle', 60, true),
    ('lifecycle.approve_classification', 'lifecycle', 61, true),
    ('lifecycle.approve_technical',      'lifecycle', 62, true),
    ('lifecycle.approve_risk',           'lifecycle', 63, true),
    ('lifecycle.approve_production',     'lifecycle', 64, true),
    -- ocena, dowody, ryzyko (kroki 1f, 1g)
    ('compliance.validate',      'assess',      70, true),
    ('evidence.manage',          'assess',      71, true),
    ('remediation.manage',       'assess',      72, true),
    ('risk.assess',              'assess',      73, true),
    ('risk.accept',              'assess',      74, true),
    ('incidents.manage',         'control',     75, true),
    -- widoki zarządu i rady, audyt wewnętrzny
    ('decisions.record',         'executive',   80, true),
    ('board.read',               'board',       81, true),
    ('board.question',           'board',       82, true),
    ('internal_audit.read',      'board',       83, true)
ON CONFLICT (code) DO NOTHING;

-- ── Profil organizacji ────────────────────────────────────────────────────────
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS profile TEXT NOT NULL DEFAULT 'law_firm';
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'tenants_profile_check') THEN
        ALTER TABLE tenants ADD CONSTRAINT tenants_profile_check CHECK (profile IN ('law_firm', 'bank', 'enterprise'));
    END IF;
END $$;

-- ── Tabele organizacji ────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS org_units (
    id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    parent_id   UUID,
    code        TEXT NOT NULL,
    name        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, code),
    FOREIGN KEY (tenant_id, parent_id) REFERENCES org_units(tenant_id, id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS roles (
    id          UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    code        TEXT NOT NULL,                    -- stały identyfikator (partner, cro, board…)
    name        TEXT NOT NULL,                    -- nazwa wyświetlana (klucz i18n dla ról systemowych: roles.<code>)
    is_system   BOOLEAN NOT NULL DEFAULT false,   -- z szablonu profilu; nie do usunięcia
    template    TEXT,                             -- law_firm | bank | enterprise | NULL (własna)
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, code)
);

CREATE TABLE IF NOT EXISTS role_permissions (
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    role_id         UUID NOT NULL,
    permission_code TEXT NOT NULL REFERENCES permissions(code),
    PRIMARY KEY (tenant_id, role_id, permission_code),
    FOREIGN KEY (tenant_id, role_id) REFERENCES roles(tenant_id, id) ON DELETE CASCADE
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'users_tenant_id_id_key') THEN
        ALTER TABLE users ADD CONSTRAINT users_tenant_id_id_key UNIQUE (tenant_id, id);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS user_roles (
    id           UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id    UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    user_id      UUID NOT NULL,
    role_id      UUID NOT NULL,
    org_unit_id  UUID,                            -- NULL = cała organizacja
    valid_from   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    valid_to     TIMESTAMPTZ,                     -- delegacja / zastępstwo z datą końca
    granted_by   UUID,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    FOREIGN KEY (tenant_id, user_id)     REFERENCES users(tenant_id, id)     ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, role_id)     REFERENCES roles(tenant_id, id)     ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, org_unit_id) REFERENCES org_units(tenant_id, id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS user_roles_unique
    ON user_roles (tenant_id, user_id, role_id, COALESCE(org_unit_id, '00000000-0000-0000-0000-000000000000'::uuid));
CREATE INDEX IF NOT EXISTS idx_user_roles_user ON user_roles (tenant_id, user_id);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['org_units', 'roles', 'role_permissions', 'user_roles'] LOOP
        -- usunięcie organizacji (panel platformy, sprzątanie testów) zabiera jej role i przypisania
        EXECUTE format('ALTER TABLE %I DROP CONSTRAINT IF EXISTS %I', t, t || '_tenant_id_fkey');
        EXECUTE format('ALTER TABLE %I ADD CONSTRAINT %I FOREIGN KEY (tenant_id) REFERENCES tenants(id) ON DELETE CASCADE',
                       t, t || '_tenant_id_fkey');
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                          USING (tenant_id = current_tenant_id() OR is_platform())
                          WITH CHECK (tenant_id = current_tenant_id() OR is_platform())$p$, t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO govai_app', t);
    END LOOP;
END $$;

-- ── Szablony ról ──────────────────────────────────────────────────────────────
-- Role law_firm = dotychczasowe role (kody = user_role) z uprawnieniami równymi dzisiejszym kontrolom require_role.
-- Każda organizacja dostaje je zawsze (zgodność wsteczna); profil bank dokłada role bankowe z planu.
CREATE OR REPLACE FUNCTION role_template_permissions(p_profile text)
RETURNS TABLE (role_code text, role_name text, template text, permission_code text)
LANGUAGE sql IMMUTABLE AS $$
    WITH law_firm(role_code, role_name, perms) AS (VALUES
        ('partner', 'Partner', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','oversight.decide','audit.read','users.read','users.manage',
            'users.manage_admins','api_keys.manage','gateways.manage','providers.manage','policies.manage',
            'requirements.manage','requirements.delete','demo.manage']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage']),
        ('compliance_officer', 'Compliance officer', ARRAY['audit.read','users.read']),
        ('associate', 'Associate', ARRAY['agents.register','agents.registry_edit','oversight.decide','audit.read']),
        ('reviewer', 'Recenzent', ARRAY['oversight.decide'])
    ),
    bank(role_code, role_name, perms) AS (VALUES
        ('business_owner', 'Właściciel biznesowy', ARRAY['agents.register','agents.registry_edit','audit.read',
            'lifecycle.submit','remediation.manage']),
        ('cto', 'CTO / IT / CISO', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','audit.read','users.read','api_keys.manage','gateways.manage',
            'providers.manage','policies.manage','settings.edit','lifecycle.approve_technical','incidents.manage']),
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

-- Tworzy (uzupełnia) role systemowe organizacji wg jej profilu. SECURITY DEFINER: woła ją trigger na tenants
-- i backfill — poza kontekstem organizacji (RLS omija właściciel funkcji, govai).
CREATE OR REPLACE FUNCTION seed_tenant_roles(p_tenant uuid, p_profile text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    INSERT INTO roles (tenant_id, code, name, is_system, template)
    SELECT DISTINCT p_tenant, role_code, role_name, true, template
      FROM role_template_permissions(p_profile)
    ON CONFLICT (tenant_id, code) DO NOTHING;

    INSERT INTO role_permissions (tenant_id, role_id, permission_code)
    SELECT p_tenant, r.id, tp.permission_code
      FROM role_template_permissions(p_profile) tp
      JOIN roles r ON r.tenant_id = p_tenant AND r.code = tp.role_code AND r.is_system
    ON CONFLICT DO NOTHING;
END $$;

CREATE OR REPLACE FUNCTION tenants_seed_roles_trg() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    PERFORM seed_tenant_roles(NEW.id, NEW.profile);
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS tenants_seed_roles ON tenants;
CREATE TRIGGER tenants_seed_roles AFTER INSERT OR UPDATE OF profile ON tenants
    FOR EACH ROW EXECUTE FUNCTION tenants_seed_roles_trg();

-- Synchronizacja users.role → user_roles (rola systemowa o kodzie = users.role, zakres: cała organizacja).
-- Poprzednie przypisanie roli systemowej law_firm bez zakresu jest zastępowane; role dodatkowe zostają.
CREATE OR REPLACE FUNCTION users_sync_legacy_role_trg() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    v_role uuid;
BEGIN
    IF NEW.tenant_id IS NULL THEN RETURN NEW; END IF;
    PERFORM seed_tenant_roles(NEW.tenant_id, (SELECT profile FROM tenants WHERE id = NEW.tenant_id));
    SELECT id INTO v_role FROM roles WHERE tenant_id = NEW.tenant_id AND code = NEW.role::text AND is_system;
    IF v_role IS NULL THEN RETURN NEW; END IF;
    IF TG_OP = 'UPDATE' AND OLD.role IS DISTINCT FROM NEW.role THEN
        DELETE FROM user_roles ur USING roles r
         WHERE ur.tenant_id = NEW.tenant_id AND ur.user_id = NEW.id AND ur.org_unit_id IS NULL
           AND r.tenant_id = ur.tenant_id AND r.id = ur.role_id AND r.is_system AND r.template = 'law_firm'
           AND r.code = OLD.role::text;
    END IF;
    INSERT INTO user_roles (tenant_id, user_id, role_id, org_unit_id)
    VALUES (NEW.tenant_id, NEW.id, v_role, NULL)
    ON CONFLICT DO NOTHING;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS users_sync_legacy_role ON users;
CREATE TRIGGER users_sync_legacy_role AFTER INSERT OR UPDATE OF role ON users
    FOR EACH ROW EXECUTE FUNCTION users_sync_legacy_role_trg();

-- ── Backfill istniejących organizacji i użytkowników ──────────────────────────
DO $$
DECLARE
    r record;
BEGIN
    FOR r IN SELECT id, profile FROM tenants LOOP
        PERFORM seed_tenant_roles(r.id, r.profile);
    END LOOP;
    INSERT INTO user_roles (tenant_id, user_id, role_id, org_unit_id)
    SELECT u.tenant_id, u.id, ro.id, NULL
      FROM users u JOIN roles ro ON ro.tenant_id = u.tenant_id AND ro.code = u.role::text AND ro.is_system
     WHERE u.tenant_id IS NOT NULL
    ON CONFLICT DO NOTHING;
END $$;

-- Uprawnienia użytkownika (suma aktywnych ról; wywoływane przez API w kontekście platformy przy weryfikacji tokenu).
CREATE OR REPLACE FUNCTION user_permissions(p_user uuid)
RETURNS TABLE (permission_code text) LANGUAGE sql STABLE AS $$
    SELECT DISTINCT rp.permission_code
      FROM user_roles ur
      JOIN role_permissions rp ON rp.tenant_id = ur.tenant_id AND rp.role_id = ur.role_id
     WHERE ur.user_id = p_user
       AND ur.valid_from <= NOW() AND (ur.valid_to IS NULL OR ur.valid_to > NOW());
$$;
GRANT EXECUTE ON FUNCTION user_permissions(uuid) TO govai_app;
GRANT EXECUTE ON FUNCTION role_template_permissions(text) TO govai_app;
