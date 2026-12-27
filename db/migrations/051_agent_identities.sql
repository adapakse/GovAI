-- 051: Tożsamości agentów (etap 3b; Ricardo „Access differentiation”, CTO-04 „least privilege and approval history”).
--
-- Tożsamość agenta = agent + jego poświadczenia. Dziś poświadczeniem jest klucz API (sekret współdzielony, czasem jeden
-- klucz na aplikację z regułami funkcji). Ten etap:
--   api_keys (+ kolumny)      metadane poświadczenia na istniejących kluczach — bez kopiowania sekretów: właściciel
--                             techniczny, środowisko, rotacja (rotated_from_id, rotated_at — stary klucz ważny do
--                             expires_at = okres nakładania), unieważnienie i zawieszenie (kto, kiedy), approval_status
--                             (pending = klucz produkcyjny czekający na akceptację; nieaktywny do akceptacji)
--   agent_credentials         poświadczenia inne niż klucz: client_certificate (odcisk SHA-256 do przyszłego mTLS) i
--                             workload_identity (issuer/subject/audience z IdP, np. Entra Workload ID) — TYLKO rejestr,
--                             bez weryfikacji w bramce (etap 3d)
--   access_change_requests    wnioski o rozszerzenie dostępu (maker–checker, jak tool_policy_changes z 050): aktywacja
--                             klucza produkcyjnego, nowe modele / model domyślny, łagodniejszy tryb PII
--   access_events             dziennik zmian dostępu agenta (tylko dopisywany): wydanie/rotacja/unieważnienie/zawieszenie
--                             klucza, poświadczenia, modele, PII, decyzje wniosków
--   ustawienia access.*       wymóg akceptacji (production | always | never), maks. wiek klucza, okres nakładania rotacji
--   KRI keys_overdue_rotation katalog domyślny + uzupełnienie istniejących organizacji (jak 047/050)
--
-- Zgodność wsteczna: istniejące klucze zostają aktywne i zatwierdzone (approval_status = approved), nic nie wygasa;
-- właścicielem technicznym istniejącego klucza zostaje jego twórca. Idempotentna.

-- ── api_keys: metadane poświadczenia ────────────────────────────────────────────────────────────────────────

ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS owner_user_id   UUID;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS environment     TEXT;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS rotated_from_id UUID;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS rotated_at      TIMESTAMPTZ;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS revoked_at      TIMESTAMPTZ;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS revoked_by      UUID;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS suspended_at    TIMESTAMPTZ;
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS approval_status TEXT NOT NULL DEFAULT 'approved';
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'api_keys_environment_check') THEN
        ALTER TABLE api_keys ADD CONSTRAINT api_keys_environment_check CHECK (environment IS NULL OR environment IN ('dev', 'test', 'prod'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'api_keys_approval_status_check') THEN
        ALTER TABLE api_keys ADD CONSTRAINT api_keys_approval_status_check CHECK (approval_status IN ('approved', 'pending', 'rejected'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'api_keys_tenant_id_id_key') THEN
        ALTER TABLE api_keys ADD CONSTRAINT api_keys_tenant_id_id_key UNIQUE (tenant_id, id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'api_keys_owner_fkey') THEN
        ALTER TABLE api_keys ADD CONSTRAINT api_keys_owner_fkey FOREIGN KEY (tenant_id, owner_user_id)
            REFERENCES users(tenant_id, id) ON DELETE SET NULL (owner_user_id);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'api_keys_revoked_by_fkey') THEN
        ALTER TABLE api_keys ADD CONSTRAINT api_keys_revoked_by_fkey FOREIGN KEY (tenant_id, revoked_by)
            REFERENCES users(tenant_id, id) ON DELETE SET NULL (revoked_by);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'api_keys_rotated_from_fkey') THEN
        ALTER TABLE api_keys ADD CONSTRAINT api_keys_rotated_from_fkey FOREIGN KEY (tenant_id, rotated_from_id)
            REFERENCES api_keys(tenant_id, id) ON DELETE SET NULL (rotated_from_id);
    END IF;
