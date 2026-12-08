# Budżety agentów, wykorzystanie i powiadomienia

Kontrola kosztów AI per agent: miesięczny budżet, egzekwowanie w bramce, powiadomienia e-mail i ekran
**Wykorzystanie** w panelu. Dotyczy bramki hostowanej i bramek lokalnych (Local Gateway) jednocześnie.

## Model

| Pole agenta | Znaczenie |
|---|---|
| `monthly_budget_eur` | budżet na miesiąc kalendarzowy **UTC**; `0` = brak budżetu |
| `cost_alert_threshold_eur` | próg ostrzeżenia; `0` = 80% budżetu; musi być niższy niż budżet |
| `budget_enforcement` | `off` — bez kontroli; `alert` (domyślnie) — tylko powiadomienia; `block` — powiadomienia i blokada |
| `budget_notify_emails` | dodatkowi odbiorcy powiadomień (do 20 adresów) |

Ustawia się je w panelu (**Wykorzystanie → Ustaw budżet**) albo `PATCH /api/agents/{id}/registry`. Tryb
`budget_enforcement` zmienia tylko partner lub administrator IT (jak ustawienia bramki), bo `block` zatrzymuje ruch.

**Wydatek** = `SUM(audit_log.cost_eur)` agenta w bieżącym miesiącu — wywołania bramki hostowanej i zdarzenia
importowane z bramek lokalnych liczą się razem. Koszt szacuje bramka z cennika modelu (`_estimate_cost`); dla
własnych zasobów organizacji (np. Azure OpenAI klienta) to szacunek, nie faktura dostawcy.

**Budżet funkcji:** jeśli funkcje jednej aplikacji (jeden klucz) mają mieć osobne budżety, każda dostaje własnego
agenta w rejestrze, a reguła funkcji kieruje do niego wywołania (`agent_id` w regule — `docs/gateway-api.md` §6a).
Budżet i kontrole liczą się wtedy na agencie docelowym.

## Egzekwowanie (`block`)

Gdy wydatek osiągnie budżet, bramka odrzuca kolejne wywołania agenta **przed** skanem PII, politykami i wyborem
dostawcy — nic nie trafia do modelu:

```
HTTP 429  {"error": {"type": "insufficient_quota", "code": "budget_exceeded", "message": "…"}}
```

Kształt jak „insufficient_quota” dostawców (w dialektach Anthropic/Responses/Gemini — kształt danego dialektu, ten sam
`code`). W audycie zdarzenie `budget_exceeded` (`policy_result: blocked`). Blokada trwa do końca miesiąca UTC albo do
zwiększenia budżetu / zmiany trybu.

- **Bramka hostowana** liczy wydatek z bazy (pamięć podręczna 30 s na agenta) — blokada działa z opóźnieniem do ~30 s
  i może przepuścić wywołania będące w toku. Błąd odczytu wydatku nie blokuje ruchu (budżet to kontrola kosztów,
  nie bezpieczeństwa).
- **Local Gateway** dostaje listę zablokowanych agentów w odpowiedzi na heartbeat (platforma liczy wydatek ze
  wszystkich bramek organizacji). Lista jest zapisywana obok pakietu (`budget_state.json`), więc przetrwa restart;
  obowiązuje do zmiany listy albo do końca miesiąca. Opóźnienie: odstęp heartbeatu + import zdarzeń (zwykle ≤ 2 min).
  Bez łączności z platformą bramka trzyma ostatnią znaną listę.

## Powiadomienia

Pętla tła API (co `BUDGET_ALERT_INTERVAL_SECONDS`, domyślnie 300 s) dla agentów z budżetem i trybem `alert`/`block`
wysyła **jedno** powiadomienie na agenta, miesiąc i poziom: `threshold` (próg ostrzeżenia) i `exceeded` (budżet).
Skok kosztu ponad budżet bez wcześniejszego ostrzeżenia wysyła tylko `exceeded`. Gwarancję „raz” daje `UNIQUE`
w tabeli `budget_alerts` — także przy kilku replikach API.

Odbiorcy: administratorzy organizacji (partner, it_admin), właściciel (`owner_email`) i kontakt techniczny
(`technical_contact_email`) agenta oraz `budget_notify_emails`. Każdy dostaje osobną wiadomość (adresy nie są
ujawniane innym odbiorcom), w swoim języku (konto w organizacji → jego język, inaczej domyślny język organizacji).
Treść: nazwa agenta, kwoty, tryb i link do panelu — **bez treści wywołań**.

Stan wysyłki w panelu (`budget_alerts.delivery`): `sent`, `partial`, `failed`, `not_configured` (brak SMTP — zapis
tylko w panelu), `no_recipients`.

### Konfiguracja poczty (SMTP)

| Zmienna | Opis |
|---|---|
| `SMTP_HOST`, `SMTP_PORT` | serwer, domyślnie port 587 |
| `SMTP_USERNAME`, `SMTP_PASSWORD` | logowanie; hasło **tylko z Key Vault** (sekret `smtp-password[-int]`) |
| `SMTP_FROM` | nadawca, np. `GovAI <powiadomienia@govai.pl>` |
| `SMTP_SECURITY` | `starttls` (domyślnie), `ssl` (port 465), `none` |
| `BUDGET_ALERT_INTERVAL_SECONDS` | odstęp pętli; `0` wyłącza pętlę |
| `PANEL_BASE_URL` | adres panelu w treści maila, gdy brak `TENANT_BASE_DOMAINS` (instancja dedykowana) |

Azure Container Apps: `infra/aca/enable-smtp.sh int|prod <host> <port> <użytkownik> "<nadawca>"` (po dodaniu
sekretu `smtp-password[-int]` do `kv-govai`). Lokalnie: `.env` (z `.env.example`).

## Ekran „Wykorzystanie”

`/usage` w panelu (każda rola organizacji; edycja budżetu — partner/it_admin):

- okresy: bieżący i poprzedni miesiąc, 7/30/90 dni, własny zakres (do 366 dni); wykres godzinowy dla ≤ 2 dni;
- filtry: agent, funkcja i klient (z atrybucji: nagłówki, etykiety klucza, reguły funkcji);
- wskaźniki: koszt (i średni na wywołanie), wywołania, tokeny, zablokowane, odrzucone przez budżet;
- budżety bieżącego miesiąca: wydatek, % budżetu z markerem progu, prognoza na koniec miesiąca (tempo dotychczasowe),
  tryb, stan (`ok`, `at_risk` — prognoza ponad budżet, `threshold`, `exceeded`, `blocked`);
- podział kosztów po agencie, funkcji, kliencie i modelu (eksport CSV);
- historia powiadomień ze stanem wysyłki.

API: `GET /api/usage?from=RRRR-MM-DD&to=RRRR-MM-DD&agent_id=&feature=&client=`, `GET /api/usage/alerts?from=&to=&agent_id=`.
Dane tylko z organizacji użytkownika (RLS).
