-- 050: Uprawnienia narzędzi agenta egzekwowane w bramce (etap 3a; Ricardo CTO-04 „Access policy”).
--
--   agents.tool_policy_mode   off | monitor | enforce — DOMYŚLNIE monitor (zgodność wsteczna: żaden istniejący agent
--                             nie zaczyna być blokowany; enforce włącza świadomie administrator przez wniosek)
--   agents.tool_default       allow | deny — decyzja dla narzędzia spoza polityki (deny ma sens dopiero w enforce)
--   agents.tool_rules         migawka polityki dla bramki {nazwa: {access, decision}} — przeliczana przy akceptacji
--                             wniosku; bramka hostowana i pakiet LGW czytają tylko ją
--   agent_tool_policies       polityka narzędzi (źródło prawdy dla panelu): narzędzie, dostęp read/write/execute,
--                             decyzja allow/deny/approval_required, notatka, kto i kiedy zatwierdził
--   tool_policy_changes       wnioski o zmianę polityki i trybu (maker–checker): tylko dopisywane + zmiana statusu
--
-- Istniejące agents.allowed_tools (TEXT[] z rejestracji) → polityka allow/read z notatką „z rejestracji”.
-- Idempotentna.

-- ── Uprawnienia ─────────────────────────────────────────────────────────────────────────────────────────────

INSERT INTO permissions (code, area, sort_order, reserved) VALUES
    ('tools.manage',  'gateway', 46, false),
    ('tools.approve', 'gateway', 47, false)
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
            'decisions.record','threads.post','threads.independent_opinion','committees.manage','sso.manage','tools.manage','tools.approve']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage','lifecycle.submit','lifecycle.approve_technical','lifecycle.approve_production',
            'evidence.manage','remediation.manage','incidents.manage','threads.post','sso.manage','tools.manage','tools.approve']),
        ('compliance_officer', 'Compliance officer', ARRAY['audit.read','users.read','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','risk.assess','incidents.manage','incidents.close',
            'threads.post','threads.independent_opinion','tools.approve']),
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
            'incidents.close','evidence.manage','remediation.manage','threads.post','sso.manage','tools.manage','tools.approve']),
        ('compliance', 'Compliance', ARRAY['audit.read','users.read','requirements.manage','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','incidents.manage','incidents.close',
            'threads.post','threads.independent_opinion']),
        ('cro', 'CRO', ARRAY['audit.read','users.read','lifecycle.approve_risk','risk.assess','incidents.manage','incidents.close',
            'kri.manage','remediation.manage','threads.post','threads.independent_opinion','tools.approve']),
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

-- ── Agent: tryb i migawka polityki ──────────────────────────────────────────────────────────────────────────

