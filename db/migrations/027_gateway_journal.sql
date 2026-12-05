-- GovAI — Lokalny dziennik treści Local Gateway: kotwice łańcucha skrótów i retencja (plan local-gateway,
-- E3.4; projekt docs/local-gateway-design.md §7, D11)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   gateway_journal_anchors — kotwice (seq, skrót głowy łańcucha) przysyłane przez bramkę w heartbeacie;
--                             platforma nie widzi treści, ale może potwierdzić, że lokalny dziennik nie był
--                             zmieniany (govai-lgw verify-journal porównuje łańcuch z kotwicami).
--   gateway.journal_retention_days — retencja dziennika (dni), domyślnie 90; organizacja nadpisuje w panelu,
--                             administrator bramki może nadpisać zmienną GOVAI_LGW_JOURNAL_RETENTION_DAYS.
-- tenant_id (DEFAULT current_tenant_id()) + RLS tenant_isolation jak w 015/024/026. Idempotentna.

CREATE TABLE IF NOT EXISTS gateway_journal_anchors (
    id           BIGSERIAL PRIMARY KEY,
    tenant_id    UUID NOT NULL DEFAULT current_tenant_id() REFERENCES tenants(id),
    gateway_id   UUID NOT NULL,
    seq          BIGINT NOT NULL,
    head         TEXT NOT NULL,                        -- SHA-256 (hex) głowy łańcucha przy seq
    received_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (gateway_id, seq),
    FOREIGN KEY (tenant_id, gateway_id) REFERENCES gateways(tenant_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_gateway_journal_anchors_gw ON gateway_journal_anchors (gateway_id, seq DESC);

DO $$
DECLARE
    t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['gateway_journal_anchors'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('ALTER TABLE %I FORCE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS tenant_isolation ON %I', t);
        EXECUTE format($p$CREATE POLICY tenant_isolation ON %I
                          USING (tenant_id = current_tenant_id() OR is_platform())
                          WITH CHECK (tenant_id = current_tenant_id() OR is_platform())$p$, t);
    END LOOP;
END $$;

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('gateway.journal_retention_days', '90'::jsonb, 'number', 'gateway',
        'Retencja lokalnego dziennika treści (dni)',
        'Jak długo Local Gateway przechowuje zaszyfrowaną treść wywołań w sieci organizacji. Treść nigdy nie trafia do platformy; administrator bramki może ten parametr nadpisać lokalnie.',
        'dni', 1, 3650)
ON CONFLICT (key) DO NOTHING;

UPDATE app_settings SET label_i18n = '{
  "en": "Local content journal retention (days)",
  "de": "Aufbewahrung des lokalen Inhaltsjournals (Tage)",
  "it": "Conservazione del registro locale dei contenuti (giorni)",
  "es": "Retención del diario local de contenido (días)",
  "fr": "Rétention du journal local de contenu (jours)",
  "ro": "Retenția jurnalului local de conținut (zile)",
  "ru": "Хранение локального журнала содержимого (дни)",
  "sl": "Hramba lokalnega dnevnika vsebine (dni)",
  "hr": "Zadržavanje lokalnog dnevnika sadržaja (dani)",
  "pt": "Retenção do diário local de conteúdo (dias)"
}'::jsonb || COALESCE(label_i18n, '{}'::jsonb),
description_i18n = '{
  "en": "How long the Local Gateway keeps the encrypted content of calls inside the organisation network. Content never reaches the platform; the gateway administrator may override this locally.",
  "de": "Wie lange das Local Gateway den verschlüsselten Inhalt von Aufrufen im Netz der Organisation aufbewahrt. Inhalte gelangen nie zur Plattform; der Gateway-Administrator kann dies lokal überschreiben.",
  "it": "Per quanto tempo il Local Gateway conserva il contenuto cifrato delle chiamate nella rete dell’organizzazione. Il contenuto non raggiunge mai la piattaforma; l’amministratore del gateway può sovrascriverlo localmente.",
  "es": "Cuánto tiempo conserva el Local Gateway el contenido cifrado de las llamadas dentro de la red de la organización. El contenido nunca llega a la plataforma; el administrador de la pasarela puede anularlo localmente.",
  "fr": "Durée pendant laquelle le Local Gateway conserve le contenu chiffré des appels dans le réseau de l’organisation. Le contenu n’atteint jamais la plateforme ; l’administrateur de la passerelle peut le remplacer localement.",
  "ro": "Cât timp păstrează Local Gateway conținutul criptat al apelurilor în rețeaua organizației. Conținutul nu ajunge niciodată la platformă; administratorul gateway-ului îl poate suprascrie local.",
  "ru": "Как долго Local Gateway хранит зашифрованное содержимое вызовов внутри сети организации. Содержимое никогда не попадает на платформу; администратор шлюза может переопределить это локально.",
  "sl": "Kako dolgo Local Gateway hrani šifrirano vsebino klicev v omrežju organizacije. Vsebina nikoli ne doseže platforme; skrbnik prehoda jo lahko lokalno preglasi.",
  "hr": "Koliko dugo Local Gateway čuva šifrirani sadržaj poziva unutar mreže organizacije. Sadržaj nikada ne dolazi do platforme; administrator pristupnika može to lokalno nadjačati.",
  "pt": "Durante quanto tempo o Local Gateway guarda o conteúdo cifrado das chamadas na rede da organização. O conteúdo nunca chega à plataforma; o administrador do gateway pode substituir este valor localmente."
}'::jsonb || COALESCE(description_i18n, '{}'::jsonb)
WHERE key = 'gateway.journal_retention_days';
