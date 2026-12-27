-- 032: System AI i paszport — krok 1b przebudowy (plan z 18.12.2026, decyzja: osobna tabela, agenci jako komponenty).
--   ai_systems          — jedno zastosowanie AI w jednym procesie biznesowym: właściciel, jednostka, jurysdykcje,
--                         pola zastosowania (rola AI Act, podstawa wysokiego ryzyka, interakcja z osobami,
--                         generowanie treści, autonomia, data wprowadzenia). Relacja: system 1 : N agentów;
--                         system może nie mieć agenta (np. Copilot kupiony jako usługa) — wtedy bramka go nie widzi.
--   agents.ai_system_id — komponent systemu (złożony FK w organizacji).
--   ai_system_versions  — wersje paszportu (migawka JSONB + lista zmienionych pól); podstawa dla „istotnej zmiany”
--                         w cyklu życia (krok 1d) i dla ponownej oceny po zmianie prawa (krok 1h).
--   tenants.jurisdictions — domyślne jurysdykcje organizacji (kody: EU, PL, …); system dziedziczy, gdy ma pustą listę.
-- Zgodność wsteczna: backfill tworzy system 1:1 dla każdego agenta (ta sama nazwa, opis, właściciel), a trigger
-- robi to samo dla agentów wstawianych po staremu (API, seedy demo, testy). Status pokrycia liczy API z komponentów.
-- tenant_id DEFAULT current_tenant_id() + RLS tenant_isolation jak w 015/031. Idempotentna.

ALTER TABLE tenants ADD COLUMN IF NOT EXISTS jurisdictions TEXT[] NOT NULL DEFAULT ARRAY['EU'];

