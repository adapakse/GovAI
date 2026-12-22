-- 048: Etap 2d — logowanie jednokrotne (OIDC, preset Entra ID) per organizacja i MFA TOTP dla kont z hasłem.
-- Decyzje Adama 22.12.2026: ogólne OIDC z presetem Entra; konfiguracja per organizacja, domeny e-mail kierują
-- logowanie do jej dostawcy; TOTP obowiązkowy dla super-admina, organizacja może go wymusić (security.require_mfa).
--
-- tenant_sso         — dostawca organizacji (jeden aktywny); sekret klienta zaszyfrowany (secret_box, AES-GCM),
--                      nigdy w odpowiedziach API.
-- tenant_sso_domains — domeny e-mail organizacji; domena globalnie unikalna (jedna organizacja), weryfikacja TXT.
--                      Odczyt przy logowaniu w platform_db (logowanie to dozwolony przypadek trybu platformy).
-- users.*            — MFA: sekret TOTP zaszyfrowany, ostatnio użyty krok (ochrona przed ponownym użyciem kodu),
--                      sso_exempt (konto awaryjne: hasło działa mimo wymuszonego SSO).
-- user_recovery_codes— kody zapasowe MFA (hash bcrypt, jednorazowe).
-- Idempotentna.

-- ── Uprawnienie ──────────────────────────────────────────────────────────────────────────────────────────────

INSERT INTO permissions (code, area, sort_order, reserved) VALUES ('sso.manage', 'administration', 90, false)
ON CONFLICT (code) DO UPDATE SET reserved = false;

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
            'incidents.manage','incidents.close','kri.manage',
            'decisions.record','threads.post','threads.independent_opinion','committees.manage','sso.manage']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage','lifecycle.submit','lifecycle.approve_technical','lifecycle.approve_production',
            'evidence.manage','remediation.manage','incidents.manage','threads.post','sso.manage']),
        ('compliance_officer', 'Compliance officer', ARRAY['audit.read','users.read','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','risk.assess','incidents.manage','incidents.close',
            'threads.post','threads.independent_opinion']),
        ('associate', 'Associate', ARRAY['agents.register','agents.registry_edit','oversight.decide','audit.read','lifecycle.submit',
            'evidence.manage','remediation.manage','threads.post']),
        ('reviewer', 'Recenzent', ARRAY['oversight.decide'])
    ),
    bank(role_code, role_name, perms) AS (VALUES
        ('business_owner', 'Właściciel biznesowy', ARRAY['agents.register','agents.registry_edit','audit.read',
            'lifecycle.submit','remediation.manage','evidence.manage','threads.post']),
        ('cto', 'CTO / IT / CISO', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','audit.read','users.read','api_keys.manage','gateways.manage',
            'providers.manage','policies.manage','settings.edit','lifecycle.submit','lifecycle.approve_technical','incidents.manage',
            'incidents.close','evidence.manage','remediation.manage','threads.post','sso.manage']),
        ('compliance', 'Compliance', ARRAY['audit.read','users.read','requirements.manage','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','incidents.manage','incidents.close',
            'threads.post','threads.independent_opinion']),
        ('cro', 'CRO', ARRAY['audit.read','users.read','lifecycle.approve_risk','risk.assess','incidents.manage','incidents.close',
            'kri.manage','remediation.manage','threads.post','threads.independent_opinion']),
        ('ceo', 'CEO / zarząd', ARRAY['audit.read','risk.accept','decisions.record','lifecycle.approve_production','incidents.close',
            'threads.post','committees.manage']),
        ('risk_committee', 'Komitet Ryzyka', ARRAY['audit.read','lifecycle.approve_production','risk.accept','decisions.record',
            'threads.post']),
        ('board', 'Rada / komitet', ARRAY['board.read','board.question']),
        ('internal_audit', 'Audyt wewnętrzny', ARRAY['audit.read','users.read','internal_audit.read','board.read',
            'threads.post','threads.independent_opinion']),
        ('org_admin', 'Administrator organizacji', ARRAY['users.read','users.manage','users.manage_admins','settings.edit',
            'committees.manage','sso.manage']),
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

-- ── Ustawienie organizacji: wymuszenie MFA dla kont z hasłem ───────────────────────────────────────────────────

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('security.require_mfa', 'false'::jsonb, 'bool', 'security',
        'Wymagaj drugiego składnika (MFA) dla kont z hasłem',
        'Konta logujące się hasłem muszą skonfigurować aplikację uwierzytelniającą (TOTP) i podawać kod przy każdym logowaniu. Konta logujące się przez SSO mają MFA u dostawcy tożsamości. Super-admin platformy ma MFA zawsze wymagane.',
        NULL, NULL, NULL)
ON CONFLICT (key) DO NOTHING;

-- ── MFA na kontach ───────────────────────────────────────────────────────────────────────────────────────────

ALTER TABLE users ADD COLUMN IF NOT EXISTS mfa_enabled               BOOLEAN NOT NULL DEFAULT false;
ALTER TABLE users ADD COLUMN IF NOT EXISTS mfa_totp_secret_encrypted TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS mfa_enrolled_at           TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS mfa_last_step             BIGINT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS sso_exempt                BOOLEAN NOT NULL DEFAULT false;