ALTER TABLE agents ADD COLUMN IF NOT EXISTS tool_policy_mode TEXT NOT NULL DEFAULT 'monitor';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS tool_default     TEXT NOT NULL DEFAULT 'allow';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS tool_rules       JSONB NOT NULL DEFAULT '{}'::jsonb;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agents_tool_policy_mode_check') THEN
        ALTER TABLE agents ADD CONSTRAINT agents_tool_policy_mode_check CHECK (tool_policy_mode IN ('off', 'monitor', 'enforce'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agents_tool_default_check') THEN
        ALTER TABLE agents ADD CONSTRAINT agents_tool_default_check CHECK (tool_default IN ('allow', 'deny'));
    END IF;
END $$;
COMMENT ON COLUMN agents.tool_policy_mode IS 'Egzekwowanie polityki narzędzi w bramce: off | monitor (domyślnie — tylko oznaczanie) | enforce (050)';
COMMENT ON COLUMN agents.tool_rules IS 'Migawka polityki narzędzi dla bramki {nazwa: {access, decision}} — przeliczana przy akceptacji wniosku (050)';

-- ── Polityka narzędzi ───────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS agent_tool_policies (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    agent_id    UUID NOT NULL,
    tool_name   TEXT NOT NULL CHECK (length(tool_name) BETWEEN 1 AND 100),
    access      TEXT NOT NULL CHECK (access IN ('read', 'write', 'execute')),
    decision    TEXT NOT NULL CHECK (decision IN ('allow', 'deny', 'approval_required')),
    note        TEXT,
    approved_by UUID,
    approved_at TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, agent_id, tool_name),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, approved_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (approved_by)
);
ALTER TABLE agent_tool_policies ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_tool_policies FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'agent_tool_policies' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON agent_tool_policies USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON agent_tool_policies TO govai_app;

CREATE TABLE IF NOT EXISTS tool_policy_changes (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    agent_id      UUID NOT NULL,
    -- zmiana: {"set": [{tool_name, access, decision, note}], "remove": [nazwy], "mode": "...", "default": "..."}
    change        JSONB NOT NULL,
    previous      JSONB NOT NULL DEFAULT '{}'::jsonb,   -- stan sprzed zmiany (pozycje i tryb), do historii
    note          TEXT,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
    requested_by  UUID,
    decided_by    UUID,
    decided_at    TIMESTAMPTZ,
    decision_note TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, requested_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (requested_by),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (decided_by)
);
CREATE INDEX IF NOT EXISTS tool_policy_changes_agent_idx ON tool_policy_changes (tenant_id, agent_id, created_at DESC);
CREATE INDEX IF NOT EXISTS tool_policy_changes_pending_idx ON tool_policy_changes (tenant_id, status) WHERE status = 'pending';
ALTER TABLE tool_policy_changes ENABLE ROW LEVEL SECURITY;
ALTER TABLE tool_policy_changes FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'tool_policy_changes' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON tool_policy_changes USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
-- historia wniosków: bez usuwania (rola aplikacji zmienia tylko status i decyzję)
GRANT SELECT, INSERT, UPDATE ON tool_policy_changes TO govai_app;
REVOKE DELETE, TRUNCATE ON tool_policy_changes FROM govai_app;

-- ── Przeniesienie agents.allowed_tools z rejestracji ────────────────────────────────────────────────────────

INSERT INTO agent_tool_policies (tenant_id, agent_id, tool_name, access, decision, note)
SELECT a.tenant_id, a.id, left(btrim(t.name), 100), 'read', 'allow', 'z rejestracji'
  FROM agents a CROSS JOIN LATERAL unnest(a.allowed_tools) AS t(name)
 WHERE a.allowed_tools IS NOT NULL AND btrim(t.name) <> ''
ON CONFLICT (tenant_id, agent_id, tool_name) DO NOTHING;

UPDATE agents a
   SET tool_rules = COALESCE((SELECT jsonb_object_agg(p.tool_name, jsonb_build_object('access', p.access, 'decision', p.decision))
                                FROM agent_tool_policies p WHERE p.agent_id = a.id AND p.tenant_id = a.tenant_id), '{}'::jsonb)
 WHERE a.tool_rules = '{}'::jsonb
   AND EXISTS (SELECT 1 FROM agent_tool_policies p WHERE p.agent_id = a.id AND p.tenant_id = a.tenant_id);

-- ── KRI: narzędzia bez przeglądu (katalog domyślny + uzupełnienie istniejących organizacji, jak w 047) ──────

DO $$ BEGIN
    IF to_regclass('public.kris') IS NOT NULL THEN
        ALTER TABLE kris DROP CONSTRAINT IF EXISTS kris_code_check;
        ALTER TABLE kris ADD CONSTRAINT kris_code_check CHECK (code IN (
            'blocked_ratio', 'pii_detections', 'cost_eur', 'error_ratio', 'oversight_pending_age_h', 'actions_overdue',
            'evidence_expired', 'high_risk_without_validation', 'providers_without_failover', 'commitments_overdue',
            'tools_unreviewed_write_execute'));
        INSERT INTO kris (tenant_id, code, name, category, time_window, direction, warn_threshold, critical_threshold,
                          anomaly_enabled, auto_incident, is_default)
        SELECT t.tenant_id, 'tools_unreviewed_write_execute',
               COALESCE('{"pl":{"tools_unreviewed_write_execute":"Narzędzia agentów bez przeglądu"},"en":{"tools_unreviewed_write_execute":"Agent tools without review"},"de":{"tools_unreviewed_write_execute":"Agenten-Tools ohne Prüfung"},"it":{"tools_unreviewed_write_execute":"Strumenti degli agenti senza revisione"},"es":{"tools_unreviewed_write_execute":"Herramientas de agentes sin revisión"},"fr":{"tools_unreviewed_write_execute":"Outils d’agents sans revue"},"ro":{"tools_unreviewed_write_execute":"Instrumente ale agenților fără revizuire"},"ru":{"tools_unreviewed_write_execute":"Инструменты агентов без проверки"},"sl":{"tools_unreviewed_write_execute":"Orodja agentov brez pregleda"},"hr":{"tools_unreviewed_write_execute":"Alati agenata bez pregleda"},"pt":{"tools_unreviewed_write_execute":"Ferramentas de agentes sem revisão"}}'::jsonb -> tenant_default_locale(t.tenant_id) ->> 'tools_unreviewed_write_execute',
                        '{"pl":{"tools_unreviewed_write_execute":"Narzędzia agentów bez przeglądu"},"en":{"tools_unreviewed_write_execute":"Agent tools without review"},"de":{"tools_unreviewed_write_execute":"Agenten-Tools ohne Prüfung"},"it":{"tools_unreviewed_write_execute":"Strumenti degli agenti senza revisione"},"es":{"tools_unreviewed_write_execute":"Herramientas de agentes sin revisión"},"fr":{"tools_unreviewed_write_execute":"Outils d’agents sans revue"},"ro":{"tools_unreviewed_write_execute":"Instrumente ale agenților fără revizuire"},"ru":{"tools_unreviewed_write_execute":"Инструменты агентов без проверки"},"sl":{"tools_unreviewed_write_execute":"Orodja agentov brez pregleda"},"hr":{"tools_unreviewed_write_execute":"Alati agenata bez pregleda"},"pt":{"tools_unreviewed_write_execute":"Ferramentas de agentes sem revisão"}}'::jsonb -> 'pl' ->> 'tools_unreviewed_write_execute'),
               'technical', '7d', 'above', 1, 5, false, false, true
          FROM (SELECT DISTINCT tenant_id FROM kris WHERE is_default) t
         WHERE NOT EXISTS (SELECT 1 FROM kris x WHERE x.tenant_id = t.tenant_id AND x.code = 'tools_unreviewed_write_execute' AND x.is_default);
    END IF;
END $$;