CREATE TABLE IF NOT EXISTS ai_systems (
    id                    UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id             UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    name                  VARCHAR(200) NOT NULL,
    description           TEXT,
    business_process      TEXT,                          -- proces biznesowy, w którym system działa
    owner_name            VARCHAR(200),
    owner_email           VARCHAR(200),
    owner_user_id         UUID,
    org_unit_id           UUID,
    jurisdictions         TEXT[] NOT NULL DEFAULT '{}',  -- pusta = jurysdykcje organizacji
    ai_act_role           TEXT CHECK (ai_act_role IN ('provider', 'deployer', 'both')),
    high_risk_basis       TEXT CHECK (high_risk_basis IN ('annex_i', 'annex_iii', 'none')),
    interacts_with_persons BOOLEAN,
    generates_content     BOOLEAN,
    autonomy              TEXT CHECK (autonomy IN ('assist', 'recommend', 'act')),
    placed_on_market_at   DATE,                          -- data wprowadzenia do obrotu / oddania do użytku (okresy przejściowe)
    status                TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired')),
    passport_version      INTEGER NOT NULL DEFAULT 1,
    created_by            UUID,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL,
    FOREIGN KEY (tenant_id, org_unit_id)   REFERENCES org_units(tenant_id, id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_ai_systems_tenant ON ai_systems (tenant_id, name);

CREATE TABLE IF NOT EXISTS ai_system_versions (
    id              BIGSERIAL PRIMARY KEY,
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id       UUID NOT NULL,
    version         INTEGER NOT NULL,
    snapshot        JSONB NOT NULL,                       -- paszport po zmianie
    changed_fields  TEXT[] NOT NULL DEFAULT '{}',
    changed_by      UUID,
    note            TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, system_id, version),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);

ALTER TABLE agents ADD COLUMN IF NOT EXISTS ai_system_id UUID;
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agents_ai_system_fkey') THEN
        ALTER TABLE agents ADD CONSTRAINT agents_ai_system_fkey
            FOREIGN KEY (tenant_id, ai_system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE SET NULL;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_agents_ai_system ON agents (tenant_id, ai_system_id);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['ai_systems', 'ai_system_versions'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                          USING (tenant_id = current_tenant_id() OR is_platform())
                          WITH CHECK (tenant_id = current_tenant_id() OR is_platform())$p$, t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO govai_app', t);
    END LOOP;
    GRANT USAGE, SELECT ON SEQUENCE ai_system_versions_id_seq TO govai_app;
END $$;

-- ── Paszport jako JSON (wspólne dla wersji z backfillu, triggera i API) ──────────
CREATE OR REPLACE FUNCTION ai_system_snapshot(p_system uuid) RETURNS jsonb
LANGUAGE sql STABLE AS $$
    SELECT jsonb_build_object(
        'name', s.name, 'description', s.description, 'business_process', s.business_process,
        'owner_name', s.owner_name, 'owner_email', s.owner_email, 'owner_user_id', s.owner_user_id,
        'org_unit_id', s.org_unit_id, 'jurisdictions', to_jsonb(s.jurisdictions),
        'ai_act_role', s.ai_act_role, 'high_risk_basis', s.high_risk_basis,
        'interacts_with_persons', s.interacts_with_persons, 'generates_content', s.generates_content,
        'autonomy', s.autonomy, 'placed_on_market_at', s.placed_on_market_at, 'status', s.status,
        'agents', (SELECT coalesce(jsonb_agg(a.id ORDER BY a.name), '[]'::jsonb) FROM agents a
                    WHERE a.tenant_id = s.tenant_id AND a.ai_system_id = s.id)
    ) FROM ai_systems s WHERE s.id = p_system
$$;

-- ── System 1:1 dla agenta bez systemu (backfill i trigger) ──────────────────────
CREATE OR REPLACE FUNCTION ensure_ai_system_for_agent(p_agent uuid) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    a agents%ROWTYPE;
    v_system uuid;
BEGIN
    SELECT * INTO a FROM agents WHERE id = p_agent;
    IF a.id IS NULL OR a.tenant_id IS NULL THEN RETURN NULL; END IF;
    IF a.ai_system_id IS NOT NULL THEN RETURN a.ai_system_id; END IF;
    INSERT INTO ai_systems (tenant_id, name, description, owner_name, owner_email, owner_user_id,
                            status, created_by, created_at)
    VALUES (a.tenant_id, a.name, a.description, a.owner_name, a.owner_email, a.owner_user_id,
            CASE WHEN a.status = 'retired' THEN 'retired' ELSE 'active' END, a.created_by, a.created_at)
    RETURNING id INTO v_system;
    UPDATE agents SET ai_system_id = v_system WHERE id = a.id;
    INSERT INTO ai_system_versions (tenant_id, system_id, version, snapshot, changed_fields, note)
    VALUES (a.tenant_id, v_system, 1, ai_system_snapshot(v_system), '{}', 'created_from_agent');
    RETURN v_system;
END $$;
-- kod notatki tłumaczy panel (systems.detail.created); porządek po wcześniejszym uruchomieniu z tekstem po polsku
UPDATE ai_system_versions SET note = 'created_from_agent' WHERE note = 'utworzony z agenta';

CREATE OR REPLACE FUNCTION agents_ensure_system_trg() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
BEGIN
    IF NEW.ai_system_id IS NULL AND NEW.tenant_id IS NOT NULL THEN
        PERFORM ensure_ai_system_for_agent(NEW.id);
    END IF;
    RETURN NEW;
END $$;
DROP TRIGGER IF EXISTS agents_ensure_system ON agents;
CREATE TRIGGER agents_ensure_system AFTER INSERT ON agents
    FOR EACH ROW EXECUTE FUNCTION agents_ensure_system_trg();

DO $$
DECLARE
    r record;
BEGIN
    FOR r IN SELECT id FROM agents WHERE ai_system_id IS NULL AND tenant_id IS NOT NULL ORDER BY created_at LOOP
        PERFORM ensure_ai_system_for_agent(r.id);
    END LOOP;
END $$;
