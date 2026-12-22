-- 047: Etap 2c „Dojrzałość kontroli” — wątki opinii i pytań przy obiektach, rejestr decyzji i zobowiązań,
-- komitety z widokiem mandatu i pakietami (plan: „Opinie i pytania”, „Zarząd i rada”; Ricardo CRO-02/03,
-- CEO-04, BOARD-01–07). Idempotentna.
--
-- Wątek (threads) wisi przy dowolnym obiekcie organizacji (object_type + object_id); posty (thread_posts) są
-- tylko dopisywane — poprawka to nowy post, jak w dzienniku audytu. Opinia niezależna ma stanowisko
-- (concur | qualified | dissent) i nie zmienia oceny obiektu. Pytanie rady (is_board_question) zadaje członek rady
-- (board.question), odpowiada zarząd, zamyka tylko rada.
-- Decyzje (decisions) to rejestr decyzji zarządczych poza cyklem życia systemów — bez edycji; korekta = nowa
-- decyzja z supersedes_id. Rejestr nie zastępuje uchwał organów. Zobowiązania (commitments) z decyzji albo
-- z odpowiedzi na pytanie rady, z terminem i dowodem zamknięcia.
-- Komitety: mandat, członkowie, bloki widoku i filtr systemów; pakiet komitetu = migawka (039) z committee_id.
-- Wątki i decyzje usuwa wyłącznie jawny reset danych demo (app.audit_purge, jak audit_log z 015).

-- ── Uprawnienia ─────────────────────────────────────────────────────────────────────────────────────────────

INSERT INTO permissions (code, area, sort_order, reserved) VALUES
    ('threads.post',                'governance', 84, false),
    ('threads.independent_opinion', 'governance', 85, false),
    ('committees.manage',           'governance', 86, false)
ON CONFLICT (code) DO UPDATE SET reserved = false;
UPDATE permissions SET reserved = false WHERE code IN ('decisions.record', 'board.read', 'board.question', 'internal_audit.read');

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
            'decisions.record','threads.post','threads.independent_opinion','committees.manage']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage','lifecycle.submit','lifecycle.approve_technical','lifecycle.approve_production',
            'evidence.manage','remediation.manage','incidents.manage','threads.post']),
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
            'incidents.close','evidence.manage','remediation.manage','threads.post']),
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
            'committees.manage']),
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

-- ── Niezmienność: wspólny trigger (wyjątek: reset demo z app.audit_purge) ──────────────────────────────────

CREATE OR REPLACE FUNCTION governance_immutable_trg() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF coalesce(current_setting('app.audit_purge', true), '') = 'on' THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION '% — usuwanie zabronione (047): %', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'insufficient_privilege';
END $$;

