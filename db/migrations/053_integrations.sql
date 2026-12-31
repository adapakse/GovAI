-- 053: Integracje — webhooki zdarzeń i eksport do Microsoft Sentinel (etap 3d; plan: SIEM / ITSM przez webhook).
--
--   integration_events     kanoniczny strumień zdarzeń organizacji (koperta govai.event.v1, tylko metadane — bez treści
--                          promptów, odpowiedzi, sekretów i argumentów narzędzi). Zbiera go zadanie tła z tabel źródłowych
--                          (audyt, incydenty, KRI, nadzór, cykl życia, dostęp, narzędzia, przepisy, bramki, dostawcy) —
--                          tylko dla organizacji z aktywną integracją; id zdarzenia deterministyczne (idempotencja),
--                          seq rosnący = kursor eksportu do SIEM bez dziur (zbieranie per organizacja pod blokadą doradczą)
--   integration_cursors    kursor per (organizacja, źródło): ostatni (czas, id) przetworzony z tabeli źródłowej
--   integration_watch      ostatni znany stan obiektów bez historii zmian (bramka stale/offline, zdrowie dostawcy)
--   webhook_endpoints      odbiorcy HTTPS z filtrem typów i wagi; sekret podpisu HMAC zaszyfrowany (secret_box),
--                          rotacja z okresem nakładania (stary sekret podpisuje równolegle 24 h)
--   webhook_deliveries     kolejka dostarczeń (at-least-once, ponowienia z odczekaniem do 24 h, blokada SKIP LOCKED)
--   siem_connectors        konektory SIEM (kind = sentinel; Splunk HEC / Elastic dodadzą się jako kolejne kind)
--   integration_audit      dziennik zmian konfiguracji integracji (tylko dopisywany)
--
-- Uprawnienie integrations.manage. Ustawienia: integrations.allow_private_targets (tylko platforma — instancje
-- dedykowane; w SaaS dopuszczenie adresów prywatnych otwierałoby SSRF do sieci platformy),
-- integrations.webhook_max_failures. Idempotentna.

-- ── Uprawnienie ──────────────────────────────────────────────────────────────────────────────────────────────

INSERT INTO permissions (code, area, sort_order, reserved) VALUES ('integrations.manage', 'admin', 48, false)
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
            'integrations.manage']),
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
            'lifecycle.submit','remediation.manage','evidence.manage','threads.post']),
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

-- ── Ustawienia ───────────────────────────────────────────────────────────────────────────────────────────────

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value, tenant_editable)
VALUES ('integrations.allow_private_targets', 'false'::jsonb, 'bool', 'security',
        'Integracje: dopuszczenie adresów prywatnych',
        'Pozwala kierować webhooki i konektory SIEM na adresy prywatne (sieć wewnętrzna, localhost) i bez HTTPS. Tylko dla instancji dedykowanych w sieci klienta — w SaaS otwierałoby dostęp do sieci platformy (SSRF). Ustawia wyłącznie administrator platformy.',
        NULL, NULL, NULL, false),
       ('integrations.webhook_max_failures', '10'::jsonb, 'number', 'security',
        'Integracje: porażki do wyłączenia webhooka',
        'Po tylu kolejnych nieudanych dostarczeniach odbiorca webhooka jest automatycznie wyłączany, a administratorzy integracji dostają powiadomienie.',
        NULL, 1, 100, true)
ON CONFLICT (key) DO NOTHING;

