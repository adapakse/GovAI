-- 039: Migawki pakietów (krok 1g; plan Ricardo: CRO-08, COMP-08, CEO-09, BOARD-07).
--
-- Pakiet to zamrożony stan widoku roli (038) z datą: pełne dane widoku (payload), źródła i różnica wskaźników
-- względem poprzedniej migawki tego samego rodzaju (diff). Służy komitetom i radzie jako materiał na posiedzenie
-- i jako dowód „co wiedzieliśmy w dniu X” — dlatego jest dopisywany: rola aplikacji nie ma UPDATE ani DELETE.
-- Eksport PDF liczony z payloadu, nie ze stanu bieżącego.
--
-- Idempotentna.

CREATE TABLE IF NOT EXISTS snapshots (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    kind          TEXT NOT NULL CHECK (kind IN ('cro', 'compliance', 'cto', 'ceo', 'board')),
    title         TEXT NOT NULL,
    period_days   INTEGER NOT NULL DEFAULT 90,
    payload       JSONB NOT NULL,
    kpis          JSONB NOT NULL,          -- płaskie wskaźniki liczbowe do porównań i PDF
    diff          JSONB,                   -- {kpi: {previous, current, delta}} względem poprzedniej migawki rodzaju
    previous_id   UUID,
    created_by    UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, previous_id) REFERENCES snapshots(tenant_id, id) ON DELETE SET NULL (previous_id)
);
CREATE INDEX IF NOT EXISTS snapshots_kind_idx ON snapshots (tenant_id, kind, created_at DESC);
ALTER TABLE snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE snapshots FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'snapshots' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON snapshots USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT ON snapshots TO govai_app;
REVOKE UPDATE, DELETE, TRUNCATE ON snapshots FROM govai_app;
COMMENT ON TABLE snapshots IS 'Migawki pakietów widoków ról: zamrożony stan z datą i różnicą do poprzedniej; tylko dopisywane (039)';
