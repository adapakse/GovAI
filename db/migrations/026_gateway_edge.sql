-- GovAI — API brzegowe Local Gateway (plan local-gateway, E2.3; projekt docs/local-gateway-design.md §6)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   gateway_commands     — polecenia platformy dla bramki (reload, restart, flush, set_log_level,
--                          diagnostics); bramka pobiera je kanałem wychodzącym i potwierdza.
--   gateway_nonces       — nonce podpisanych żądań bramki (ochrona przed powtórzeniem); TTL = okno czasu.
--   gateway_events_seen  — identyfikatory zaimportowanych zdarzeń (idempotencja importu) + sekwencja.
--
-- Wszystkie z tenant_id (DEFAULT current_tenant_id()) + RLS tenant_isolation jak w 015/024. Idempotentna.

CREATE TABLE IF NOT EXISTS gateway_commands (
    id            UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    gateway_id    UUID NOT NULL,
    command       TEXT NOT NULL,                       -- reload | restart | flush | set_log_level | diagnostics
    params        JSONB NOT NULL DEFAULT '{}'::jsonb,
    status        TEXT NOT NULL DEFAULT 'pending',     -- pending | delivered | acked | failed | expired
    result        JSONB,                               -- odpowiedź bramki (bez treści — tylko metadane)
    created_by    UUID REFERENCES users(id),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    delivered_at  TIMESTAMPTZ,
    acked_at      TIMESTAMPTZ,
    expires_at    TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '7 days',
    FOREIGN KEY (tenant_id, gateway_id) REFERENCES gateways(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_gateway_commands_pending ON gateway_commands (gateway_id, status) WHERE status IN ('pending', 'delivered');

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'gateway_commands_command_check' AND conrelid = 'gateway_commands'::regclass) THEN
        ALTER TABLE gateway_commands ADD CONSTRAINT gateway_commands_command_check
            CHECK (command IN ('reload', 'restart', 'flush', 'set_log_level', 'diagnostics'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint
                   WHERE conname = 'gateway_commands_status_check' AND conrelid = 'gateway_commands'::regclass) THEN
        ALTER TABLE gateway_commands ADD CONSTRAINT gateway_commands_status_check
            CHECK (status IN ('pending', 'delivered', 'acked', 'failed', 'expired'));
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS gateway_nonces (
    gateway_id  UUID NOT NULL,
    nonce       TEXT NOT NULL,
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    seen_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (gateway_id, nonce),
    FOREIGN KEY (tenant_id, gateway_id) REFERENCES gateways(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_gateway_nonces_seen ON gateway_nonces (seen_at);

CREATE TABLE IF NOT EXISTS gateway_events_seen (
    gateway_id  UUID NOT NULL,
    event_id    UUID NOT NULL,
    seq         BIGINT NOT NULL,
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    seen_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (gateway_id, event_id),
    FOREIGN KEY (tenant_id, gateway_id) REFERENCES gateways(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_gateway_events_seq ON gateway_events_seen (gateway_id, seq DESC);

-- Stan sekwencji i luk per bramka (heartbeat/import).
ALTER TABLE gateways ADD COLUMN IF NOT EXISTS last_event_seq BIGINT;
ALTER TABLE gateways ADD COLUMN IF NOT EXISTS event_gaps INTEGER NOT NULL DEFAULT 0;
ALTER TABLE gateways ADD COLUMN IF NOT EXISTS log_level TEXT;

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['gateway_commands', 'gateway_nonces', 'gateway_events_seen'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                          USING (tenant_id = current_tenant_id() OR is_platform())
                          WITH CHECK (tenant_id = current_tenant_id() OR is_platform())$p$, t);
    END LOOP;
END $$;