UPDATE app_settings SET label_i18n = '{"en":"Integrations: allow private targets","de":"Integrationen: private Ziele zulassen","it":"Integrazioni: consenti destinazioni private","es":"Integraciones: permitir destinos privados","fr":"Intégrations : autoriser les cibles privées","ro":"Integrări: permite destinații private","ru":"Интеграции: разрешить частные адреса","sl":"Integracije: dovoli zasebne cilje","hr":"Integracije: dopusti privatne odredišne adrese","pt":"Integrações: permitir destinos privados"}'::jsonb,
       description_i18n = '{"en":"Allows webhooks and SIEM connectors to target private addresses (internal network, localhost) and plain HTTP. For dedicated instances in the customer network only — in SaaS it would expose the platform network (SSRF). Set by the platform administrator only.","de":"Erlaubt Webhooks und SIEM-Konnektoren private Adressen (internes Netz, localhost) und HTTP ohne TLS. Nur für dedizierte Instanzen im Kundennetz — im SaaS würde dies das Plattformnetz öffnen (SSRF). Nur durch den Plattformadministrator.","it":"Consente a webhook e connettori SIEM di usare indirizzi privati (rete interna, localhost) e HTTP senza TLS. Solo per istanze dedicate nella rete del cliente: nel SaaS esporrebbe la rete della piattaforma (SSRF). Lo imposta solo l’amministratore della piattaforma.","es":"Permite que los webhooks y conectores SIEM apunten a direcciones privadas (red interna, localhost) y HTTP sin TLS. Solo para instancias dedicadas en la red del cliente: en SaaS expondría la red de la plataforma (SSRF). Solo lo configura el administrador de la plataforma.","fr":"Autorise les webhooks et connecteurs SIEM vers des adresses privées (réseau interne, localhost) et en HTTP simple. Uniquement pour les instances dédiées dans le réseau du client — en SaaS, cela exposerait le réseau de la plateforme (SSRF). Réglé uniquement par l’administrateur de la plateforme.","ro":"Permite webhookurilor și conectorilor SIEM adrese private (rețea internă, localhost) și HTTP fără TLS. Doar pentru instanțe dedicate în rețeaua clientului — în SaaS ar expune rețeaua platformei (SSRF). Se setează doar de administratorul platformei.","ru":"Разрешает вебхукам и коннекторам SIEM частные адреса (внутренняя сеть, localhost) и HTTP без TLS. Только для выделенных экземпляров в сети клиента — в SaaS это открыло бы сеть платформы (SSRF). Задаёт только администратор платформы.","sl":"Dovoli webhookom in konektorjem SIEM zasebne naslove (notranje omrežje, localhost) in HTTP brez TLS. Samo za namenske instance v omrežju stranke — v SaaS bi to odprlo omrežje platforme (SSRF). Nastavi ga le skrbnik platforme.","hr":"Dopušta webhookovima i SIEM konektorima privatne adrese (interna mreža, localhost) i HTTP bez TLS-a. Samo za namjenske instance u mreži klijenta — u SaaS-u bi to otvorilo mrežu platforme (SSRF). Postavlja ga samo administrator platforme.","pt":"Permite que webhooks e conectores SIEM usem endereços privados (rede interna, localhost) e HTTP sem TLS. Apenas para instâncias dedicadas na rede do cliente — em SaaS exporia a rede da plataforma (SSRF). Definido apenas pelo administrador da plataforma."}'::jsonb
 WHERE key = 'integrations.allow_private_targets';