END $$;
COMMENT ON COLUMN api_keys.rotated_at IS 'Klucz zastąpiony nowym (rotacja, 051) — ważny do expires_at (okres nakładania), potem bramka zwraca credential_rotated';
COMMENT ON COLUMN api_keys.approval_status IS 'pending = klucz produkcyjny czekający na akceptację drugiej osoby (nieaktywny), 051';

-- właściciel techniczny istniejących kluczy = twórca (tylko gdy jest użytkownikiem tej samej organizacji)
UPDATE api_keys k SET owner_user_id = k.created_by
 WHERE k.owner_user_id IS NULL AND k.created_by IS NOT NULL
   AND EXISTS (SELECT 1 FROM users u WHERE u.id = k.created_by AND u.tenant_id = k.tenant_id);

-- filtr audytu po poświadczeniu: bramka zapisuje id klucza w metadata.attribution.api_key_id (E8.2)
CREATE INDEX IF NOT EXISTS audit_log_api_key_idx ON audit_log (tenant_id, ((metadata -> 'attribution' ->> 'api_key_id')), time DESC);

-- ── Poświadczenia inne niż klucz (rejestr; weryfikacja w bramce w etapie 3d) ───────────────────────────────

CREATE TABLE IF NOT EXISTS agent_credentials (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id       UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    agent_id        UUID NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('client_certificate', 'workload_identity')),
    name            TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    cert_thumbprint TEXT CHECK (cert_thumbprint IS NULL OR cert_thumbprint ~ '^[0-9a-f]{64}$'),   -- SHA-256, małe litery
    issuer          TEXT,
    subject         TEXT,
    audience        TEXT,
    owner_user_id   UUID,
    environment     TEXT CHECK (environment IS NULL OR environment IN ('dev', 'test', 'prod')),
    expires_at      TIMESTAMPTZ,
    status          TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'revoked')),
    last_used_at    TIMESTAMPTZ,
    created_by      UUID,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    revoked_at      TIMESTAMPTZ,
    UNIQUE (tenant_id, id),
    CHECK ((kind = 'client_certificate' AND cert_thumbprint IS NOT NULL)
        OR (kind = 'workload_identity' AND issuer IS NOT NULL AND subject IS NOT NULL)),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, owner_user_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (owner_user_id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (created_by)
);
CREATE INDEX IF NOT EXISTS agent_credentials_agent_idx ON agent_credentials (tenant_id, agent_id);
ALTER TABLE agent_credentials ENABLE ROW LEVEL SECURITY;
ALTER TABLE agent_credentials FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'agent_credentials' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON agent_credentials USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON agent_credentials TO govai_app;

