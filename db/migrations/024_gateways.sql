-- GovAI — Rejestr bramek Local Gateway (plan local-gateway, E2.1; projekt docs/local-gateway-design.md §5)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   gateways                   — bramki organizacji (jedna replika = jedna bramka): klucze publiczne
--                                (podpis żądań Ed25519, odbiór sekretów X25519), stan z heartbeat.
--   gateway_enrollment_tokens  — jednorazowe tokeny rejestracyjne (24 h); przechowywany tylko skrót.
--
-- Obie tabele mają tenant_id (DEFAULT current_tenant_id()) + RLS tenant_isolation jak w 015.
-- Idempotentna.

CREATE TABLE IF NOT EXISTS gateways (
    id               UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id        UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    name             TEXT NOT NULL,                       -- np. "prod-aks", "htcd-vm"
    environment      TEXT NOT NULL DEFAULT 'prod',        -- etykieta środowiska klienta
    status           TEXT NOT NULL DEFAULT 'pending',     -- pending (czeka na enroll) | active | revoked
    deployment_kind  TEXT,                                -- k8s-helm | vm-compose | aca (z enroll)
    signing_pubkey   TEXT,                                -- Ed25519, base64 (po enroll)
    encryption_pubkey TEXT,                               -- X25519, base64 (po enroll)
    gateway_version  TEXT,                                -- wersja obrazu LGW (heartbeat)
    bundle_version   BIGINT,                              -- wersja pakietu konfiguracji w użyciu (heartbeat)
    outbox_pending   INTEGER,                             -- zdarzenia czekające na wysyłkę (heartbeat)
    last_seen_at     TIMESTAMPTZ,                         -- ostatni heartbeat
    enrolled_at      TIMESTAMPTZ,
    revoked_at       TIMESTAMPTZ,
    created_by       UUID REFERENCES users(id),
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, name)
);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'gateways_status_check' AND conrelid = 'gateways'::regclass) THEN
        ALTER TABLE gateways ADD CONSTRAINT gateways_status_check
            CHECK (status IN ('pending', 'active', 'revoked'));
    END IF;
END $$;

-- Potrzebny do złożonego FK (tenant_id, gateway_id) w tabeli tokenów poniżej
-- (UNIQUE (tenant_id, name) nie wystarcza) — musi istnieć przed tą tabelą.
CREATE UNIQUE INDEX IF NOT EXISTS gateways_tenant_id_id_key ON gateways (tenant_id, id);

CREATE TABLE IF NOT EXISTS gateway_enrollment_tokens (
    id           UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id    UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    gateway_id   UUID NOT NULL REFERENCES gateways(id) ON DELETE CASCADE,
    token_hash   TEXT NOT NULL UNIQUE,                    -- SHA-256; surowy token pokazywany raz
    expires_at   TIMESTAMPTZ NOT NULL,
    used_at      TIMESTAMPTZ,
    created_by   UUID REFERENCES users(id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- FK złożony: token nie może wskazywać bramki innej organizacji (FK nie podlega RLS)
    FOREIGN KEY (tenant_id, gateway_id) REFERENCES gateways(tenant_id, id)
);

CREATE INDEX IF NOT EXISTS idx_gateway_tokens_gateway ON gateway_enrollment_tokens (gateway_id);
CREATE INDEX IF NOT EXISTS idx_gateways_tenant_status ON gateways (tenant_id, status);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['gateways', 'gateway_enrollment_tokens'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                          USING (tenant_id = current_tenant_id() OR is_platform())
                          WITH CHECK (tenant_id = current_tenant_id() OR is_platform())$p$, t);
    END LOOP;
END $$;
