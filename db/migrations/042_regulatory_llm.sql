-- 042: Aktualizacja przepisów, część 3 (krok 1h; plan — sekcje 3 i 5, „Projekt promptów”): ekstrakcja różnicy katalogu
-- z tekstu aktu (Prompt A, platforma) z przeglądem prawnym pozycja po pozycji, przemapowanie systemów AI po wdrożeniu
-- wydania (Prompt B, organizacja) z przeglądem Compliance oraz kolejka przemapowań przy wdrożeniach.
--
--   catalog_extractions / catalog_extraction_items  (platforma) propozycje modelu z cytatem; każda pozycja ma review_status;
--                                                    przyjęta pozycja wskazuje utworzoną pozycję wydania (requirement_id)
--   compliance_remap_suggestions                     (organizacja, RLS) propozycja modelu per system × wydanie; Compliance
--                                                    przyjmuje (zadania naprawcze, propozycja przeglądu klasyfikacji) albo odrzuca
--   catalog_release_rollouts.remap_status            kolejka Promptu B po wdrożeniu (pending → done | failed | skipped)
--   ustawienia organizacji: catalog.llm_remap (domyślnie wyłączone — paszporty idą do modelu dopiero po świadomej zgodzie),
--                           catalog.llm_max_systems (limit systemów na przebieg)
--
-- Model nigdy nie zmienia poziomu ryzyka ani stanu deklaracji sam — wszystko jest propozycją za bramką człowieka.
-- Idempotentna.

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('catalog.llm_remap', 'false'::jsonb, 'bool', 'compliance',
        'Przemapowanie systemów AI modelem po zmianie przepisów',
        'Po wdrożeniu nowego wydania katalogu model językowy platformy przygotowuje dla każdego dotkniętego systemu AI propozycję: które wymagania mają zastosowanie i dlaczego, które deklaracje wymagają ponownej walidacji, czy klasyfikacja wymaga przeglądu i jakie działania wynikają ze zmiany. Paszport systemu (bez treści dowodów) trafia do zasobu modelu platformy — włączenie oznacza zgodę. Propozycję zatwierdza Compliance; bez zatwierdzenia nic się nie zmienia.',
        NULL, NULL, NULL)
ON CONFLICT (key) DO NOTHING;
INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('catalog.llm_max_systems', '20'::jsonb, 'number', 'compliance',
        'Limit systemów AI przemapowywanych w jednym przebiegu',
        'Przemapowanie modelem jest kolejkowane po wdrożeniu wydania; w jednym przebiegu zadania tła model analizuje najwyżej tyle systemów organizacji (koszt i czas rosną liniowo). Pozostałe trafiają do kolejnego przebiegu.',
        'systemów', 1, 200)
ON CONFLICT (key) DO NOTHING;

ALTER TABLE catalog_release_rollouts ADD COLUMN IF NOT EXISTS remap_status TEXT NOT NULL DEFAULT 'none';
ALTER TABLE catalog_release_rollouts ADD COLUMN IF NOT EXISTS remap_error  TEXT;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'catalog_release_rollouts_remap_status_check') THEN
        ALTER TABLE catalog_release_rollouts ADD CONSTRAINT catalog_release_rollouts_remap_status_check
            CHECK (remap_status IN ('none', 'pending', 'done', 'failed', 'skipped'));
    END IF;
END $$;

-- ── Prompt A: ekstrakcja różnicy katalogu z dokumentu (platforma) ───────────────────────────────────────────
CREATE TABLE IF NOT EXISTS catalog_extractions (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    release_id       UUID NOT NULL REFERENCES catalog_releases(id) ON DELETE CASCADE,
    base_release_id  UUID REFERENCES catalog_releases(id) ON DELETE SET NULL,
    document_id      UUID NOT NULL REFERENCES legal_documents(id) ON DELETE CASCADE,
    model            TEXT NOT NULL,
    status           TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'done', 'failed')),
    stats            JSONB NOT NULL DEFAULT '{}'::jsonb,   -- chunks, proposed, rejected_no_quote, rejected_schema, accepted, edited, rejected
    error            TEXT,
    created_by       UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at      TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS catalog_extractions_release_idx ON catalog_extractions (release_id, created_at DESC);