-- ── Wnioski o rozszerzenie dostępu (maker–checker) ─────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS access_change_requests (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    agent_id       UUID NOT NULL,
    kind           TEXT NOT NULL CHECK (kind IN ('key_activation', 'models', 'pii_mode')),
    -- zmiana: key_activation {api_key_id, name, environment}; models {allowed_models, model_id}; pii_mode {pii_mode}
    change         JSONB NOT NULL,
    previous       JSONB NOT NULL DEFAULT '{}'::jsonb,
    api_key_id     UUID,
    note           TEXT,
    status         TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'rejected', 'cancelled')),
    requested_by   UUID,
    decided_by     UUID,
    decided_at     TIMESTAMPTZ,
    decision_note  TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, api_key_id) REFERENCES api_keys(tenant_id, id) ON DELETE SET NULL (api_key_id),
    FOREIGN KEY (tenant_id, requested_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (requested_by),
    FOREIGN KEY (tenant_id, decided_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (decided_by)
);
CREATE INDEX IF NOT EXISTS access_change_requests_agent_idx ON access_change_requests (tenant_id, agent_id, created_at DESC);
ALTER TABLE access_change_requests ENABLE ROW LEVEL SECURITY;
ALTER TABLE access_change_requests FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'access_change_requests' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON access_change_requests USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON access_change_requests TO govai_app;

-- ── Dziennik zmian dostępu (tylko dopisywany) ──────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS access_events (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    agent_id       UUID,
    api_key_id     UUID,
    credential_id  UUID,
    kind           TEXT NOT NULL CHECK (kind IN (
                       'key_issued', 'key_pending', 'key_rotated', 'key_revoked', 'key_suspended', 'key_reactivated',
                       'credential_added', 'credential_revoked', 'models_changed', 'pii_changed',
                       'request_submitted', 'request_approved', 'request_rejected', 'request_cancelled')),
    detail         JSONB NOT NULL DEFAULT '{}'::jsonb,
    actor_id       UUID,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, agent_id) REFERENCES agents(tenant_id, id) ON DELETE SET NULL (agent_id),
    FOREIGN KEY (tenant_id, actor_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (actor_id)
);
CREATE INDEX IF NOT EXISTS access_events_agent_idx ON access_events (tenant_id, agent_id, created_at DESC);
ALTER TABLE access_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE access_events FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'access_events' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON access_events USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT ON access_events TO govai_app;
REVOKE UPDATE, DELETE, TRUNCATE ON access_events FROM govai_app;

-- ── Ustawienia ─────────────────────────────────────────────────────────────────────────────────────────────

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('access.key_max_age_days', '180'::jsonb, 'number', 'security',
        'Maksymalny wiek klucza API (dni)',
        'Klucz starszy niż ta liczba dni trafia do wskaźnika „klucze do rotacji”, a jego właściciel techniczny dostaje przypomnienie. Klucze nie wygasają automatycznie.',
        'dni', 7, 3650),
       ('access.rotation_overlap_hours', '24'::jsonb, 'number', 'security',
        'Okres nakładania przy rotacji klucza (godziny)',
        'Po rotacji stary klucz działa jeszcze przez tyle godzin, żeby aplikacja zdążyła przejść na nowy; potem bramka zwraca credential_rotated.',
        'h', 0, 720)
ON CONFLICT (key) DO NOTHING;

INSERT INTO app_settings (key, value, value_type, category, label, description)
VALUES ('access.require_approval', '"production"'::jsonb, 'string', 'security',
        'Akceptacja rozszerzenia dostępu agenta',
        'Kiedy wydanie klucza i rozszerzenie dostępu agenta (nowe modele, łagodniejszy tryb PII) wymaga akceptacji drugiej osoby: production — tylko agenci systemów w etapie produkcja w organizacji egzekwującej cykl życia; always — zawsze; never — nigdy. Zawężenie dostępu działa natychmiast.')
ON CONFLICT (key) DO NOTHING;

-- ── KRI: klucze do rotacji (katalog domyślny + uzupełnienie istniejących organizacji, jak w 047/050) ────────

DO $$ BEGIN
    IF to_regclass('public.kris') IS NOT NULL THEN
        ALTER TABLE kris DROP CONSTRAINT IF EXISTS kris_code_check;
        ALTER TABLE kris ADD CONSTRAINT kris_code_check CHECK (code IN (
            'blocked_ratio', 'pii_detections', 'cost_eur', 'error_ratio', 'oversight_pending_age_h', 'actions_overdue',
            'evidence_expired', 'high_risk_without_validation', 'providers_without_failover', 'commitments_overdue',
            'tools_unreviewed_write_execute', 'keys_overdue_rotation'));
        INSERT INTO kris (tenant_id, code, name, category, time_window, direction, warn_threshold, critical_threshold,
                          anomaly_enabled, auto_incident, is_default)
        SELECT t.tenant_id, 'keys_overdue_rotation',
               COALESCE('{"pl":"Klucze API do rotacji","en":"API keys due for rotation","de":"API-Schlüssel zur Rotation fällig","it":"Chiavi API da ruotare","es":"Claves API pendientes de rotación","fr":"Clés API à renouveler","ro":"Chei API de rotit","ru":"API-ключи, требующие ротации","sl":"Ključi API za rotacijo","hr":"API ključevi za rotaciju","pt":"Chaves API a rodar"}'::jsonb ->> tenant_default_locale(t.tenant_id),
                        'Klucze API do rotacji'),
               'technical', '24h', 'above', 1, 5, false, false, true
          FROM (SELECT DISTINCT tenant_id FROM kris WHERE is_default) t
         WHERE NOT EXISTS (SELECT 1 FROM kris x WHERE x.tenant_id = t.tenant_id AND x.code = 'keys_overdue_rotation' AND x.is_default);
    END IF;
END $$;
