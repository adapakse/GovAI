-- 054: Wartość biznesowa systemów AI (plan Ricardo CEO-02/03, wskaźniki CEO-01, minimalnie CEO-06).
--
--   value_cases          uzasadnienie biznesowe systemu AI, wersjonowane (draft → submitted → validated | rejected);
--                        zmiana zwalidowanego przypadku = nowa wersja (draft), poprzednia zostaje jako historia
--   value_benefit_lines  korzyści roczne: cash_savings | released_capacity | additional_revenue | avoided_losses
--   value_cost_lines     koszty: licences | development | run_and_support | staff | infrastructure | other,
--                        jednorazowe (one_off) albo roczne (annual). Koszt użycia modeli liczy się z audit_log.cost_eur
--                        i jest informacyjny (nie wchodzi do walidowanego przypadku)
--   value_actuals        rzeczywiste wyniki per kwartał (osobno od szacunków), każdy kwartał walidowany przez Finanse
--
-- Kwoty w walucie organizacji (ustawienie value.currency); koszt modeli z audytu przelicza value.eur_rate (1 EUR = x).
-- Walidacja przez value.validate — osoba inna niż składający (organizacja demo z allow_self_approval: dopuszczalna
-- samoakceptacja). Jednostki organizacyjne (org_units z 031, ai_systems.org_unit_id) grupują portfel.
-- Uprawnienia value.manage, value.validate; rola bankowa finance. Idempotentna.

-- ── Uprawnienia ──────────────────────────────────────────────────────────────────────────────────────────────

INSERT INTO permissions (code, area, sort_order, reserved) VALUES
    ('value.manage', 'executive', 91, false),
    ('value.validate', 'executive', 92, false)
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
            'decisions.record','threads.post','threads.independent_opinion','committees.manage','sso.manage','tools.manage','tools.approve',
            'integrations.manage','value.manage','value.validate']),
        ('it_admin', 'Administrator IT', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings',
            'agents.status','agents.delete','agents.transfer','budgets.edit','audit.read','users.read','users.manage',
            'api_keys.manage','gateways.manage','providers.manage','policies.manage','requirements.manage',
            'settings.edit','demo.manage','lifecycle.submit','lifecycle.approve_technical','lifecycle.approve_production',
            'evidence.manage','remediation.manage','incidents.manage','threads.post','sso.manage','tools.manage','tools.approve',
            'integrations.manage']),
        ('compliance_officer', 'Compliance officer', ARRAY['audit.read','users.read','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','risk.assess','incidents.manage','incidents.close',
            'threads.post','threads.independent_opinion','tools.approve']),
        ('associate', 'Associate', ARRAY['agents.register','agents.registry_edit','oversight.decide','audit.read','lifecycle.submit',
            'evidence.manage','remediation.manage','threads.post']),
        ('reviewer', 'Recenzent', ARRAY['oversight.decide'])
    ),
    bank(role_code, role_name, perms) AS (VALUES
        ('business_owner', 'Właściciel biznesowy', ARRAY['agents.register','agents.registry_edit','audit.read',
            'lifecycle.submit','remediation.manage','evidence.manage','threads.post','value.manage']),
        ('cto', 'CTO / IT / CISO', ARRAY['agents.register','agents.registry_edit','agents.gateway_settings','agents.status',
            'agents.delete','agents.transfer','budgets.edit','audit.read','users.read','api_keys.manage','gateways.manage',
            'providers.manage','policies.manage','settings.edit','lifecycle.submit','lifecycle.approve_technical','incidents.manage',
            'incidents.close','evidence.manage','remediation.manage','threads.post','sso.manage','tools.manage','tools.approve',
            'integrations.manage']),
        ('compliance', 'Compliance', ARRAY['audit.read','users.read','requirements.manage','lifecycle.approve_classification',
            'compliance.validate','evidence.manage','remediation.manage','incidents.manage','incidents.close',
            'threads.post','threads.independent_opinion']),
        ('cro', 'CRO', ARRAY['audit.read','users.read','lifecycle.approve_risk','risk.assess','incidents.manage','incidents.close',
            'kri.manage','remediation.manage','threads.post','threads.independent_opinion','tools.approve']),
        ('ceo', 'CEO / zarząd', ARRAY['audit.read','risk.accept','decisions.record','lifecycle.approve_production','incidents.close',
            'threads.post','committees.manage']),
        ('risk_committee', 'Komitet Ryzyka', ARRAY['audit.read','lifecycle.approve_production','risk.accept','decisions.record',
            'threads.post']),
        ('finance', 'Finanse / kontroling', ARRAY['audit.read','value.validate','threads.post']),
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

-- ── Przypadki wartości ───────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS value_cases (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id         UUID NOT NULL,
    version           INTEGER NOT NULL,
    status            TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'submitted', 'validated', 'rejected')),
    summary           TEXT,
    assumptions       TEXT,
    horizon_years     INTEGER NOT NULL DEFAULT 3 CHECK (horizon_years BETWEEN 1 AND 10),
    created_by        UUID REFERENCES users(id) ON DELETE SET NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    submitted_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    submitted_at      TIMESTAMPTZ,
    validated_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    validated_by_name TEXT,
    validated_at      TIMESTAMPTZ,
    validation_note   TEXT,
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, system_id, version),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS value_cases_status_idx ON value_cases (tenant_id, status);