CREATE TABLE IF NOT EXISTS user_recovery_codes (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    user_id     UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash   TEXT NOT NULL,
    used_at     TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS user_recovery_codes_user_idx ON user_recovery_codes (user_id) WHERE used_at IS NULL;
ALTER TABLE user_recovery_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_recovery_codes FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'user_recovery_codes' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON user_recovery_codes
            USING (tenant_id = current_tenant_id() OR is_platform())
            WITH CHECK (tenant_id = current_tenant_id() OR is_platform());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON user_recovery_codes TO govai_app;

-- ── Konfiguracja SSO organizacji ─────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS tenant_sso (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id                UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    provider_kind            TEXT NOT NULL CHECK (provider_kind IN ('entra', 'oidc')),
    display_name             TEXT NOT NULL,
    entra_tenant_id          TEXT,                         -- preset Entra: issuer wyliczany z identyfikatora katalogu
    issuer                   TEXT NOT NULL,
    client_id                TEXT NOT NULL,
    client_secret_encrypted  TEXT,                         -- secret_box; NULL = klient publiczny (tylko PKCE)
    scopes                   TEXT NOT NULL DEFAULT 'openid email profile',
    email_claim              TEXT NOT NULL DEFAULT 'email',
    name_claim               TEXT NOT NULL DEFAULT 'name',
    groups_claim             TEXT,
    group_role_map           JSONB NOT NULL DEFAULT '{}'::jsonb,   -- {"<id grupy>": "<kod roli GOVai>"}
    default_role             TEXT NOT NULL DEFAULT 'associate',    -- rola konta zakładanego przy JIT
    enabled                  BOOLEAN NOT NULL DEFAULT false,
    enforce                  BOOLEAN NOT NULL DEFAULT false,       -- hasło zablokowane dla kont z domen (poza sso_exempt)
    jit_provisioning         BOOLEAN NOT NULL DEFAULT false,
    last_test_at             TIMESTAMPTZ,
    last_test_ok             BOOLEAN,
    last_test_error          TEXT,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at               TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id)
);
ALTER TABLE tenant_sso ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_sso FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'tenant_sso' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON tenant_sso
            USING (tenant_id = current_tenant_id() OR is_platform())
            WITH CHECK (tenant_id = current_tenant_id() OR is_platform());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON tenant_sso TO govai_app;

CREATE TABLE IF NOT EXISTS tenant_sso_domains (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id    UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    domain       TEXT NOT NULL CHECK (domain = lower(domain) AND domain ~ '^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$'),
    verify_token TEXT NOT NULL DEFAULT replace(gen_random_uuid()::text, '-', ''),
    verified     BOOLEAN NOT NULL DEFAULT false,
    verified_at  TIMESTAMPTZ,
    verified_by  TEXT,                                     -- 'dns' | e-mail super-admina (ręcznie)
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- Domena należy do jednej organizacji na całej platformie (RLS nie dotyczy indeksu unikalnego).
CREATE UNIQUE INDEX IF NOT EXISTS tenant_sso_domains_domain_key ON tenant_sso_domains (domain);
ALTER TABLE tenant_sso_domains ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_sso_domains FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'tenant_sso_domains' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON tenant_sso_domains
            USING (tenant_id = current_tenant_id() OR is_platform())
            WITH CHECK (tenant_id = current_tenant_id() OR is_platform());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON tenant_sso_domains TO govai_app;

-- Czy domena jest zajęta przez INNĄ organizację — wołane w kontekście organizacji przy dodawaniu domeny
-- (RLS ukrywa cudze wiersze, a indeks unikalny dałby tylko błąd). Zwraca wyłącznie bool, bez danych tamtej organizacji.
CREATE OR REPLACE FUNCTION sso_domain_taken(p_domain text) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public AS $$
    SELECT EXISTS (SELECT 1 FROM tenant_sso_domains WHERE domain = lower(p_domain)
                                                  AND tenant_id IS DISTINCT FROM current_tenant_id());
$$;
REVOKE ALL ON FUNCTION sso_domain_taken(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION sso_domain_taken(text) TO govai_app;

-- ── Sposób uwierzytelnienia sesji i dziennik logowań ─────────────────────────────────────────────────────────

-- amr sesji (pwd | mfa | sso) przenoszony z refresh tokenu do każdego access tokenu: wymuszenie MFA dotyczy
-- sesji hasłowych, sesja SSO ma MFA u dostawcy tożsamości.
ALTER TABLE refresh_tokens ADD COLUMN IF NOT EXISTS amr TEXT;

CREATE TABLE IF NOT EXISTS auth_events (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    user_id     UUID REFERENCES users(id) ON DELETE SET NULL,
    email       TEXT,
    method      TEXT NOT NULL CHECK (method IN ('password', 'mfa', 'recovery_code', 'sso', 'mfa_enroll', 'mfa_disable', 'mfa_reset')),
    result      TEXT NOT NULL CHECK (result IN ('ok', 'failed')),
    reason      TEXT,
    ip_address  TEXT,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS auth_events_tenant_time_idx ON auth_events (tenant_id, created_at DESC);
ALTER TABLE auth_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE auth_events FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'auth_events' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON auth_events
            USING (tenant_id = current_tenant_id() OR is_platform())
            WITH CHECK (tenant_id = current_tenant_id() OR is_platform());
    END IF;
END $$;
GRANT SELECT, INSERT ON auth_events TO govai_app;
