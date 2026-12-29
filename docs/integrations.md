# Integracje: webhooki zdarzeń i SIEM (etap 3d, migracja 053)

GOVai wysyła zdarzenia organizacji do systemów zewnętrznych: **webhooki** (ITSM, automatyzacje, własne SIEM,
Slack/Teams przez pośrednika) i **Microsoft Sentinel** (konektor SIEM, opis w `docs/integrations-sentinel.md`).
Konfiguracja w panelu: **Admin → Integracje** (`/integrations`), uprawnienie `integrations.manage`.

Wysyłane są **wyłącznie metadane** — jak w dzienniku audytu: bez treści promptów i odpowiedzi modeli, bez treści
decyzji nadzoru człowieka, bez argumentów narzędzi i bez sekretów.

## Strumień zdarzeń

Zadanie tła w API (`services/integrations.py`, co `INTEGRATIONS_INTERVAL_SECONDS`, domyślnie 30 s; 0 = wyłączone)
zbiera zdarzenia **tylko w organizacjach z aktywną integracją** (włączony webhook albo konektor SIEM) z tabel
źródłowych od kursora (`integration_cursors`) i zapisuje je w `integration_events` (RLS, retencja 30 dni):

| Typ | Źródło | Waga domyślna |
|---|---|---|
| `call.blocked` | `audit_log`: blokady polityk, budżetu, modelu, dostawcy, cyklu życia, narzędzi | medium |
| `call.pii_detected` | `audit_log`: wywołanie z wykrytymi danymi osobowymi (nie zablokowane) | low / medium przy danych poufnych |
| `oversight.pending`, `oversight.decided` | `oversight_queue` | medium / low |
| `incident.opened`, `incident.updated`, `incident.escalated`, `incident.closed` | `incident_events` | wg wagi incydentu |
| `kri.breach_opened`, `kri.breach_resolved` | `kri_breaches` | high (critical) / medium (warn) / info |
| `lifecycle.request_submitted`, `lifecycle.request_decided` | `approval_requests` | low |
| `access.change_requested`, `access.change_approved`, `access.change_rejected` | `access_events` (051) | low / info |
| `credential.rotated`, `credential.suspended`, `credential.revoked` | `access_events` (051) | info / medium |
| `tool_policy.changed` | `tool_policy_changes` (050, po akceptacji) | low |
| `regulatory.release_applied` | `catalog_release_rollouts` (041) | low |
| `gateway.stale` (15 min), `gateway.offline` (2 h), `gateway.online` | przejścia stanu bramek lokalnych | medium / high / info |
| `provider.health_changed` | przejścia `is_healthy` dostawców organizacji | high / info |
| `integration.test` | ręczny test w panelu | info |

Katalog z przykładami: `GET /integrations/event-types` (i w panelu, „Typy zdarzeń”).

- **Pierwszy przebieg** po włączeniu integracji ustawia kursory na „teraz” — odbiorca nie dostaje historii.
- **Idempotencja**: id zdarzenia = uuid5(źródło, wiersz, typ); powtórny przebieg nie tworzy duplikatów.
- **Opóźnienie 3 s** przy odczycie źródeł chroni przed pominięciem wierszy z niezatwierdzonych transakcji.
- **Kilka replik API**: zbieranie per organizacja pod blokadą doradczą (`pg_try_advisory_xact_lock`), dostarczenia
  zajmowane `FOR UPDATE SKIP LOCKED` z dzierżawą 60 s.

### Koperta `govai.event.v1`

```json
{
  "id": "8d2f1c5e-…", "type": "incident.opened", "schema": "govai.event.v1",
  "occurred_at": "2026-12-28T10:00:00Z",
  "tenant": {"id": "…", "slug": "meridian-bank"},
  "source": "incident_events", "severity": "critical",
  "subject": {"type": "incident", "id": "…", "name": "Wyciek danych w asystencie"},
  "actor": {"type": "user", "id": "…"},
  "data": {"number": "INC-0007", "severity": "critical", "kind": "pii", "status": "open"}
}
```

## Webhooki

- **Adres**: tylko `https://` i adresy publiczne. Każdy adres IP, na który rozwiązuje się nazwa, musi być publiczny
  (odrzucane: prywatne, loopback, link-local — w tym `169.254.169.254`, multicast, zarezerwowane). Sprawdzane przy
  zapisie i **przed każdą wysyłką** (zmiana rekordu DNS po walidacji). Wyjątek: ustawienie platformy
  `integrations.allow_private_targets` (tylko instancje dedykowane w sieci klienta; ustawia super-admin) dopuszcza
  adresy prywatne i `http://`. Przekierowania nie są śledzone.
- **Filtr**: lista typów (albo `*` — wszystkie) i minimalna waga (`info < low < medium < high < critical`).
- **Nagłówki**: `Content-Type: application/json`, `X-GovAI-Event-Id` (idempotencja po stronie odbiorcy),
  `X-GovAI-Event-Type`, `X-GovAI-Delivery-Id`, `X-GovAI-Signature`.
- **Podpis**: `X-GovAI-Signature: t=<unix>,v1=<hex>` — HMAC-SHA256 sekretu nad `"<t>.<body>"` (surowe bajty treści).
  Podczas rotacji sekretu (24 h) nagłówek ma **dwa** `v1` — stary i nowy. Odrzucaj podpisy starsze niż np. 5 min.