CREATE TABLE IF NOT EXISTS value_benefit_lines (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    case_id       UUID NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('cash_savings', 'released_capacity', 'additional_revenue', 'avoided_losses')),
    description   TEXT NOT NULL,
    annual_amount NUMERIC(14, 2) NOT NULL CHECK (annual_amount >= 0),
    -- uwolniona zdolność: godziny rocznie (informacyjnie; kwota = godziny × stawka, podana przez użytkownika)
    hours_per_year NUMERIC(12, 1),
    sort_order    INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (tenant_id, case_id) REFERENCES value_cases(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS value_benefit_lines_case_idx ON value_benefit_lines (case_id);

CREATE TABLE IF NOT EXISTS value_cost_lines (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    case_id       UUID NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('licences', 'development', 'run_and_support', 'staff', 'infrastructure', 'other')),
    description   TEXT NOT NULL,
    amount        NUMERIC(14, 2) NOT NULL CHECK (amount >= 0),
    recurrence    TEXT NOT NULL CHECK (recurrence IN ('one_off', 'annual')),
    sort_order    INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (tenant_id, case_id) REFERENCES value_cases(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS value_cost_lines_case_idx ON value_cost_lines (case_id);

-- ── Wyniki rzeczywiste ───────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS value_actuals (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    system_id         UUID NOT NULL,
    period            TEXT NOT NULL CHECK (period ~ '^[0-9]{4}-Q[1-4]$'),
    benefit_amount    NUMERIC(14, 2) NOT NULL CHECK (benefit_amount >= 0),
    cost_amount       NUMERIC(14, 2) NOT NULL CHECK (cost_amount >= 0),
    note              TEXT,
    status            TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'validated', 'rejected')),
    recorded_by       UUID REFERENCES users(id) ON DELETE SET NULL,
    recorded_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    validated_by      UUID REFERENCES users(id) ON DELETE SET NULL,
    validated_by_name TEXT,
    validated_at      TIMESTAMPTZ,
    validation_note   TEXT,
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, system_id, period),
    FOREIGN KEY (tenant_id, system_id) REFERENCES ai_systems(tenant_id, id) ON DELETE CASCADE
);

-- ── RLS i uprawnienia ────────────────────────────────────────────────────────────────────────────────────────

DO $$
DECLARE tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['value_cases', 'value_benefit_lines', 'value_cost_lines', 'value_actuals'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = tbl AND policyname = 'tenant_isolation') THEN
            EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_tenant_id()) '
                           'WITH CHECK (tenant_id = current_tenant_id())', tbl);
        END IF;
    END LOOP;
END $$;

GRANT SELECT, INSERT, UPDATE, DELETE ON value_cases, value_benefit_lines, value_cost_lines, value_actuals TO govai_app;

