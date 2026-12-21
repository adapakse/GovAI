-- 041: Aktualizacja przepisów, część 2 (krok 1h; plan — sekcje 4–5): wdrożenie opublikowanego wydania katalogu
-- w organizacjach — migawki oceny per system, różnice per system, zadania naprawcze dla nowych luk, powiadomienia
-- według uprawnień (skrzynka w panelu + e-mail) i okno zapowiedzi (ustawienie organizacji catalog.announce_days).
--
--   catalog_release_rollouts  stan wdrożenia wydania w organizacji (pending → announced → applied | failed);
--                             UNIQUE (tenant_id, release_id) = idempotentność zadania tła także przy kilku replikach API
--   compliance_snapshots      zamrożona ocena systemu wobec wydania (pozycje z deklaracjami i walidacjami)
--   compliance_deltas         różnica per system: nowa luka / do ponownej walidacji / złagodzone / wycofane /
--                             przesunięty termin / propozycja przeglądu klasyfikacji; powiązanie z zadaniem naprawczym
--   notifications             skrzynka powiadomień użytkownika (jedno na użytkownika, rodzaj i obiekt)
--
-- Poziom ryzyka systemu nigdy nie zmienia się automatycznie (classification_review to tylko propozycja).
-- Idempotentna.

-- ── Ustawienie organizacji: okno zapowiedzi (dni) ───────────────────────────────────────────────────────────
INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('catalog.announce_days', '14'::jsonb, 'number', 'compliance',
        'Okno zapowiedzi zmian przepisów (dni)',
        'Po publikacji nowego wydania katalogu wymagań organizacja najpierw dostaje zapowiedź „nadchodzące zmiany”, a po tylu dniach wydanie jest wdrażane: liczone są różnice per system AI, zadania naprawcze i powiadomienia. 0 = wdrożenie od razu.',
        'dni', 0, 90)
ON CONFLICT (key) DO NOTHING;

-- ── Stan wdrożenia wydania w organizacji ───────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS catalog_release_rollouts (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    release_id    UUID NOT NULL REFERENCES catalog_releases(id) ON DELETE CASCADE,
    status        TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'announced', 'applied', 'failed')),
    announced_at  TIMESTAMPTZ,
    applied_at    TIMESTAMPTZ,
    attempts      INTEGER NOT NULL DEFAULT 0,
    error         TEXT,
    systems_total INTEGER NOT NULL DEFAULT 0,
    deltas_total  INTEGER NOT NULL DEFAULT 0,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, release_id)
);
ALTER TABLE catalog_release_rollouts ENABLE ROW LEVEL SECURITY;
ALTER TABLE catalog_release_rollouts FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'catalog_release_rollouts' AND policyname = 'tenant_isolation') THEN
        -- panel platformy czyta stan wdrożenia we wszystkich organizacjach (is_platform), zapis tylko w kontekście organizacji
        CREATE POLICY tenant_isolation ON catalog_release_rollouts
            USING (tenant_id = current_tenant_id() OR is_platform()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON catalog_release_rollouts TO govai_app;

-- ── Migawki oceny systemu wobec wydania ─────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS compliance_snapshots (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id     UUID NOT NULL,
    release_id    UUID REFERENCES catalog_releases(id) ON DELETE SET NULL,
    jurisdiction  TEXT NOT NULL DEFAULT 'EU',
    overall       TEXT NOT NULL CHECK (overall IN ('compliant', 'gaps', 'upcoming_gaps', 'unknown')),
    items         JSONB NOT NULL DEFAULT '[]'::jsonb,
    gaps          INTEGER NOT NULL DEFAULT 0,
    upcoming_gaps INTEGER NOT NULL DEFAULT 0,
    computed_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);
-- jedna migawka systemu na wydanie (ponowienie nadpisuje); migawki bazowe bez wydania — po jednej na system
CREATE UNIQUE INDEX IF NOT EXISTS compliance_snapshots_system_release_uq
    ON compliance_snapshots (tenant_id, system_id, COALESCE(release_id, '00000000-0000-0000-0000-000000000000'::uuid));
CREATE INDEX IF NOT EXISTS compliance_snapshots_system_idx ON compliance_snapshots (tenant_id, system_id, computed_at DESC);
ALTER TABLE compliance_snapshots ENABLE ROW LEVEL SECURITY;
ALTER TABLE compliance_snapshots FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'compliance_snapshots' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON compliance_snapshots USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON compliance_snapshots TO govai_app;

-- ── Różnice per system ──────────────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS compliance_deltas (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id        UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id        UUID NOT NULL,
    from_release_id  UUID REFERENCES catalog_releases(id) ON DELETE SET NULL,
    to_release_id    UUID NOT NULL REFERENCES catalog_releases(id) ON DELETE CASCADE,
    kind             TEXT NOT NULL CHECK (kind IN ('new_gap', 'changed_revalidate', 'relaxed', 'withdrawn', 'date_shift', 'classification_review')),
    requirement_id   UUID REFERENCES ai_act_requirements(id) ON DELETE SET NULL,
    requirement_key  TEXT,
    article_ref      TEXT,
    title            TEXT NOT NULL,
    severity         TEXT NOT NULL DEFAULT 'major' CHECK (severity IN ('critical', 'major', 'minor')),
    effective_from   DATE,
    action_id        UUID,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE NULLS NOT DISTINCT (tenant_id, system_id, to_release_id, kind, requirement_id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, action_id) REFERENCES remediation_actions(tenant_id, id) ON DELETE SET NULL (action_id)
);
CREATE INDEX IF NOT EXISTS compliance_deltas_release_idx ON compliance_deltas (tenant_id, to_release_id, created_at DESC);
ALTER TABLE compliance_deltas ENABLE ROW LEVEL SECURITY;
ALTER TABLE compliance_deltas FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'compliance_deltas' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON compliance_deltas USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON compliance_deltas TO govai_app;

-- ── Skrzynka powiadomień ────────────────────────────────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS notifications (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id      UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    user_id        UUID NOT NULL,
    kind           TEXT NOT NULL,
    object_type    TEXT,
    object_id      UUID,
    payload        JSONB NOT NULL DEFAULT '{}'::jsonb,
    read_at        TIMESTAMPTZ,
    sent_email_at  TIMESTAMPTZ,
    email_error    TEXT,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE NULLS NOT DISTINCT (tenant_id, user_id, kind, object_id),
    FOREIGN KEY (tenant_id, user_id) REFERENCES users(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS notifications_user_idx ON notifications (tenant_id, user_id, read_at, created_at DESC);
ALTER TABLE notifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE notifications FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'notifications' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON notifications USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON notifications TO govai_app;