- **Sekret** generowany przez GOVai (`whsec_…`), zaszyfrowany (`secret_box`), pokazywany **raz** — przy utworzeniu
  i rotacji (`POST /integrations/webhooks/{id}/rotate-secret`).
- **Dostarczanie co najmniej raz**: 2xx = dostarczone; inne kody i błędy sieci → ponowienia po 30 s, 2 min, 10 min,
  30 min, 1 h, 2 h, 4 h, 8 h… do 24 h od pierwszej próby, potem `failed`. Timeout 10 s.
- **410 Gone** wyłącza odbiorcę od razu; **N kolejnych porażek** (`integrations.webhook_max_failures`, domyślnie 10)
  też wyłącza i wysyła powiadomienie (`integration.disabled`) osobom z `integrations.manage`. Zdarzenia czekają
  w kolejce; po ponownym włączeniu są dosyłane.
- **Historia dostarczeń**: status, kod odpowiedzi, błąd, pierwsze 200 znaków odpowiedzi; ręczne „Ponów”.

### Weryfikacja podpisu — Python

```python
import hashlib, hmac, time

def verify(secret: str, header: str, body: bytes, tolerance: int = 300) -> bool:
    parts = [p.split("=", 1) for p in header.split(",")]
    ts = next(v for k, v in parts if k == "t")
    if abs(time.time() - int(ts)) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, v) for k, v in parts if k == "v1")
```

### Weryfikacja podpisu — PowerShell

```powershell
function Test-GovAISignature([string]$Secret, [string]$Header, [byte[]]$Body) {
    $parts = $Header.Split(',') | ForEach-Object { $k, $v = $_.Split('=', 2); [pscustomobject]@{ k = $k; v = $v } }
    $ts = ($parts | Where-Object k -eq 't').v
    $hmac = [System.Security.Cryptography.HMACSHA256]::new([Text.Encoding]::UTF8.GetBytes($Secret))
    $msg = [Text.Encoding]::UTF8.GetBytes("$ts.") + $Body
    $expected = -join ($hmac.ComputeHash($msg) | ForEach-Object { $_.ToString('x2') })
    return [bool]($parts | Where-Object { $_.k -eq 'v1' -and $_.v -eq $expected })
}
```

## ITSM przez webhook (ServiceNow, Jira Service Management)

GOVai nie ma osobnych konektorów ITSM — webhook wystarcza, a mapowanie robi odbiorca:

- **ServiceNow**: Scripted REST API (albo Integration Hub) przyjmuje kopertę, weryfikuje podpis i tworzy incydent:
  `short_description` ← `subject.name`, `urgency/impact` ← `severity` (critical → 1, high → 2, medium → 3),
  `correlation_id` ← `data.number` albo `subject.id` (aktualizacje `incident.updated/escalated/closed` trafiają do tego
  samego zgłoszenia), `u_govai_event_id` ← `id` (deduplikacja).
- **Jira Service Management**: Automation → „Incoming webhook” albo mała funkcja pośrednia (Azure Function, Logic App)
  weryfikująca podpis i wołająca REST API Jiry: `summary` ← `subject.name`, `priority` ← `severity`, etykieta
  `govai-<type>`, pole „GOVai event id” ← `id`.
- Zalecane typy: `incident.*`, `kri.breach_opened`, `gateway.offline`, `provider.health_changed`,
  `credential.revoked`, minimalna waga `medium`.

## Konfiguracja i dziennik zmian

- Każda zmiana konfiguracji (utworzenie, zmiana, usunięcie, rotacja sekretu, test, ponowienie, zapis/test/wyłączenie
  konektora) → `integration_audit` (tylko dopisywany; widoczny w panelu „Zmiany konfiguracji”). Sekrety nigdy nie
  trafiają do dziennika ani odpowiedzi API (tylko „ustawiony” i ostatnie 4 znaki).
- Natychmiastowy przebieg pętli: `POST /platform/integrations/run` (super-admin; testy i diagnostyka).

## API

| Metoda | Ścieżka | Opis |
|---|---|---|
| GET | `/integrations/event-types` | katalog typów z przykładową kopertą |
| GET | `/integrations/overview` | statystyki, stan Sentinela, dziennik zmian |
| GET/POST | `/integrations/webhooks` | lista / nowy odbiorca (zwraca `secret` raz) |
| GET/PUT/DELETE | `/integrations/webhooks/{id}` | szczegóły / zmiana (także `enabled`) / usunięcie |
| POST | `/integrations/webhooks/{id}/test` | zdarzenie testowe wysłane od razu |
| POST | `/integrations/webhooks/{id}/rotate-secret` | nowy sekret (raz), stary podpisuje 24 h |
| GET | `/integrations/webhooks/{id}/deliveries` | historia dostarczeń |
| POST | `/integrations/webhooks/{id}/deliveries/{d}/retry` | ponowienie |
| GET/PUT | `/integrations/sentinel` | konektor Sentinel |
| POST | `/integrations/sentinel/test`, `/integrations/sentinel/disable` | test, wyłączenie |