UPDATE app_settings SET label_i18n = '{"en":"Integrations: failures before disabling a webhook","de":"Integrationen: Fehlschläge bis zur Deaktivierung eines Webhooks","it":"Integrazioni: errori prima di disattivare un webhook","es":"Integraciones: fallos antes de desactivar un webhook","fr":"Intégrations : échecs avant désactivation d’un webhook","ro":"Integrări: eșecuri până la dezactivarea unui webhook","ru":"Интеграции: сбоев до отключения вебхука","sl":"Integracije: neuspehi do izklopa webhooka","hr":"Integracije: neuspjesi do isključivanja webhooka","pt":"Integrações: falhas antes de desativar um webhook"}'::jsonb,
       description_i18n = '{"en":"After this many consecutive failed deliveries the webhook receiver is disabled automatically and integration administrators are notified.","de":"Nach so vielen aufeinanderfolgenden fehlgeschlagenen Zustellungen wird der Webhook-Empfänger automatisch deaktiviert und die Integrationsadministratoren werden benachrichtigt.","it":"Dopo questo numero di consegne fallite consecutive il destinatario del webhook viene disattivato automaticamente e gli amministratori delle integrazioni ricevono una notifica.","es":"Tras este número de entregas fallidas consecutivas, el receptor del webhook se desactiva automáticamente y se avisa a los administradores de integraciones.","fr":"Après ce nombre d’échecs de livraison consécutifs, le destinataire du webhook est désactivé automatiquement et les administrateurs des intégrations sont notifiés.","ro":"După acest număr de livrări eșuate consecutive, destinatarul webhookului este dezactivat automat, iar administratorii integrărilor sunt notificați.","ru":"После стольких неудачных доставок подряд получатель вебхука автоматически отключается, а администраторы интеграций получают уведомление.","sl":"Po toliko zaporednih neuspelih dostavah se prejemnik webhooka samodejno izklopi, skrbniki integracij pa dobijo obvestilo.","hr":"Nakon toliko uzastopnih neuspjelih isporuka primatelj webhooka automatski se isključuje, a administratori integracija dobivaju obavijest.","pt":"Após este número de entregas falhadas consecutivas, o recetor do webhook é desativado automaticamente e os administradores de integrações são notificados."}'::jsonb
 WHERE key = 'integrations.webhook_max_failures';

-- ── Strumień zdarzeń ─────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS integration_events (
    tenant_id     UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    id            UUID NOT NULL,                              -- uuid5(źródło, wiersz, typ) — ten sam wiersz = to samo zdarzenie
    seq           BIGINT GENERATED ALWAYS AS IDENTITY,
    type          TEXT NOT NULL,
    severity      TEXT NOT NULL CHECK (severity IN ('info', 'low', 'medium', 'high', 'critical')),
    occurred_at   TIMESTAMPTZ NOT NULL,
    source        TEXT NOT NULL,
    subject_type  TEXT,
    subject_id    TEXT,
    subject_name  TEXT,
    actor_type    TEXT,
    actor_id      TEXT,
    data          JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, id)
);
CREATE INDEX IF NOT EXISTS integration_events_seq_idx ON integration_events (tenant_id, seq);
CREATE INDEX IF NOT EXISTS integration_events_created_idx ON integration_events (created_at);

CREATE TABLE IF NOT EXISTS integration_cursors (
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    source      TEXT NOT NULL,
    last_ts     TIMESTAMPTZ NOT NULL,
    last_id     TEXT NOT NULL DEFAULT '',
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, source)
);

CREATE TABLE IF NOT EXISTS integration_watch (
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    key         TEXT NOT NULL,                                -- np. gateway:<id>, provider:<id>
    state       TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, key)
);

-- ── Webhooki ─────────────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS webhook_endpoints (
    id                          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id                   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    name                        TEXT NOT NULL,
    url                         TEXT NOT NULL,
    enabled                     BOOLEAN NOT NULL DEFAULT true,
    event_types                 TEXT[] NOT NULL,
    min_severity                TEXT NOT NULL DEFAULT 'info' CHECK (min_severity IN ('info', 'low', 'medium', 'high', 'critical')),
    secret_encrypted            TEXT NOT NULL,
    secret_last4                TEXT NOT NULL,
    previous_secret_encrypted   TEXT,
    previous_secret_expires_at  TIMESTAMPTZ,
    consecutive_failures        INTEGER NOT NULL DEFAULT 0,
    disabled_reason             TEXT,
    disabled_at                 TIMESTAMPTZ,
    last_success_at             TIMESTAMPTZ,
    last_failure_at             TIMESTAMPTZ,
    created_by                  UUID,
    created_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at                  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, created_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (created_by)
);

