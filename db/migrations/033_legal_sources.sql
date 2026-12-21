-- 033: Źródła prawa — skąd pobierać kolejne wersje aktów (krok 1h „Aktualizacja przepisów”, decyzje 20.12.2026).
--   legal_sources — katalog platformy (bez tenant_id): akt / wersja skonsolidowana / komunikat organu / opracowanie,
--                   z adresem publikacji, identyfikatorem (CELEX, Dz.U.), jurysdykcją, sposobem pozyskania
--                   (manual = zespół GOVai wgrywa tekst; strony EUR-Lex i LEX nie oddają treści bez przeglądarki
--                   lub logowania) i datą wersji. Wydania katalogu wymagań będą wskazywać te źródła.
-- Idempotentna (ON CONFLICT po identyfikatorze).

CREATE TABLE IF NOT EXISTS legal_sources (
    id              UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    key             TEXT NOT NULL UNIQUE,              -- stały identyfikator, np. eu-ai-act, eu-omnibus-2026-1744
    jurisdiction    TEXT NOT NULL,                     -- EU | PL | …
    kind            TEXT NOT NULL CHECK (kind IN ('regulation', 'amending_regulation', 'consolidated_text',
                                                   'national_act', 'implementing_act', 'authority_notice', 'commentary')),
    identifier      TEXT,                              -- CELEX 32024R1689, Dz.U. …
    title           TEXT NOT NULL,
    publisher       TEXT,                              -- EUR-Lex, Wolters Kluwer LEX, Ministerstwo Cyfryzacji…
    url             TEXT NOT NULL,
    fetch_method    TEXT NOT NULL DEFAULT 'manual' CHECK (fetch_method IN ('manual', 'rss', 'api')),
    fetch_notes     TEXT,                              -- jak pobrać kolejną wersję i na co uważać
    version_date    DATE,                              -- data wersji, którą znamy
    in_force_from   DATE,
    authoritative   BOOLEAN NOT NULL DEFAULT true,     -- false = opracowanie zewnętrzne, do potwierdzenia w źródle urzędowym
    notes           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
GRANT SELECT ON legal_sources TO govai_app;

INSERT INTO legal_sources (key, jurisdiction, kind, identifier, title, publisher, url, fetch_method, fetch_notes,
                           version_date, in_force_from, authoritative, notes) VALUES
    ('eu-ai-act', 'EU', 'regulation', 'CELEX:32024R1689',
     'Rozporządzenie (UE) 2024/1689 w sprawie ustanowienia zharmonizowanych przepisów dotyczących sztucznej inteligencji (AI Act)',
     'EUR-Lex', 'https://eur-lex.europa.eu/legal-content/PL/TXT/?uri=CELEX:32024R1689', 'manual',
     'Tekst renderowany skryptem — pobierać ręcznie (PDF/HTML z zakładki „Tekst” lub wersja skonsolidowana w EUR-Lex: zakładka „Informacje o dokumencie” → wersje skonsolidowane).',
     '2024-07-12', '2024-08-01', true, 'Akt bazowy. Stosowanie etapami (art. 113), zmienione Omnibusem 2026/1744.'),
    ('eu-ai-act-consolidated-lex', 'EU', 'consolidated_text', 'LEX 72359064',
     'AI Act — tekst skonsolidowany (wersja od 27 lipca 2026 r.)',
     'Wolters Kluwer LEX', 'https://sip.lex.pl/akty-prawne/dzienniki-UE/rozporzadzenie-2024-1689-w-sprawie-ustanowienia-zharmonizowanych-72359064/roz-13', 'manual',
     'Wymaga logowania do LEX. Lista wersji w nagłówku dokumentu („Wersja od”); przy nowej wersji pobrać tekst i porównać z poprzednim wydaniem katalogu.',
     '2026-07-27', '2026-07-27', true, 'Źródło robocze zespołu GOVai; źródłem urzędowym pozostaje EUR-Lex.'),
    ('eu-omnibus-2026-1744', 'EU', 'amending_regulation', 'Rozporządzenie (UE) 2026/1744',
     'Digital Omnibus on AI — rozporządzenie zmieniające AI Act z 8 lipca 2026 r.',
     'EUR-Lex', 'https://eur-lex.europa.eu/legal-content/PL/TXT/?uri=CELEX:32026R1744', 'manual',
     'Adres CELEX do potwierdzenia przez kancelarię (zbudowany z numeru aktu). Zmiany: terminy zał. III → 2.12.2027, zał. I → 2.8.2028, art. 5 lit. ba/bb i art. 50 ust. 2 od 2.12.2026.',
     '2026-07-08', '2026-07-27', true, 'Podstawa wydania katalogu EU/2.0.'),
    ('eu-omnibus-explorer', 'EU', 'commentary', NULL,
     'AI Act Explorer — podsumowanie zmian Digital Omnibus',
     'artificialintelligenceact.eu', 'https://artificialintelligenceact.eu/pl/ai-act-explorer/digital-omnibus/', 'manual',
     'Strona statyczna, czytelna automatycznie; opracowanie zewnętrzne — każdą datę i artykuł potwierdzić w Dzienniku Urzędowym.',
     NULL, NULL, false, 'Użyte do wstępnej listy zmian w wydaniu EU/2.0.'),
    ('pl-ustawa-o-systemach-si-2026', 'PL', 'national_act', 'Dz.U. 2026 poz. 1003',
     'Ustawa z dnia 3 lipca 2026 r. o systemach sztucznej inteligencji',
     'Dziennik Ustaw (ELI)', 'https://eli.gov.pl/api/acts/DU/2026/1003/text/O/D20261003.pdf', 'api',
     'ELI API Dziennika Ustaw: tekst ogłoszony pod /api/acts/DU/{rok}/{poz}/text/O/D{rok}{poz}.pdf; metadane i akty zmieniające pod https://eli.gov.pl/api/acts/DU/2026/1003 (JSON). Teksty jednolite po zmianach pojawiają się jako nowe pozycje — sprawdzać pole „akty zmieniające”. Kopia: Documents\GOVAI\legal.',
     '2026-07-27', '2026-08-11', true,
     'Krajowa ustawa wdrażająca AI Act: organ nadzoru rynku i pojedynczy punkt kontaktowy = Komisja Rozwoju i Bezpieczeństwa Sztucznej Inteligencji (art. 5); kontrola, postępowanie, układ (rozdz. 3–5), piaskownice (rozdz. 7), kary i przepisy karne (rozdz. 8), zmiany m.in. w ustawie o nadzorze nad rynkiem finansowym (art. 121). Wejście w życie 11.08.2026; art. 8–18 oraz rozdz. 3–5, 8 i 9 od 28.10.2026 (art. 127).'),
    ('pl-mc-ai-act-2026-12-02', 'PL', 'authority_notice', NULL,
     'AI Act — nowe zasady korzystania ze sztucznej inteligencji od 2 grudnia (komunikat Ministerstwa Cyfryzacji z 27.11.2026)',
     'Ministerstwo Cyfryzacji', 'https://www.gov.pl/web/cyfryzacja/ai-act--nowe-zasady-korzystania-ze-sztucznej-inteligencji-od-2-grudnia', 'manual',
     'Strona gov.pl czytelna automatycznie. Komunikaty MC o AI Act: https://www.gov.pl/web/cyfryzacja (szukać „AI Act”). Brak jeszcze polskiej ustawy o systemach SI i aktów wykonawczych — PL dziedziczy katalog EU.',
     '2026-11-27', '2026-12-02', true, 'Potwierdza stosowanie w Polsce art. 5 ust. 1 lit. ba/bb i art. 50 ust. 2 od 2.12.2026 wprost z rozporządzenia.')
ON CONFLICT (key) DO UPDATE SET
    jurisdiction = EXCLUDED.jurisdiction, kind = EXCLUDED.kind, identifier = EXCLUDED.identifier, title = EXCLUDED.title,
    publisher = EXCLUDED.publisher, url = EXCLUDED.url, fetch_method = EXCLUDED.fetch_method,
    fetch_notes = EXCLUDED.fetch_notes, version_date = EXCLUDED.version_date, in_force_from = EXCLUDED.in_force_from,
    authoritative = EXCLUDED.authoritative, notes = EXCLUDED.notes, updated_at = NOW();
