-- GovAI — Parametry Local Gateway (plan local-gateway, E2.2; D10)
-- Uruchomić: sh infra/scripts/migrate.sh
--
--   gateway.max_stale_days — ile dni bramka pracuje na ostatnim pakiecie bez łączności z platformą
--                            (domyślnie 7; organizacja nadpisuje w app_settings_values).
-- Idempotentna.

INSERT INTO app_settings (key, value, value_type, category, label, description, unit, min_value, max_value)
VALUES ('gateway.max_stale_days', '7'::jsonb, 'number', 'gateway',
        'Praca bez łączności z platformą (dni)',
        'Po tym czasie bez pobrania nowego pakietu konfiguracji bramka Local Gateway zgłasza alarm; zachowanie po przekroczeniu ustala profil wdrożenia.',
        'dni', 1, 90)
ON CONFLICT (key) DO NOTHING;

UPDATE app_settings SET label_i18n = '{
  "en": "Operation without platform connectivity (days)",
  "de": "Betrieb ohne Verbindung zur Plattform (Tage)",
  "it": "Funzionamento senza connessione alla piattaforma (giorni)",
  "es": "Funcionamiento sin conexión con la plataforma (días)",
  "fr": "Fonctionnement sans connexion à la plateforme (jours)",
  "ro": "Funcționare fără conexiune la platformă (zile)",
  "ru": "Работа без связи с платформой (дни)",
  "sl": "Delovanje brez povezave s platformo (dni)",
  "hr": "Rad bez veze s platformom (dani)",
  "pt": "Funcionamento sem ligação à plataforma (dias)"
}'::jsonb || COALESCE(label_i18n, '{}'::jsonb),
description_i18n = '{
  "en": "After this many days without fetching a new configuration bundle, the Local Gateway raises an alarm; behaviour after the limit is set by the deployment profile.",
  "de": "Nach so vielen Tagen ohne neues Konfigurationspaket meldet das Local Gateway einen Alarm; das Verhalten danach legt das Bereitstellungsprofil fest.",
  "it": "Dopo questo numero di giorni senza un nuovo pacchetto di configurazione, il Local Gateway genera un allarme; il comportamento successivo è definito dal profilo di distribuzione.",
  "es": "Tras este número de días sin un nuevo paquete de configuración, el Local Gateway genera una alarma; el comportamiento posterior lo define el perfil de despliegue.",
  "fr": "Après ce nombre de jours sans nouveau paquet de configuration, le Local Gateway déclenche une alarme ; le comportement au-delà est défini par le profil de déploiement.",
  "ro": "După acest număr de zile fără un pachet de configurare nou, Local Gateway emite o alarmă; comportamentul ulterior este stabilit de profilul de implementare.",
  "ru": "После этого числа дней без нового пакета конфигурации Local Gateway подаёт сигнал тревоги; поведение после лимита задаёт профиль развёртывания.",
  "sl": "Po tolikšnem številu dni brez novega konfiguracijskega paketa Local Gateway sproži alarm; vedenje po prekoračitvi določa profil namestitve.",
  "hr": "Nakon ovoliko dana bez novog konfiguracijskog paketa Local Gateway podiže alarm; ponašanje nakon toga određuje profil implementacije.",
  "pt": "Após este número de dias sem um novo pacote de configuração, o Local Gateway emite um alarme; o comportamento posterior é definido pelo perfil de implementação."
}'::jsonb || COALESCE(description_i18n, '{}'::jsonb)
WHERE key = 'gateway.max_stale_days';