CREATE TABLE IF NOT EXISTS webhook_deliveries (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id         UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    endpoint_id       UUID NOT NULL,
    event_id          UUID NOT NULL,
    event_type        TEXT NOT NULL,
    payload           JSONB NOT NULL,                         -- koperta zdarzenia (tylko metadane)
    status            TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'delivered', 'failed', 'cancelled')),
    attempts          INTEGER NOT NULL DEFAULT 0,
    next_attempt_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    locked_until      TIMESTAMPTZ,
    first_attempt_at  TIMESTAMPTZ,
    delivered_at      TIMESTAMPTZ,
    last_status_code  INTEGER,
    last_error        TEXT,
    response_snippet  TEXT,                                   -- pierwsze 200 znaków odpowiedzi odbiorcy
    is_test           BOOLEAN NOT NULL DEFAULT false,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (endpoint_id, event_id),
    FOREIGN KEY (tenant_id, endpoint_id) REFERENCES webhook_endpoints(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS webhook_deliveries_due_idx ON webhook_deliveries (status, next_attempt_at) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS webhook_deliveries_endpoint_idx ON webhook_deliveries (tenant_id, endpoint_id, created_at DESC);

-- ── Konektory SIEM ───────────────────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS siem_connectors (
    id                    UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id             UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    kind                  TEXT NOT NULL CHECK (kind IN ('sentinel')),   -- kolejne: splunk_hec, elastic
    enabled               BOOLEAN NOT NULL DEFAULT true,
    config                JSONB NOT NULL DEFAULT '{}'::jsonb,           -- bez sekretów
    secret_encrypted      TEXT,
    secret_last4          TEXT,
    event_types           TEXT[],                                       -- NULL = wszystkie typy
    min_severity          TEXT NOT NULL DEFAULT 'info' CHECK (min_severity IN ('info', 'low', 'medium', 'high', 'critical')),
    cursor_seq            BIGINT NOT NULL DEFAULT 0,
    last_success_at       TIMESTAMPTZ,
    last_error            TEXT,
    last_error_at         TIMESTAMPTZ,
    consecutive_failures  INTEGER NOT NULL DEFAULT 0,
    sent_total            BIGINT NOT NULL DEFAULT 0,
    created_by            UUID,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    UNIQUE (tenant_id, kind),
    FOREIGN KEY (tenant_id, created_by) REFERENCES users(tenant_id, id) ON DELETE SET NULL (created_by)
);

-- ── Dziennik zmian konfiguracji ──────────────────────────────────────────────────────────────────────────────

CREATE TABLE IF NOT EXISTS integration_audit (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    tenant_id   UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id) ON DELETE CASCADE,
    action      TEXT NOT NULL,                                -- webhook.created, webhook.updated, sentinel.saved, …
    target_type TEXT NOT NULL,
    target_id   UUID,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb,           -- bez sekretów
    actor_id    UUID,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (tenant_id, id),
    FOREIGN KEY (tenant_id, actor_id) REFERENCES users(tenant_id, id) ON DELETE SET NULL (actor_id)
);
CREATE INDEX IF NOT EXISTS integration_audit_idx ON integration_audit (tenant_id, created_at DESC);

-- ── RLS i uprawnienia ────────────────────────────────────────────────────────────────────────────────────────

DO $$
DECLARE tbl TEXT;
BEGIN
    FOREACH tbl IN ARRAY ARRAY['integration_events', 'integration_cursors', 'integration_watch', 'webhook_endpoints',
                               'webhook_deliveries', 'siem_connectors', 'integration_audit'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', tbl);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', tbl);
        IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE tablename = tbl AND policyname = 'tenant_isolation') THEN
            EXECUTE format('CREATE POLICY tenant_isolation ON %I USING (tenant_id = current_tenant_id()) '
                           'WITH CHECK (tenant_id = current_tenant_id())', tbl);
        END IF;
    END LOOP;
END $$;

GRANT SELECT, INSERT, DELETE ON integration_events TO govai_app;
GRANT SELECT, INSERT, UPDATE ON integration_cursors, integration_watch TO govai_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON webhook_endpoints, webhook_deliveries, siem_connectors TO govai_app;
GRANT SELECT, INSERT ON integration_audit TO govai_app;
REVOKE UPDATE, DELETE, TRUNCATE ON integration_audit FROM govai_app;
