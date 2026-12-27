-- 040: Wersjonowany katalog wymagań (krok 1h „Aktualizacja przepisów”, część 1; decyzje 19–20.12.2026).
--   catalog_releases      — wydania katalogu per jurysdykcja (platforma, bez tenant_id): draft → in_review → published
--                           → superseded. Publikuje człowiek z nazwiska (reviewed_by) przez panel super-admina.
--   ai_act_requirements   — rozszerzenie: wydanie, źródło prawa, jurysdykcja, stały klucz między wersjami, reguła
--                           zastosowania (applies_when), daty obowiązywania, rodzaj zmiany, wiersz zastępowany,
--                           relacja do wymagania unijnego (nakładka krajowa), adresat, cytat.
--   legal_documents       — wgrane teksty aktów (plik + metadane) przypięte do legal_sources; treść w bazie albo w Blobie
--                           (ten sam magazyn co dowody, prefiks „platform/”).
--   system_obligations    — needs_revalidation: deklaracja odnosiła się do poprzedniej treści wymagania.
--   publish_catalog_release(…) — SECURITY DEFINER: publikacja wydania i przeniesienie deklaracji/dowodów/działań
--                           ze starych wierszy na nowe we wszystkich organizacjach (jedyna operacja międzyorganizacyjna).
-- Zgodność wsteczna: dotychczasowe wymagania platformy = wydanie EU/1.0 (published) z regułą „poziom ryzyka = X”,
-- więc dla obecnych klientów nic się nie zmienia. EU/2.0 (AI Act po Digital Omnibus 2026/1744) wchodzi jako
-- in_review — pozycje z prawdziwych zmian (bez fikcyjnych aktów), publikacja wymaga przeglądu prawnego.
-- Idempotentna.

-- ── Wydania katalogu ──────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS catalog_releases (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    jurisdiction   TEXT NOT NULL,
    version        TEXT NOT NULL,
    status         TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'in_review', 'published', 'superseded')),
    title          TEXT NOT NULL,
    notes          TEXT,
    source_ids     UUID[] NOT NULL DEFAULT '{}',
    prepared_by    TEXT,
    reviewed_by    TEXT,
    published_at   TIMESTAMPTZ,
    effective_from DATE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (jurisdiction, version)
);
GRANT SELECT, INSERT, UPDATE ON catalog_releases TO govai_app;
COMMENT ON TABLE catalog_releases IS 'Wydania katalogu wymagań per jurysdykcja; zapis tylko z panelu super-admina (040)';