-- ── Ustawienia (organizacja może je zmienić) ─────────────────────────────────────────────────────────────────

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value, tenant_editable, label_i18n, description_i18n)
VALUES
    ('value.currency', '"EUR"'::jsonb, 'string', 'value',
     'Waluta wartości biznesowej',
     'Kod waluty (ISO 4217), w której organizacja podaje korzyści, koszty i wyniki rzeczywiste systemów AI, np. EUR albo PLN.',
     NULL, NULL, NULL, true,
     '{"en":"Business value currency","de":"Währung des Geschäftswerts","it":"Valuta del valore di business","es":"Moneda del valor de negocio","fr":"Devise de la valeur métier","ro":"Moneda valorii de business","ru":"Валюта бизнес-ценности","sl":"Valuta poslovne vrednosti","hr":"Valuta poslovne vrijednosti","pt":"Moeda do valor de negócio"}'::jsonb,
     '{"en":"Currency code (ISO 4217) in which the organisation enters benefits, costs and actual results of AI systems, e.g. EUR or PLN.","de":"Währungscode (ISO 4217), in dem die Organisation Nutzen, Kosten und Ist-Ergebnisse von KI-Systemen erfasst, z. B. EUR oder PLN.","it":"Codice valuta (ISO 4217) in cui l’organizzazione inserisce benefici, costi e risultati effettivi dei sistemi di IA, ad es. EUR o PLN.","es":"Código de moneda (ISO 4217) en el que la organización introduce beneficios, costes y resultados reales de los sistemas de IA, p. ej. EUR o PLN.","fr":"Code devise (ISO 4217) dans lequel l’organisation saisit les bénéfices, coûts et résultats réels des systèmes d’IA, p. ex. EUR ou PLN.","ro":"Codul monedei (ISO 4217) în care organizația introduce beneficiile, costurile și rezultatele reale ale sistemelor de IA, de ex. EUR sau PLN.","ru":"Код валюты (ISO 4217), в которой организация вводит выгоды, затраты и фактические результаты систем ИИ, например EUR или PLN.","sl":"Koda valute (ISO 4217), v kateri organizacija vnaša koristi, stroške in dejanske rezultate sistemov UI, npr. EUR ali PLN.","hr":"Kod valute (ISO 4217) u kojoj organizacija unosi koristi, troškove i stvarne rezultate sustava UI, npr. EUR ili PLN.","pt":"Código da moeda (ISO 4217) em que a organização regista benefícios, custos e resultados reais dos sistemas de IA, p. ex. EUR ou PLN."}'::jsonb),
    ('value.eur_rate', '1'::jsonb, 'number', 'value',
     'Kurs EUR dla kosztu modeli',
     'Ile jednostek waluty wartości biznesowej to 1 EUR. Przelicza koszt użycia modeli z dziennika audytowego (zawsze w EUR); dla EUR zostaw 1.',
     NULL, 0.0001, 100000, true,
     '{"en":"EUR rate for model cost","de":"EUR-Kurs für Modellkosten","it":"Tasso EUR per il costo dei modelli","es":"Tipo de cambio EUR para el coste de modelos","fr":"Taux EUR pour le coût des modèles","ro":"Curs EUR pentru costul modelelor","ru":"Курс EUR для стоимости моделей","sl":"Tečaj EUR za stroške modelov","hr":"Tečaj EUR za trošak modela","pt":"Taxa EUR para o custo dos modelos"}'::jsonb,
     '{"en":"How many units of the business value currency equal 1 EUR. Converts the model usage cost from the audit log (always in EUR); leave 1 for EUR.","de":"Wie viele Einheiten der Geschäftswertwährung 1 EUR entsprechen. Rechnet die Modellnutzungskosten aus dem Audit-Log (immer in EUR) um; für EUR 1 belassen.","it":"Quante unità della valuta del valore di business corrispondono a 1 EUR. Converte il costo d’uso dei modelli dal registro di audit (sempre in EUR); per EUR lasciare 1.","es":"Cuántas unidades de la moneda del valor de negocio equivalen a 1 EUR. Convierte el coste de uso de modelos del registro de auditoría (siempre en EUR); para EUR deje 1.","fr":"Combien d’unités de la devise de la valeur métier valent 1 EUR. Convertit le coût d’utilisation des modèles issu du journal d’audit (toujours en EUR) ; laisser 1 pour l’EUR.","ro":"Câte unități din moneda valorii de business reprezintă 1 EUR. Convertește costul de utilizare a modelelor din jurnalul de audit (mereu în EUR); pentru EUR lăsați 1.","ru":"Сколько единиц валюты бизнес-ценности равно 1 EUR. Пересчитывает стоимость использования моделей из журнала аудита (всегда в EUR); для EUR оставьте 1.","sl":"Koliko enot valute poslovne vrednosti je 1 EUR. Preračuna stroške uporabe modelov iz revizijskega dnevnika (vedno v EUR); za EUR pustite 1.","hr":"Koliko jedinica valute poslovne vrijednosti iznosi 1 EUR. Preračunava trošak korištenja modela iz revizijskog dnevnika (uvijek u EUR); za EUR ostavite 1.","pt":"Quantas unidades da moeda do valor de negócio equivalem a 1 EUR. Converte o custo de utilização dos modelos do registo de auditoria (sempre em EUR); para EUR deixe 1."}'::jsonb),
    ('value.high_roi_pct', '100'::jsonb, 'number', 'value',
     'Próg wysokiej wartości (ROI roczne)',
     'System ze zwalidowanym przypadkiem wartości i rocznym ROI co najmniej takim (wartość netto do kosztu rocznego) ma wysoką wartość w macierzy portfela. Poniżej — niska wartość.',
     '%', 0, 10000, true,
     '{"en":"High value threshold (annual ROI)","de":"Schwelle für hohen Wert (jährlicher ROI)","it":"Soglia di valore elevato (ROI annuo)","es":"Umbral de valor alto (ROI anual)","fr":"Seuil de valeur élevée (ROI annuel)","ro":"Prag de valoare ridicată (ROI anual)","ru":"Порог высокой ценности (годовой ROI)","sl":"Prag visoke vrednosti (letni ROI)","hr":"Prag visoke vrijednosti (godišnji ROI)","pt":"Limiar de valor elevado (ROI anual)"}'::jsonb,
     '{"en":"A system with a validated value case and an annual ROI at least this high (net value to annual cost) has high value in the portfolio matrix. Below it — low value.","de":"Ein System mit validiertem Wert-Case und einem jährlichen ROI mindestens in dieser Höhe (Nettowert zu Jahreskosten) hat in der Portfoliomatrix hohen Wert. Darunter — niedriger Wert.","it":"Un sistema con caso di valore validato e ROI annuo almeno pari a questo (valore netto su costo annuo) ha valore elevato nella matrice di portafoglio. Sotto — valore basso.","es":"Un sistema con caso de valor validado y ROI anual al menos igual a este (valor neto sobre coste anual) tiene valor alto en la matriz de cartera. Por debajo — valor bajo.","fr":"Un système avec un dossier de valeur validé et un ROI annuel au moins égal (valeur nette rapportée au coût annuel) a une valeur élevée dans la matrice du portefeuille. En dessous — valeur faible.","ro":"Un sistem cu caz de valoare validat și ROI anual cel puțin egal (valoare netă raportată la costul anual) are valoare ridicată în matricea portofoliului. Sub prag — valoare scăzută.","ru":"Система с утверждённым обоснованием ценности и годовым ROI не ниже этого значения (чистая ценность к годовым затратам) имеет высокую ценность в матрице портфеля. Ниже — низкую.","sl":"Sistem s potrjenim primerom vrednosti in letnim ROI vsaj te višine (neto vrednost glede na letne stroške) ima v matriki portfelja visoko vrednost. Pod pragom — nizko.","hr":"Sustav s potvrđenim slučajem vrijednosti i godišnjim ROI-jem barem ove visine (neto vrijednost prema godišnjem trošku) ima visoku vrijednost u matrici portfelja. Ispod — nisku.","pt":"Um sistema com caso de valor validado e ROI anual pelo menos igual a este (valor líquido sobre custo anual) tem valor elevado na matriz da carteira. Abaixo — valor baixo."}'::jsonb),
    ('value.risk_score_limit', '15'::jsonb, 'number', 'value',
     'Limit ryzyka portfela (wynik ryzyka)',
     'Otwarte ryzyko systemu z wynikiem (prawdopodobieństwo × wpływ) co najmniej takim, otwarty incydent krytyczny albo krytyczne naruszenie KRI systemu oznacza wysokie ryzyko. Limity ryzyka wygrywają z wartością: taki system nie dostaje rekomendacji „przyspiesz”.',
     NULL, 1, 25, true,
     '{"en":"Portfolio risk limit (risk score)","de":"Portfolio-Risikolimit (Risikowert)","it":"Limite di rischio del portafoglio (punteggio di rischio)","es":"Límite de riesgo de la cartera (puntuación de riesgo)","fr":"Limite de risque du portefeuille (score de risque)","ro":"Limita de risc a portofoliului (scor de risc)","ru":"Лимит риска портфеля (оценка риска)","sl":"Omejitev tveganja portfelja (ocena tveganja)","hr":"Ograničenje rizika portfelja (ocjena rizika)","pt":"Limite de risco da carteira (pontuação de risco)"}'::jsonb,
     '{"en":"An open risk of the system with a score (likelihood × impact) at least this high, an open critical incident or a critical KRI breach of the system means high risk. Risk limits override value: such a system never gets the “accelerate” recommendation.","de":"Ein offenes Risiko des Systems mit einem Wert (Wahrscheinlichkeit × Auswirkung) mindestens in dieser Höhe, ein offener kritischer Vorfall oder eine kritische KRI-Verletzung des Systems bedeutet hohes Risiko. Risikolimits haben Vorrang vor dem Wert: Ein solches System erhält nie die Empfehlung „beschleunigen“.","it":"Un rischio aperto del sistema con punteggio (probabilità × impatto) almeno pari a questo, un incidente critico aperto o una violazione critica di KRI del sistema indica rischio elevato. I limiti di rischio prevalgono sul valore: tale sistema non riceve mai la raccomandazione «accelerare».","es":"Un riesgo abierto del sistema con puntuación (probabilidad × impacto) al menos igual a esta, un incidente crítico abierto o una infracción crítica de KRI del sistema significa riesgo alto. Los límites de riesgo prevalecen sobre el valor: ese sistema nunca recibe la recomendación «acelerar».","fr":"Un risque ouvert du système avec un score (probabilité × impact) au moins égal, un incident critique ouvert ou un dépassement critique de KRI du système signifie un risque élevé. Les limites de risque priment sur la valeur : un tel système ne reçoit jamais la recommandation « accélérer ».","ro":"Un risc deschis al sistemului cu scor (probabilitate × impact) cel puțin egal, un incident critic deschis sau o încălcare critică a KRI a sistemului înseamnă risc ridicat. Limitele de risc au prioritate față de valoare: un astfel de sistem nu primește niciodată recomandarea „accelerează”.","ru":"Открытый риск системы с оценкой (вероятность × влияние) не ниже этого значения, открытый критический инцидент или критическое нарушение KRI системы означает высокий риск. Лимиты риска важнее ценности: такая система никогда не получает рекомендацию «ускорить».","sl":"Odprto tveganje sistema z oceno (verjetnost × vpliv) vsaj te višine, odprt kritičen incident ali kritična kršitev KRI sistema pomeni visoko tveganje. Omejitve tveganja imajo prednost pred vrednostjo: tak sistem nikoli ne dobi priporočila »pospeši«.","hr":"Otvoreni rizik sustava s ocjenom (vjerojatnost × utjecaj) barem ove visine, otvoreni kritični incident ili kritično kršenje KRI-ja sustava znači visok rizik. Ograničenja rizika imaju prednost pred vrijednošću: takav sustav nikada ne dobiva preporuku »ubrzaj«.","pt":"Um risco aberto do sistema com pontuação (probabilidade × impacto) pelo menos igual a esta, um incidente crítico aberto ou uma violação crítica de KRI do sistema significa risco elevado. Os limites de risco prevalecem sobre o valor: esse sistema nunca recebe a recomendação «acelerar»."}'::jsonb)
ON CONFLICT (key) DO NOTHING;