GRANT SELECT, INSERT, UPDATE ON catalog_extractions TO govai_app;

CREATE TABLE IF NOT EXISTS catalog_extraction_items (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    extraction_id     UUID NOT NULL REFERENCES catalog_extractions(id) ON DELETE CASCADE,
    position          INTEGER NOT NULL DEFAULT 0,
    requirement_key   TEXT,
    change_kind       TEXT NOT NULL CHECK (change_kind IN ('unchanged', 'new', 'changed', 'relaxed', 'withdrawn', 'date_shift', 'editorial')),
    article_ref       TEXT NOT NULL,
    quote             TEXT NOT NULL,
    quote_verified    BOOLEAN NOT NULL DEFAULT false,
    requirement_title TEXT,
    requirement_text  TEXT,
    risk_level        TEXT CHECK (risk_level IN ('unacceptable', 'high', 'limited', 'minimal')),
    addressee         TEXT NOT NULL DEFAULT 'both' CHECK (addressee IN ('provider', 'deployer', 'both')),
    applies_when      JSONB NOT NULL DEFAULT '{}'::jsonb,
    effective_from    DATE,
    effective_to      DATE,
    confidence        TEXT NOT NULL DEFAULT 'medium' CHECK (confidence IN ('high', 'medium', 'low')),
    note              TEXT,
    review_status     TEXT NOT NULL DEFAULT 'proposed' CHECK (review_status IN ('proposed', 'accepted', 'edited', 'rejected')),
    review_note       TEXT,
    reviewed_by       UUID REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at       TIMESTAMPTZ,
    requirement_id    UUID REFERENCES ai_act_requirements(id) ON DELETE SET NULL,   -- pozycja wydania utworzona po przyjęciu
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS catalog_extraction_items_extraction_idx ON catalog_extraction_items (extraction_id, position);
GRANT SELECT, INSERT, UPDATE ON catalog_extraction_items TO govai_app;

-- ── Prompt B: przemapowanie systemu AI po wdrożeniu wydania (organizacja) ───────────────────────────────────
CREATE TABLE IF NOT EXISTS compliance_remap_suggestions (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id     UUID NOT NULL,
    release_id    UUID NOT NULL REFERENCES catalog_releases(id) ON DELETE CASCADE,
    model         TEXT NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending_review' CHECK (status IN ('pending_review', 'applied', 'dismissed')),
    items         JSONB NOT NULL DEFAULT '[]'::jsonb,   -- per wymaganie: applies, reason, declaration_action, risk_review_suggested, actions[], confidence, deterministic, overridden
    stats         JSONB NOT NULL DEFAULT '{}'::jsonb,   -- items, high, medium, low, overridden, accepted, changed_by_human, actions_created
    error         TEXT,
    review_note   TEXT,
    reviewed_by   UUID,
    reviewed_at   TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, system_id, release_id),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE,
    FOREIGN KEY (tenant_id, reviewed_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (reviewed_by)
);
CREATE INDEX IF NOT EXISTS compliance_remap_suggestions_status_idx ON compliance_remap_suggestions (tenant_id, status, created_at DESC);
ALTER TABLE compliance_remap_suggestions ENABLE ROW LEVEL SECURITY;
ALTER TABLE compliance_remap_suggestions FORCE ROW LEVEL SECURITY;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = 'compliance_remap_suggestions' AND policyname = 'tenant_isolation') THEN
        CREATE POLICY tenant_isolation ON compliance_remap_suggestions USING (tenant_id = current_tenant_id()) WITH CHECK (tenant_id = current_tenant_id());
    END IF;
END $$;
GRANT SELECT, INSERT, UPDATE ON compliance_remap_suggestions TO govai_app;