-- ── Rozszerzenie katalogu wymagań ─────────────────────────────────────────────
ALTER TABLE ai_act_requirements
    ADD COLUMN IF NOT EXISTS release_id             UUID REFERENCES catalog_releases(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS source_id              UUID REFERENCES legal_sources(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS jurisdiction           TEXT NOT NULL DEFAULT 'EU',
    ADD COLUMN IF NOT EXISTS requirement_key        TEXT,
    ADD COLUMN IF NOT EXISTS applies_when           JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS effective_from         DATE,
    ADD COLUMN IF NOT EXISTS effective_to           DATE,
    ADD COLUMN IF NOT EXISTS change_kind            TEXT,
    ADD COLUMN IF NOT EXISTS supersedes_id          UUID REFERENCES ai_act_requirements(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS refines_requirement_id UUID REFERENCES ai_act_requirements(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS relation_kind          TEXT,
    ADD COLUMN IF NOT EXISTS addressee              TEXT NOT NULL DEFAULT 'both',
    ADD COLUMN IF NOT EXISTS informative            BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS quote                  TEXT;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ai_act_requirements_change_kind_check') THEN
        ALTER TABLE ai_act_requirements ADD CONSTRAINT ai_act_requirements_change_kind_check
            CHECK (change_kind IS NULL OR change_kind IN ('unchanged', 'new', 'changed', 'relaxed', 'withdrawn', 'date_shift', 'editorial'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ai_act_requirements_relation_kind_check') THEN
        ALTER TABLE ai_act_requirements ADD CONSTRAINT ai_act_requirements_relation_kind_check
            CHECK (relation_kind IS NULL OR relation_kind IN ('refines', 'adds', 'excludes'));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ai_act_requirements_addressee_check') THEN
        ALTER TABLE ai_act_requirements ADD CONSTRAINT ai_act_requirements_addressee_check
            CHECK (addressee IN ('provider', 'deployer', 'both'));
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_requirements_release ON ai_act_requirements (release_id);
CREATE INDEX IF NOT EXISTS idx_requirements_key ON ai_act_requirements (requirement_key) WHERE requirement_key IS NOT NULL;

ALTER TABLE system_obligations ADD COLUMN IF NOT EXISTS needs_revalidation BOOLEAN NOT NULL DEFAULT false;

-- ── Dokumenty źródeł prawa ────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS legal_documents (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id     UUID NOT NULL REFERENCES legal_sources(id) ON DELETE CASCADE,
    file_name     TEXT NOT NULL,
    mime_type     TEXT NOT NULL,
    size_bytes    BIGINT NOT NULL,
    sha256        TEXT NOT NULL,
    storage       TEXT NOT NULL DEFAULT 'db' CHECK (storage IN ('db', 'blob')),
    storage_ref   TEXT,
    content       BYTEA,
    version_date  DATE,
    note          TEXT,
    uploaded_by   UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_legal_documents_source ON legal_documents (source_id, created_at DESC);
GRANT SELECT, INSERT ON legal_documents TO govai_app;
GRANT INSERT, UPDATE ON legal_sources TO govai_app;
COMMENT ON TABLE legal_documents IS 'Wgrane teksty aktów (plik + metadane) dla legal_sources; tylko dopisywane (040)';

-- ── Klucz wymagania z artykułu (stały między wydaniami) ───────────────────────
CREATE OR REPLACE FUNCTION requirement_key_from_ref(p_jurisdiction text, p_article_ref text) RETURNS text
LANGUAGE sql IMMUTABLE AS $$
    SELECT lower(p_jurisdiction) || '.' ||
           trim(both '_' from regexp_replace(lower(translate(p_article_ref, 'ąćęłńóśźżĄĆĘŁŃÓŚŹŻ', 'acelnoszzACELNOSZZ')),
                                             '[^a-z0-9]+', '_', 'g'))
$$;

-- ── Wydanie bazowe EU/1.0: dotychczasowe wymagania platformy ──────────────────
INSERT INTO catalog_releases (jurisdiction, version, status, title, notes, prepared_by, reviewed_by, published_at, effective_from)
SELECT 'EU', '1.0', 'published', 'AI Act — rozporządzenie (UE) 2024/1689 (katalog bazowy)',
       'Wydanie bazowe: wymagania platformy sprzed wersjonowania katalogu, reguła zastosowania = poziom ryzyka.',
       'GOVai', 'GOVai', NOW(), DATE '2024-08-01'
WHERE NOT EXISTS (SELECT 1 FROM catalog_releases WHERE jurisdiction = 'EU' AND version = '1.0');

UPDATE ai_act_requirements r
   SET release_id      = (SELECT id FROM catalog_releases WHERE jurisdiction = 'EU' AND version = '1.0'),
       source_id       = COALESCE(r.source_id, (SELECT id FROM legal_sources WHERE key = 'eu-ai-act')),
       requirement_key = COALESCE(r.requirement_key, requirement_key_from_ref('EU', r.article_ref)),
       applies_when    = CASE WHEN r.applies_when = '{}'::jsonb THEN jsonb_build_object('risk_levels', jsonb_build_array(r.risk_level::text))
                              ELSE r.applies_when END,
       change_kind     = COALESCE(r.change_kind, 'unchanged')
 WHERE r.tenant_id IS NULL AND r.release_id IS NULL;

-- ── EU/2.0: AI Act po Digital Omnibus (rozporządzenie 2026/1744) — do przeglądu prawnego ──
INSERT INTO catalog_releases (jurisdiction, version, status, title, notes, prepared_by, effective_from, source_ids)
SELECT 'EU', '2.0', 'in_review', 'AI Act po Digital Omnibus — rozporządzenie (UE) 2026/1744',
       'Pozycje przygotowane z opracowania AI Act Explorer i komunikatu MC z 27.11.2026; daty potwierdzone 21.12.2026. '
       'Przed publikacją kancelaria potwierdza każdą pozycję w Dzienniku Urzędowym i uzupełnia cytaty (pole quote).',
       'GOVai', DATE '2026-07-27',
       ARRAY(SELECT id FROM legal_sources WHERE key IN ('eu-omnibus-2026-1744', 'eu-ai-act-consolidated-lex', 'eu-omnibus-explorer'))
WHERE NOT EXISTS (SELECT 1 FROM catalog_releases WHERE jurisdiction = 'EU' AND version = '2.0');

DO $$
DECLARE
    v_r10  uuid := (SELECT id FROM catalog_releases WHERE jurisdiction = 'EU' AND version = '1.0');
    v_r20  uuid := (SELECT id FROM catalog_releases WHERE jurisdiction = 'EU' AND version = '2.0');
    v_src  uuid := (SELECT id FROM legal_sources WHERE key = 'eu-omnibus-2026-1744');
    v_key  text;
    v_old  ai_act_requirements%ROWTYPE;
BEGIN
    -- 1) Przesunięcie terminów dla obowiązków wysokiego ryzyka z załącznika III: stosowanie od 2.12.2027.
    --    Treść bez zmian (kopiowana z EU/1.0) → deklaracje przechodzą 1:1; art. 11 złagodzony (uproszczona
    --    dokumentacja dla MŚP i małych spółek o średniej kapitalizacji) → deklaracje do ponownej walidacji.
    FOREACH v_key IN ARRAY ARRAY['eu.art_9', 'eu.art_10', 'eu.art_11', 'eu.art_13', 'eu.art_14', 'eu.art_15', 'eu.art_17',
                                 'eu.art_43', 'eu.art_49', 'eu.art_26_ust_2', 'eu.art_26_ust_5', 'eu.art_26_ust_6',
                                 'eu.art_26_ust_8', 'eu.art_27'] LOOP
        SELECT * INTO v_old FROM ai_act_requirements WHERE tenant_id IS NULL AND release_id = v_r10 AND requirement_key = v_key;
        IF v_old.id IS NULL THEN CONTINUE; END IF;
        INSERT INTO ai_act_requirements (tenant_id, risk_level, article_ref, requirement_title, requirement_text, active, sort_order,
                                         default_severity, default_deadline_days, decl_key, title_i18n, text_i18n,
                                         release_id, source_id, jurisdiction, requirement_key, applies_when, effective_from,
                                         change_kind, supersedes_id, addressee, quote)
        SELECT NULL, v_old.risk_level, v_old.article_ref, v_old.requirement_title,
               CASE WHEN v_key = 'eu.art_11'
                    THEN v_old.requirement_text || E'\n\nPo Digital Omnibus (2026/1744): dostawcy będący MŚP albo małymi spółkami o średniej kapitalizacji mogą prowadzić dokumentację techniczną w uproszczonej formie (art. 11 w zw. z art. 63).'
                    ELSE v_old.requirement_text END,
               false, v_old.sort_order, v_old.default_severity, v_old.default_deadline_days, v_old.decl_key,
               CASE WHEN v_key = 'eu.art_11' THEN '{}'::jsonb ELSE v_old.title_i18n END,
               CASE WHEN v_key = 'eu.art_11' THEN '{}'::jsonb ELSE v_old.text_i18n END,
               v_r20, v_src, 'EU', v_key,
               jsonb_build_object('risk_levels', jsonb_build_array('high'), 'high_risk_basis', jsonb_build_array('annex_iii')),
               DATE '2027-12-02',
               CASE WHEN v_key = 'eu.art_11' THEN 'relaxed' ELSE 'date_shift' END,
               v_old.id, v_old.addressee, NULL
        WHERE NOT EXISTS (SELECT 1 FROM ai_act_requirements WHERE release_id = v_r20 AND requirement_key = v_key);
    END LOOP;

    -- 2) Art. 50 ust. 4: okres przejściowy dla systemów generujących treści syntetyczne wprowadzonych przed 2.8.2026 — do 2.12.2026.
    SELECT * INTO v_old FROM ai_act_requirements WHERE tenant_id IS NULL AND release_id = v_r10 AND requirement_key = 'eu.art_50_ust_4';
    IF v_old.id IS NOT NULL THEN
        INSERT INTO ai_act_requirements (tenant_id, risk_level, article_ref, requirement_title, requirement_text, active, sort_order,
                                         default_severity, default_deadline_days, decl_key, title_i18n, text_i18n,
                                         release_id, source_id, jurisdiction, requirement_key, applies_when, effective_from,
                                         change_kind, supersedes_id, addressee)
        SELECT NULL, v_old.risk_level, v_old.article_ref, v_old.requirement_title, v_old.requirement_text, false, v_old.sort_order,
               v_old.default_severity, v_old.default_deadline_days, v_old.decl_key, v_old.title_i18n, v_old.text_i18n,
               v_r20, v_src, 'EU', 'eu.art_50_ust_4',
               jsonb_build_object('risk_levels', jsonb_build_array('limited')),
               DATE '2026-12-02', 'date_shift', v_old.id, 'provider'
        WHERE NOT EXISTS (SELECT 1 FROM ai_act_requirements WHERE release_id = v_r20 AND requirement_key = 'eu.art_50_ust_4');
    END IF;

    -- 3) Nowe pozycje (bez odpowiednika w EU/1.0).
    INSERT INTO ai_act_requirements (tenant_id, risk_level, article_ref, requirement_title, requirement_text, active, sort_order,
                                     default_severity, default_deadline_days, decl_key, release_id, source_id, jurisdiction,
                                     requirement_key, applies_when, effective_from, change_kind, addressee, informative)
    SELECT NULL, x.risk_level::risk_level, x.article_ref, x.title, x.body, false, x.sort_order, x.severity, 30, x.decl_key,
           v_r20, v_src, 'EU', x.key, x.applies_when::jsonb, x.eff, 'new', x.addressee, x.informative
    FROM (VALUES
        ('unacceptable', 'Art. 5 ust. 1 lit. ba', 'Zakaz: materiały intymne bez zgody',
         'Zakazane jest wprowadzanie do obrotu, oddawanie do użytku lub wykorzystywanie systemów AI tworzących lub rozpowszechniających materiały o charakterze intymnym albo seksualnym przedstawiające rzeczywiste osoby bez ich zgody. Stosowanie od 2 grudnia 2026 r.',
         20, 'critical', 'art5_ba_intimate_material', 'eu.art_5_ust_1_lit_ba', '{"risk_levels":["unacceptable"]}', DATE '2026-12-02', 'both', false),
        ('high', 'Art. 4a', 'Dane szczególnych kategorii do wykrywania stronniczości',
         'Dostawca systemu wysokiego ryzyka może przetwarzać dane szczególnych kategorii wyłącznie w zakresie niezbędnym do wykrywania i korygowania stronniczości, z zabezpieczeniami (pseudonimizacja, ograniczenie dostępu, usunięcie po zakończeniu). Dla podmiotu stosującego pozycja informacyjna: wymagać od dostawcy potwierdzenia zabezpieczeń.',
         5, 'major', 'art4a_bias_special_categories', 'eu.art_4a', '{"risk_levels":["high"]}', DATE '2026-07-27', 'provider', false),
        ('high', 'Art. 6', 'Zawężenie pojęcia elementu bezpieczeństwa (zał. I)',
         'System, który jedynie wspiera użytkownika i nie pełni funkcji bezpieczeństwa produktu, nie jest elementem bezpieczeństwa w rozumieniu załącznika I. Systemy oznaczone jako wysokiego ryzyka na podstawie zał. I wymagają przeglądu klasyfikacji (propozycja, nie zmiana automatyczna).',
         6, 'major', NULL, 'eu.art_6_safety_component', '{"risk_levels":["high"],"high_risk_basis":["annex_i"]}', DATE '2026-07-27', 'both', true),
        ('high', 'Art. 6 ust. 1 / art. 113', 'Systemy wysokiego ryzyka z załącznika I: stosowanie od 2 sierpnia 2028 r.',
         'Dla systemów wysokiego ryzyka będących elementem bezpieczeństwa produktu (załącznik I) obowiązki rozdziału III stosuje się od 2 sierpnia 2028 r. Pozycja informacyjna — terminy obowiązków art. 9–17, 26, 27, 43, 49 dla tych systemów liczą się od tej daty.',
         7, 'minor', NULL, 'eu.annex_i_dates', '{"risk_levels":["high"],"high_risk_basis":["annex_i"]}', DATE '2028-08-02', 'both', true),
        ('high', 'Art. 63', 'Uproszczenia dla MŚP i małych spółek o średniej kapitalizacji',
         'Dostawcy będący MŚP albo małymi spółkami o średniej kapitalizacji korzystają z uproszczonej dokumentacji technicznej i uproszczonego systemu zarządzania jakością. Pozycja informacyjna — warunek zależy od wielkości organizacji (pole profilu organizacji w kolejnym kroku).',
         75, 'minor', NULL, 'eu.art_63', '{"risk_levels":["high"]}', DATE '2026-07-27', 'provider', true),
        ('high', 'Art. 57, art. 60a', 'Piaskownice regulacyjne i testy w warunkach rzeczywistych',
         'Każde państwo członkowskie zapewnia krajową piaskownicę regulacyjną AI do 2 sierpnia 2027 r.; dopuszczone testy w warunkach rzeczywistych poza piaskownicą na warunkach art. 60a. Pozycja informacyjna — możliwość, nie obowiązek; etap „pilot” w cyklu życia może wskazywać udział w piaskownicy.',
         150, 'minor', NULL, 'eu.art_57_60a', '{"risk_levels":["high"]}', DATE '2026-07-27', 'both', true),
        ('high', 'Art. 75a–75d, art. 77', 'Nadzór Urzędu ds. AI i dostęp organów do dokumentacji',
         'Urząd ds. AI uzyskuje uprawnienia nadzorcze wobec systemów wysokiego ryzyka opartych na modelach ogólnego przeznaczenia; organy ochrony praw podstawowych mogą żądać dostępu do dokumentacji systemu. Podmiot stosujący udostępnia dokumentację na żądanie — pozycja informacyjna.',
         160, 'minor', NULL, 'eu.art_75a_77', '{"risk_levels":["high"]}', DATE '2026-07-27', 'deployer', true)
    ) AS x(risk_level, article_ref, title, body, sort_order, severity, decl_key, key, applies_when, eff, addressee, informative)
    WHERE v_r20 IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM ai_act_requirements WHERE release_id = v_r20 AND requirement_key = x.key);
END $$;

-- ── Publikacja wydania ────────────────────────────────────────────────────────
-- Woła ją API super-admina w trybie platformy. SECURITY DEFINER (właściciel govai omija RLS), bo przenosi deklaracje,
-- powiązania dowodów i działania ze starych wierszy na nowe we WSZYSTKICH organizacjach:
--   unchanged / editorial / date_shift → kopia 1:1 ze statusami;
--   changed / relaxed                  → kopia z validation_status = 'pending' i needs_revalidation = true;
--   new                                → nic (luka do zadeklarowania); withdrawn → nic (wiersz zastępowany gaśnie).
-- Poprzednie wydanie tej jurysdykcji → superseded; wiersze wydania → active; wiersze zastępowane → nieaktywne.
-- Powiadomienia o zmianie i migawki różnic per system (kolejny PR kroku 1h) wejdą obok tej funkcji — tu tylko stan.
CREATE OR REPLACE FUNCTION publish_catalog_release(p_release uuid, p_reviewed_by text)
RETURNS TABLE (moved_obligations integer, revalidation integer, superseded_release uuid)
LANGUAGE plpgsql SECURITY DEFINER AS $$
DECLARE
    v_rel   catalog_releases%ROWTYPE;
    v_prev  uuid;
    v_moved integer := 0;
    v_reval integer := 0;
    v_n     integer;
    v_new   RECORD;
BEGIN
    SELECT * INTO v_rel FROM catalog_releases WHERE id = p_release FOR UPDATE;
    IF v_rel.id IS NULL THEN RAISE EXCEPTION 'release_not_found' USING ERRCODE = 'no_data_found'; END IF;
    IF v_rel.status NOT IN ('draft', 'in_review') THEN RAISE EXCEPTION 'release_not_publishable' USING ERRCODE = 'check_violation'; END IF;

    SELECT id INTO v_prev FROM catalog_releases
     WHERE jurisdiction = v_rel.jurisdiction AND status = 'published' AND id <> p_release
     ORDER BY published_at DESC LIMIT 1;

    FOR v_new IN SELECT id, supersedes_id, change_kind, effective_from FROM ai_act_requirements
                  WHERE release_id = p_release AND tenant_id IS NULL LOOP
        IF v_new.supersedes_id IS NOT NULL AND v_new.change_kind IN ('unchanged', 'editorial', 'date_shift', 'changed', 'relaxed') THEN
            INSERT INTO system_obligations (tenant_id, system_id, requirement_id, declared_status, declared_note, declared_by, declared_at,
                                            validation_status, validation_note, validated_by, validated_at, needs_revalidation)
            SELECT o.tenant_id, o.system_id, v_new.id, o.declared_status, o.declared_note, o.declared_by, o.declared_at,
                   CASE WHEN v_new.change_kind IN ('changed', 'relaxed') THEN 'pending' ELSE o.validation_status END,
                   CASE WHEN v_new.change_kind IN ('changed', 'relaxed') THEN NULL ELSE o.validation_note END,
                   CASE WHEN v_new.change_kind IN ('changed', 'relaxed') THEN NULL ELSE o.validated_by END,
                   CASE WHEN v_new.change_kind IN ('changed', 'relaxed') THEN NULL ELSE o.validated_at END,
                   v_new.change_kind IN ('changed', 'relaxed')
              FROM system_obligations o WHERE o.requirement_id = v_new.supersedes_id
            ON CONFLICT (tenant_id, system_id, requirement_id) DO NOTHING;
            GET DIAGNOSTICS v_n = ROW_COUNT;
            v_moved := v_moved + v_n;
            IF v_new.change_kind IN ('changed', 'relaxed') THEN v_reval := v_reval + v_n; END IF;

            INSERT INTO evidence_requirements (tenant_id, evidence_id, requirement_id)
            SELECT er.tenant_id, er.evidence_id, v_new.id FROM evidence_requirements er WHERE er.requirement_id = v_new.supersedes_id
            ON CONFLICT DO NOTHING;
            UPDATE remediation_actions SET requirement_id = v_new.id WHERE requirement_id = v_new.supersedes_id;
        END IF;
        IF v_new.supersedes_id IS NOT NULL THEN
            UPDATE ai_act_requirements SET active = false, effective_to = COALESCE(effective_to, CURRENT_DATE)
             WHERE id = v_new.supersedes_id;
        END IF;
    END LOOP;

    UPDATE ai_act_requirements SET active = true WHERE release_id = p_release AND tenant_id IS NULL;
    IF v_prev IS NOT NULL THEN
        UPDATE catalog_releases SET status = 'superseded', updated_at = NOW() WHERE id = v_prev;
    END IF;
    UPDATE catalog_releases SET status = 'published', reviewed_by = p_reviewed_by, published_at = NOW(), updated_at = NOW()
     WHERE id = p_release;
    RETURN QUERY SELECT v_moved, v_reval, v_prev;
END $$;
REVOKE ALL ON FUNCTION publish_catalog_release(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION publish_catalog_release(uuid, text) TO govai_app;
