-- 030: Egzekwowanie budżetu per agent i powiadomienia o przekroczeniu.
--   agents.budget_enforcement   — off (bez kontroli) | alert (tylko powiadomienia, domyślnie) | block (powiadomienia
--                                 + bramka odrzuca wywołania po przekroczeniu monthly_budget_eur w bieżącym miesiącu UTC)
--   agents.budget_notify_emails — dodatkowi odbiorcy powiadomień (obok administratorów organizacji, właściciela
--                                 i kontaktu technicznego agenta)
--   budget_alerts               — wysłane powiadomienia: jedno na agenta, miesiąc i poziom (threshold | exceeded);
--                                 historia na ekranie „Wykorzystanie”.
-- Budżet 0 = brak budżetu (jak dotąd). Próg ostrzeżenia: cost_alert_threshold_eur (> 0), inaczej 80% budżetu.
-- tenant_id (DEFAULT current_tenant_id()) + RLS tenant_isolation jak w 015/027. Idempotentna.

ALTER TABLE agents ADD COLUMN IF NOT EXISTS budget_enforcement TEXT NOT NULL DEFAULT 'alert';
ALTER TABLE agents ADD COLUMN IF NOT EXISTS budget_notify_emails TEXT[] NOT NULL DEFAULT '{}';

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'agents_budget_enforcement_check') THEN
        ALTER TABLE agents ADD CONSTRAINT agents_budget_enforcement_check
            CHECK (budget_enforcement IN ('off', 'alert', 'block'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS budget_alerts (
    id             BIGSERIAL PRIMARY KEY,
    tenant_id      UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    agent_id       UUID NOT NULL,
    period         CHAR(7) NOT NULL,                       -- YYYY-MM (UTC)
    level          TEXT NOT NULL CHECK (level IN ('threshold', 'exceeded')),
    spend_eur      NUMERIC(12,4) NOT NULL,
    budget_eur     NUMERIC(10,2) NOT NULL,
    threshold_eur  NUMERIC(10,2),
    enforcement    TEXT NOT NULL,
    recipients     TEXT[] NOT NULL DEFAULT '{}',
    delivery       TEXT NOT NULL DEFAULT 'pending'
                   CHECK (delivery IN ('pending', 'sent', 'partial', 'failed', 'not_configured', 'no_recipients')),
    error          TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, agent_id, period, level),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_budget_alerts_tenant_time ON budget_alerts (tenant_id, created_at DESC);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['budget_alerts'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                          USING (tenant_id = current_tenant_id() OR is_platform())
                          WITH CHECK (tenant_id = current_tenant_id() OR is_platform())$p$, t);
        EXECUTE format('GRANT SELECT, INSERT, UPDATE ON %I TO govai_app', t);
    END LOOP;
    GRANT USAGE, SELECT ON SEQUENCE budget_alerts_id_seq TO govai_app;
END $$;

-- Wydatek agenta w miesiącu: SUM(cost_eur) po (tenant_id, agent_id, time) — ekran i pętla powiadomień.
CREATE INDEX IF NOT EXISTS idx_audit_tenant_agent_time ON audit_log (tenant_id, agent_id, time DESC);