-- ── Komitety ──────────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS committees (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    mandate         TEXT NOT NULL CHECK (mandate IN ('risk', 'audit', 'ai_ethics', 'board', 'custom')),
    description     TEXT,
    member_ids      UUID[] NOT NULL DEFAULT '{}',
    chair_user_id   UUID,
    cadence         TEXT,
    blocks          TEXT[] NOT NULL DEFAULT '{}',
    system_filter   TEXT NOT NULL DEFAULT 'all' CHECK (system_filter IN ('all', 'high_risk')),
    is_default      BOOLEAN NOT NULL DEFAULT false,
    created_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, chair_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (chair_user_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS committees_default_uq ON committees (tenant_id, mandate) WHERE is_default;
ALTER TABLE committees ENABLE ROW LEVEL SECURITY;
ALTER TABLE committees FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'committees' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON committees USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;

-- Domyślne komitety wg profilu (posiew jak szablony bramek: przy utworzeniu organizacji i zmianie profilu).
-- Nazwy i częstotliwość w języku domyślnym organizacji (app_settings_values → app_settings → pl); słownik generowany
-- z api/i18n/locales/<locale>/governance.json (committee_defaults) — przy zmianie tłumaczeń zaktualizuj obie strony.
CREATE OR REPLACE FUNCTION tenant_default_locale(p_tenant uuid) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER AS $$
    SELECT CASE WHEN loc IN ('pl', 'en', 'de', 'it', 'es', 'fr', 'ro', 'ru', 'sl', 'hr', 'pt') THEN loc ELSE 'pl' END
      FROM (SELECT COALESCE(
                (SELECT v.value #>> '{}' FROM app_settings_values v WHERE v.tenant_id = p_tenant AND v.key = 'i18n.default_locale'),
                (SELECT s.value #>> '{}' FROM app_settings s WHERE s.key = 'i18n.default_locale'),
                'pl') AS loc) x
$$;
REVOKE ALL ON FUNCTION tenant_default_locale(uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION default_committee_names(p_locale text) RETURNS jsonb
LANGUAGE sql IMMUTABLE AS $$
    SELECT COALESCE(m -> p_locale, m -> 'pl') FROM (SELECT '{"pl":{"risk":"Komitet Ryzyka","audit":"Komitet Audytu","board_bank":"Rada Nadzorcza","board_law_firm":"Zarząd kancelarii","monthly":"miesięcznie","quarterly":"kwartalnie"},"en":{"risk":"Risk Committee","audit":"Audit Committee","board_bank":"Supervisory Board","board_law_firm":"Firm management board","monthly":"monthly","quarterly":"quarterly"},"de":{"risk":"Risikoausschuss","audit":"Prüfungsausschuss","board_bank":"Aufsichtsrat","board_law_firm":"Kanzleileitung","monthly":"monatlich","quarterly":"vierteljährlich"},"it":{"risk":"Comitato Rischi","audit":"Comitato per il Controllo","board_bank":"Consiglio di Sorveglianza","board_law_firm":"Direzione dello studio","monthly":"mensile","quarterly":"trimestrale"},"es":{"risk":"Comité de Riesgos","audit":"Comité de Auditoría","board_bank":"Consejo de Supervisión","board_law_firm":"Dirección del despacho","monthly":"mensual","quarterly":"trimestral"},"fr":{"risk":"Comité des risques","audit":"Comité d’audit","board_bank":"Conseil de surveillance","board_law_firm":"Direction du cabinet","monthly":"mensuel","quarterly":"trimestriel"},"ro":{"risk":"Comitetul de Risc","audit":"Comitetul de Audit","board_bank":"Consiliul de Supraveghere","board_law_firm":"Conducerea firmei","monthly":"lunar","quarterly":"trimestrial"},"ru":{"risk":"Комитет по рискам","audit":"Комитет по аудиту","board_bank":"Наблюдательный совет","board_law_firm":"Правление фирмы","monthly":"ежемесячно","quarterly":"ежеквартально"},"sl":{"risk":"Odbor za tveganja","audit":"Revizijski odbor","board_bank":"Nadzorni svet","board_law_firm":"Uprava pisarne","monthly":"mesečno","quarterly":"četrtletno"},"hr":{"risk":"Odbor za rizike","audit":"Revizijski odbor","board_bank":"Nadzorni odbor","board_law_firm":"Uprava ureda","monthly":"mjesečno","quarterly":"tromjesečno"},"pt":{"risk":"Comité de Risco","audit":"Comité de Auditoria","board_bank":"Conselho Geral e de Supervisão","board_law_firm":"Direção da sociedade","monthly":"mensal","quarterly":"trimestral"}}'::jsonb AS m) x
$$;

CREATE OR REPLACE FUNCTION seed_default_committees(p_tenant uuid, p_profile text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    n jsonb := default_committee_names(tenant_default_locale(p_tenant));
    all_names text[];
    all_cadences text[];
    board_key text := CASE WHEN p_profile IN ('bank', 'enterprise') THEN 'board_bank' ELSE 'board_law_firm' END;
    board_cadence text := CASE WHEN p_profile IN ('bank', 'enterprise') THEN 'quarterly' ELSE 'monthly' END;
BEGIN
    -- komitety domyślne z niezmienioną nazwą domyślną (w dowolnym języku) dostają nazwę nowego profilu i języka
    SELECT array_agg(DISTINCT v) INTO all_names
      FROM (SELECT '{"pl":{"risk":"Komitet Ryzyka","audit":"Komitet Audytu","board_bank":"Rada Nadzorcza","board_law_firm":"Zarząd kancelarii","monthly":"miesięcznie","quarterly":"kwartalnie"},"en":{"risk":"Risk Committee","audit":"Audit Committee","board_bank":"Supervisory Board","board_law_firm":"Firm management board","monthly":"monthly","quarterly":"quarterly"},"de":{"risk":"Risikoausschuss","audit":"Prüfungsausschuss","board_bank":"Aufsichtsrat","board_law_firm":"Kanzleileitung","monthly":"monatlich","quarterly":"vierteljährlich"},"it":{"risk":"Comitato Rischi","audit":"Comitato per il Controllo","board_bank":"Consiglio di Sorveglianza","board_law_firm":"Direzione dello studio","monthly":"mensile","quarterly":"trimestrale"},"es":{"risk":"Comité de Riesgos","audit":"Comité de Auditoría","board_bank":"Consejo de Supervisión","board_law_firm":"Dirección del despacho","monthly":"mensual","quarterly":"trimestral"},"fr":{"risk":"Comité des risques","audit":"Comité d’audit","board_bank":"Conseil de surveillance","board_law_firm":"Direction du cabinet","monthly":"mensuel","quarterly":"trimestriel"},"ro":{"risk":"Comitetul de Risc","audit":"Comitetul de Audit","board_bank":"Consiliul de Supraveghere","board_law_firm":"Conducerea firmei","monthly":"lunar","quarterly":"trimestrial"},"ru":{"risk":"Комитет по рискам","audit":"Комитет по аудиту","board_bank":"Наблюдательный совет","board_law_firm":"Правление фирмы","monthly":"ежемесячно","quarterly":"ежеквартально"},"sl":{"risk":"Odbor za tveganja","audit":"Revizijski odbor","board_bank":"Nadzorni svet","board_law_firm":"Uprava pisarne","monthly":"mesečno","quarterly":"četrtletno"},"hr":{"risk":"Odbor za rizike","audit":"Revizijski odbor","board_bank":"Nadzorni odbor","board_law_firm":"Uprava ureda","monthly":"mjesečno","quarterly":"tromjesečno"},"pt":{"risk":"Comité de Risco","audit":"Comité de Auditoria","board_bank":"Conselho Geral e de Supervisão","board_law_firm":"Direção da sociedade","monthly":"mensal","quarterly":"trimestral"}}'::jsonb AS m) x, jsonb_each(x.m) l, jsonb_each_text(l.value) e(k, v)
     WHERE e.k IN ('risk', 'audit', 'board_bank', 'board_law_firm');
    SELECT array_agg(DISTINCT v) INTO all_cadences
      FROM (SELECT '{"pl":{"risk":"Komitet Ryzyka","audit":"Komitet Audytu","board_bank":"Rada Nadzorcza","board_law_firm":"Zarząd kancelarii","monthly":"miesięcznie","quarterly":"kwartalnie"},"en":{"risk":"Risk Committee","audit":"Audit Committee","board_bank":"Supervisory Board","board_law_firm":"Firm management board","monthly":"monthly","quarterly":"quarterly"},"de":{"risk":"Risikoausschuss","audit":"Prüfungsausschuss","board_bank":"Aufsichtsrat","board_law_firm":"Kanzleileitung","monthly":"monatlich","quarterly":"vierteljährlich"},"it":{"risk":"Comitato Rischi","audit":"Comitato per il Controllo","board_bank":"Consiglio di Sorveglianza","board_law_firm":"Direzione dello studio","monthly":"mensile","quarterly":"trimestrale"},"es":{"risk":"Comité de Riesgos","audit":"Comité de Auditoría","board_bank":"Consejo de Supervisión","board_law_firm":"Dirección del despacho","monthly":"mensual","quarterly":"trimestral"},"fr":{"risk":"Comité des risques","audit":"Comité d’audit","board_bank":"Conseil de surveillance","board_law_firm":"Direction du cabinet","monthly":"mensuel","quarterly":"trimestriel"},"ro":{"risk":"Comitetul de Risc","audit":"Comitetul de Audit","board_bank":"Consiliul de Supraveghere","board_law_firm":"Conducerea firmei","monthly":"lunar","quarterly":"trimestrial"},"ru":{"risk":"Комитет по рискам","audit":"Комитет по аудиту","board_bank":"Наблюдательный совет","board_law_firm":"Правление фирмы","monthly":"ежемесячно","quarterly":"ежеквартально"},"sl":{"risk":"Odbor za tveganja","audit":"Revizijski odbor","board_bank":"Nadzorni svet","board_law_firm":"Uprava pisarne","monthly":"mesečno","quarterly":"četrtletno"},"hr":{"risk":"Odbor za rizike","audit":"Revizijski odbor","board_bank":"Nadzorni odbor","board_law_firm":"Uprava ureda","monthly":"mjesečno","quarterly":"tromjesečno"},"pt":{"risk":"Comité de Risco","audit":"Comité de Auditoria","board_bank":"Conselho Geral e de Supervisão","board_law_firm":"Direção da sociedade","monthly":"mensal","quarterly":"trimestral"}}'::jsonb AS m) x, jsonb_each(x.m) l, jsonb_each_text(l.value) e(k, v)
     WHERE e.k IN ('monthly', 'quarterly');
    UPDATE committees c
       SET name = CASE WHEN c.name = ANY(all_names) THEN n ->> CASE c.mandate WHEN 'risk' THEN 'risk' WHEN 'audit' THEN 'audit' ELSE board_key END ELSE c.name END,
           cadence = CASE WHEN c.cadence = ANY(all_cadences) THEN n ->> CASE c.mandate WHEN 'risk' THEN 'monthly' WHEN 'audit' THEN 'quarterly' ELSE board_cadence END ELSE c.cadence END,
           updated_at = NOW()
     WHERE c.tenant_id = p_tenant AND c.is_default AND c.mandate IN ('risk', 'audit', 'board')
       AND (c.name = ANY(all_names) OR c.cadence = ANY(all_cadences))
       AND (c.name, c.cadence) IS DISTINCT FROM (
           CASE WHEN c.name = ANY(all_names) THEN n ->> CASE c.mandate WHEN 'risk' THEN 'risk' WHEN 'audit' THEN 'audit' ELSE board_key END ELSE c.name END,
           CASE WHEN c.cadence = ANY(all_cadences) THEN n ->> CASE c.mandate WHEN 'risk' THEN 'monthly' WHEN 'audit' THEN 'quarterly' ELSE board_cadence END ELSE c.cadence END);
    IF p_profile IN ('bank', 'enterprise') THEN
        INSERT INTO committees (tenant_id, name, mandate, cadence, blocks, system_filter, is_default) VALUES
            (p_tenant, n ->> 'risk', 'risk', n ->> 'monthly',
             ARRAY['risks','incidents','kris','actions','decisions'], 'all', true),
            (p_tenant, n ->> 'audit', 'audit', n ->> 'quarterly',
             ARRAY['obligations','evidence','actions','incidents','regulatory','opinions'], 'all', true),
            (p_tenant, n ->> 'board_bank', 'board', n ->> 'quarterly',
             ARRAY['risks','incidents','kris','obligations','regulatory','decisions','opinions'], 'high_risk', true)
        ON CONFLICT DO NOTHING;
    ELSE
        INSERT INTO committees (tenant_id, name, mandate, cadence, blocks, system_filter, is_default) VALUES
            (p_tenant, n ->> 'board_law_firm', 'board', n ->> 'monthly',
             ARRAY['risks','incidents','kris','obligations','actions','regulatory','decisions','opinions'], 'all', true)
        ON CONFLICT DO NOTHING;
    END IF;
END $$;
REVOKE ALL ON FUNCTION seed_default_committees(uuid, text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION tenants_seed_committees_trg() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.profile IS DISTINCT FROM OLD.profile THEN
        PERFORM seed_default_committees(NEW.id, NEW.profile);
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS tenants_seed_committees ON tenants;
CREATE TRIGGER tenants_seed_committees AFTER INSERT OR UPDATE OF profile ON tenants
    FOR EACH ROW EXECUTE FUNCTION tenants_seed_committees_trg();

DO $$
DECLARE r RECORD;
BEGIN
    FOR r IN SELECT id, profile FROM tenants LOOP PERFORM seed_default_committees(r.id, r.profile); END LOOP;
END $$;

-- ── Wątki ─────────────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS threads (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    object_type           TEXT NOT NULL CHECK (object_type IN ('ai_system', 'risk', 'incident', 'obligation', 'evidence',
                              'lifecycle_request', 'snapshot', 'kri_breach', 'remediation_action', 'decision', 'committee')),
    object_id             UUID NOT NULL,
    system_id             UUID,                         -- system, którego dotyczy obiekt (filtr mandatu komitetu)
    kind                  TEXT NOT NULL CHECK (kind IN ('question', 'challenge', 'independent_opinion', 'comment')),
    is_board_question     BOOLEAN NOT NULL DEFAULT false,
    stance                TEXT CHECK (stance IS NULL OR stance IN ('concur', 'qualified', 'dissent')),
    title                 TEXT NOT NULL,
    status                TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'answered', 'closed')),
    addressed_to          TEXT,                         -- kod uprawnienia adresata (np. decisions.record = zarząd)
    addressed_user_id     UUID,
    addressed_committee_id UUID,
    due_date              DATE,
    reminder_sent_at      TIMESTAMPTZ,
    created_by            UUID REFERENCES users(id) ON DELETE SET NULL,
    created_by_name       TEXT,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_by             UUID REFERENCES users(id) ON DELETE SET NULL,
    closed_at             TIMESTAMPTZ,
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    CHECK (kind = 'independent_opinion' OR stance IS NULL),
    CHECK (kind <> 'independent_opinion' OR stance IS NOT NULL),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE SET NULL (system_id),
    FOREIGN KEY (tenant_id, addressed_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (addressed_user_id),
    FOREIGN KEY (tenant_id, addressed_committee_id) REFERENCES committees(tenant_id, id) ON DELETE SET NULL (addressed_committee_id)
);
CREATE INDEX IF NOT EXISTS threads_object_idx ON threads (tenant_id, object_type, object_id, created_at DESC);
CREATE INDEX IF NOT EXISTS threads_open_idx ON threads (tenant_id, status, due_date);
ALTER TABLE threads ENABLE ROW LEVEL SECURITY;
ALTER TABLE threads FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'threads' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON threads USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
-- status i przypomnienie się zmieniają; usunięcie wątku tylko przy resecie demo (kaskada usuwa posty)
DROP TRIGGER IF EXISTS threads_no_delete ON threads;
CREATE TRIGGER threads_no_delete BEFORE DELETE ON threads FOR EACH ROW EXECUTE FUNCTION governance_immutable_trg();

CREATE TABLE IF NOT EXISTS thread_posts (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    thread_id             UUID NOT NULL,
    author_id             UUID REFERENCES users(id) ON DELETE SET NULL,
    author_name           TEXT,
    author_role_snapshot  TEXT,                         -- uprawnienie, w którym pisał (np. board.question, decisions.record)
    body                  TEXT NOT NULL CHECK (char_length(body) BETWEEN 1 AND 8000),
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, thread_id) REFERENCES threads(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS thread_posts_idx ON thread_posts (tenant_id, thread_id, created_at);
ALTER TABLE thread_posts ENABLE ROW LEVEL SECURITY;
ALTER TABLE thread_posts FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'thread_posts' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON thread_posts USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT ON thread_posts TO govai_app;
REVOKE UPDATE, DELETE, TRUNCATE ON thread_posts FROM govai_app;

-- ── Decyzje i zobowiązania ─────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS decisions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    seq             INTEGER NOT NULL,                     -- DEC-0001 w organizacji
    title           TEXT NOT NULL,
    context         TEXT,
    recommendation  TEXT,
    alternatives    JSONB NOT NULL DEFAULT '[]'::jsonb,   -- [{title, note}]
    body            TEXT NOT NULL CHECK (body IN ('management', 'risk_committee', 'board', 'audit_committee')),
    committee_id    UUID,
    decided_at      DATE NOT NULL DEFAULT CURRENT_DATE,
    outcome         TEXT NOT NULL CHECK (outcome IN ('approved', 'rejected', 'deferred')),
    rationale       TEXT,
    related         JSONB NOT NULL DEFAULT '[]'::jsonb,   -- [{object_type, object_id}]
    system_id       UUID,                                 -- główny system (opcjonalnie; filtr i usuwanie z systemem)
    source_type     TEXT CHECK (source_type IS NULL OR source_type IN ('thread', 'incident', 'catalog_release', 'kri_breach', 'other')),
    source_id       UUID,
    supersedes_id   UUID,
    recorded_by     UUID REFERENCES users(id) ON DELETE SET NULL,
    recorded_by_name TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, seq),
    FOREIGN KEY (tenant_id, committee_id) REFERENCES committees(tenant_id, id) ON DELETE SET NULL (committee_id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE SET NULL (system_id),
    FOREIGN KEY (tenant_id, supersedes_id) REFERENCES decisions(tenant_id, id) ON DELETE SET NULL (supersedes_id)
);
CREATE INDEX IF NOT EXISTS decisions_idx ON decisions (tenant_id, decided_at DESC);
ALTER TABLE decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE decisions FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'decisions' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON decisions USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
-- decyzja jest niezmienna; wyjątek: klucze obce zerowane przy usunięciu powiązanego obiektu (ON DELETE SET NULL)
CREATE OR REPLACE FUNCTION decisions_immutable_trg() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF coalesce(current_setting('app.audit_purge', true), '') = 'on' THEN
        RETURN COALESCE(NEW, OLD);
    END IF;
    IF TG_OP = 'UPDATE'
       AND (to_jsonb(NEW) - 'committee_id' - 'system_id' - 'supersedes_id' - 'recorded_by')
         = (to_jsonb(OLD) - 'committee_id' - 'system_id' - 'supersedes_id' - 'recorded_by') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'decisions jest tylko dopisywane (047): % zabronione', TG_OP USING ERRCODE = 'insufficient_privilege';
END $$;
DROP TRIGGER IF EXISTS decisions_immutable ON decisions;
CREATE TRIGGER decisions_immutable BEFORE UPDATE OR DELETE ON decisions FOR EACH ROW EXECUTE FUNCTION decisions_immutable_trg();

CREATE TABLE IF NOT EXISTS commitments (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id           UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    title               TEXT NOT NULL,
    description         TEXT,
    decision_id         UUID,
    thread_id           UUID,
    owner_user_id       UUID,
    due_date            DATE,
    status              TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'in_progress', 'done', 'cancelled')),
    evidence_id         UUID,
    closure_note        TEXT,
    remediation_action_id UUID,
    overdue_notified_at TIMESTAMPTZ,
    created_by          UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    closed_at           TIMESTAMPTZ,
    closed_by           UUID REFERENCES users(id) ON DELETE SET NULL,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, decision_id) REFERENCES decisions(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, thread_id) REFERENCES threads(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (owner_user_id),
    FOREIGN KEY (tenant_id, evidence_id) REFERENCES evidence(tenant_id, id) ON DELETE SET NULL (evidence_id),
    FOREIGN KEY (tenant_id, remediation_action_id) REFERENCES remediation_actions(tenant_id, id) ON DELETE SET NULL (remediation_action_id)
);
CREATE INDEX IF NOT EXISTS commitments_open_idx ON commitments (tenant_id, status, due_date);
ALTER TABLE commitments ENABLE ROW LEVEL SECURITY;
ALTER TABLE commitments FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'commitments' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON commitments USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;

-- ── Pakiety komitetów: migawki z committee_id ──────────────────────────────────────────────────────────────

ALTER TABLE snapshots ADD COLUMN IF NOT EXISTS committee_id UUID;
DO $$ BEGIN
    ALTER TABLE snapshots DROP CONSTRAINT IF EXISTS snapshots_kind_check;
    ALTER TABLE snapshots ADD CONSTRAINT snapshots_kind_check
        CHECK (kind IN ('cro', 'compliance', 'cto', 'ceo', 'board', 'committee'));
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'snapshots_committee_fkey') THEN
        -- usunięcie komitetu nie kasuje jego pakietów: committee_id → NULL, nazwa zostaje w payloadzie
        ALTER TABLE snapshots ADD CONSTRAINT snapshots_committee_fkey
            FOREIGN KEY (tenant_id, committee_id) REFERENCES committees(tenant_id, id) ON DELETE SET NULL (committee_id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'snapshots_committee_kind_check') THEN
        ALTER TABLE snapshots ADD CONSTRAINT snapshots_committee_kind_check CHECK (kind = 'committee' OR committee_id IS NULL);
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS snapshots_committee_idx ON snapshots (tenant_id, committee_id, created_at DESC) WHERE committee_id IS NOT NULL;

-- ── KRI: zaległe zobowiązania (+ uzupełnienie z 045) ──────────────────────────────────────────────────────────────────────────────

DO $$ BEGIN
    IF to_regclass('public.kris') IS NOT NULL THEN
        ALTER TABLE kris DROP CONSTRAINT IF EXISTS kris_code_check;
        ALTER TABLE kris ADD CONSTRAINT kris_code_check CHECK (code IN (
            'blocked_ratio', 'pii_detections', 'cost_eur', 'error_ratio', 'oversight_pending_age_h', 'actions_overdue',
            'evidence_expired', 'high_risk_without_validation', 'providers_without_failover', 'commitments_overdue'));
        -- organizacje z już posianym zestawem domyślnym (posiew w pętli działa tylko przy pustej liście) dostają KRI
        -- dodane później: providers_without_failover (045 — tam uzupełnienia zabrakło) i commitments_overdue (047);
        -- nazwa w języku domyślnym organizacji (słownik z api/i18n/locales/<locale>/kris.json)
        INSERT INTO kris (tenant_id, code, name, category, time_window, direction, warn_threshold, critical_threshold,
                          anomaly_enabled, auto_incident, is_default)
        SELECT t.tenant_id, d.code,
               COALESCE('{"pl":{"providers_without_failover":"Agenci bez planu awaryjnego (dostawcy)","commitments_overdue":"Zaległe zobowiązania zarządu"},"en":{"providers_without_failover":"Agents without a failover plan (providers)","commitments_overdue":"Overdue management commitments"},"de":{"providers_without_failover":"Agenten ohne Failover-Plan (Anbieter)","commitments_overdue":"Überfällige Zusagen der Geschäftsleitung"},"it":{"providers_without_failover":"Agenti senza piano di failover (fornitori)","commitments_overdue":"Impegni della direzione scaduti"},"es":{"providers_without_failover":"Agentes sin plan de conmutación (proveedores)","commitments_overdue":"Compromisos de la dirección vencidos"},"fr":{"providers_without_failover":"Agents sans plan de bascule (fournisseurs)","commitments_overdue":"Engagements de la direction en retard"},"ro":{"providers_without_failover":"Agenți fără plan de comutare (furnizori)","commitments_overdue":"Angajamente ale conducerii întârziate"},"ru":{"providers_without_failover":"Агенты без плана переключения (провайдеры)","commitments_overdue":"Просроченные обязательства руководства"},"sl":{"providers_without_failover":"Agenti brez načrta preklopa (ponudniki)","commitments_overdue":"Zapadle zaveze uprave"},"hr":{"providers_without_failover":"Agenti bez plana prebacivanja (pružatelji)","commitments_overdue":"Zakašnjele obveze uprave"},"pt":{"providers_without_failover":"Agentes sem plano de comutação (fornecedores)","commitments_overdue":"Compromissos da direção em atraso"}}'::jsonb -> tenant_default_locale(t.tenant_id) ->> d.code,
                        '{"pl":{"providers_without_failover":"Agenci bez planu awaryjnego (dostawcy)","commitments_overdue":"Zaległe zobowiązania zarządu"},"en":{"providers_without_failover":"Agents without a failover plan (providers)","commitments_overdue":"Overdue management commitments"},"de":{"providers_without_failover":"Agenten ohne Failover-Plan (Anbieter)","commitments_overdue":"Überfällige Zusagen der Geschäftsleitung"},"it":{"providers_without_failover":"Agenti senza piano di failover (fornitori)","commitments_overdue":"Impegni della direzione scaduti"},"es":{"providers_without_failover":"Agentes sin plan de conmutación (proveedores)","commitments_overdue":"Compromisos de la dirección vencidos"},"fr":{"providers_without_failover":"Agents sans plan de bascule (fournisseurs)","commitments_overdue":"Engagements de la direction en retard"},"ro":{"providers_without_failover":"Agenți fără plan de comutare (furnizori)","commitments_overdue":"Angajamente ale conducerii întârziate"},"ru":{"providers_without_failover":"Агенты без плана переключения (провайдеры)","commitments_overdue":"Просроченные обязательства руководства"},"sl":{"providers_without_failover":"Agenti brez načrta preklopa (ponudniki)","commitments_overdue":"Zapadle zaveze uprave"},"hr":{"providers_without_failover":"Agenti bez plana prebacivanja (pružatelji)","commitments_overdue":"Zakašnjele obveze uprave"},"pt":{"providers_without_failover":"Agentes sem plano de comutação (fornecedores)","commitments_overdue":"Compromissos da direção em atraso"}}'::jsonb -> 'pl' ->> d.code),
               d.category, '24h', 'above', 1, 3, false, false, true
          FROM (SELECT DISTINCT tenant_id FROM kris WHERE is_default) t
         CROSS JOIN (VALUES ('providers_without_failover', 'technical'), ('commitments_overdue', 'risk')) d(code, category)
         WHERE NOT EXISTS (SELECT 1 FROM kris x WHERE x.tenant_id = t.tenant_id AND x.code = d.code AND x.is_default);
    END IF;
END $$;

COMMENT ON TABLE threads IS 'Wątki opinii i pytań przy obiektach organizacji (047); usuwanie tylko przy resecie demo';
COMMENT ON TABLE thread_posts IS 'Posty wątków — tylko dopisywane (047)';
COMMENT ON TABLE decisions IS 'Rejestr decyzji zarządczych (047) — nie zastępuje uchwał organów; bez edycji, korekta = supersedes_id';
COMMENT ON TABLE commitments IS 'Zobowiązania z decyzji i odpowiedzi na pytania rady (047)';
COMMENT ON TABLE committees IS 'Komitety: mandat, członkowie, bloki widoku, filtr systemów (047)';
