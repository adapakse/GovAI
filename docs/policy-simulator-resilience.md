# Symulator polityk, zdrowie dostawców, odporność bramki i oś czasu (etap 2b, migracja 045)

Czwórka funkcji z etapu „Dojrzałość kontroli” (plan Ricardo: CTO-08 Policy simulator, CORE-10 Personal data
controls, CORE-12 Provider routing and health, CTO-05 Gateway management, CTO-03 Activity timeline). Wspólny
mianownik: **sprawdzić zanim zaboli** — regułę przed zapisaniem, dostawcę przed awarią, plan przełączenia przed
incydentem — i **zobaczyć, co naprawdę się stało** w jednym wywołaniu.

## 1. Symulator polityk

`POST /policies/simulate` (uprawnienie `policies.manage`) → API mintuje krótki token serwisowy z tożsamości
użytkownika i woła bramkę `POST /internal/simulate` (tylko token panelu; klucz API agenta dostaje 403).
Bramka przechodzi tę samą ścieżkę co prawdziwe wywołanie — **bez dostawcy, bez audytu ruchu, bez dziennika
treści, bez zmiany stanu** (budżet, nadzór) — i zwraca kroki:

| Krok | Co pokazuje |
|---|---|
| `agent` | status, etap cyklu życia (blokada `agent_not_approved` jak w ruchu) |
| `model` | model z pola `model` albo domyślny agenta; spoza listy → `model_not_allowed` |
| `pii` | profil, tryb, liczba encji, encja → akcja (mask / pseudonymize / block / allow), tryb cienia „zablokowałoby” |
| `policies` | źródło reguł (`active` organizacji albo `draft`), liczba reguł, decyzja i `policy_id` |
| `sensitivity` | poziom wrażliwości danych z klasyfikatora |
| `routing` | wybrany dostawca, stan jego wyłącznika obwodu, plan przełączenia (lista dostawca/model) albo powód braku |
| `cost` | szacunek tokenów wejścia i górna granica kosztu |

`result.outcome` ∈ `allowed | blocked | oversight_required | no_provider | invalid` z kodem HTTP i kodem błędu
takimi, jakie dostałaby aplikacja.

**Nadpisania (`overrides`)** pozwalają sprawdzić wersję roboczą: `policies` (lista reguł w kształcie z bazy —
zastępuje aktywne reguły organizacji na czas symulacji), `pii_profile`, `pii_mode`. Zapisane polityki nie zmieniają się.

**Przypadki testowe** (`policy_test_cases`): rozmowa + oczekiwany wynik + opcjonalnie typy encji PII, które mają
zostać wykryte. `POST /policies/test-cases/run` uruchamia je w symulatorze; hook po każdej zmianie polityk
(create / update / keywords / toggle / delete) i po zmianie profilu PII, trybu PII albo modeli agenta uruchamia
je automatycznie, a przypadki, które **przestały przechodzić** (pass → fail), idą jako powiadomienie
`policy.tests_failed` do użytkowników z `gateways.manage` (skrzynka + e-mail). Użycie symulatora jest zapisywane
w `policy_simulations` (kto, kiedy, agent, wynik, które elementy nadpisano — bez treści rozmowy).

Panel: Polityki → zakładka **Symulator** (rozmowa, robocza reguła blokująca, wynik krok po kroku, zapis jako
przypadek, lista przypadków z ostatnim wynikiem).

## 2. Zdrowie dostawców i test przełączenia

Dwa źródła oceny (`provider_health_checks.source`):

- **Sonda** (`providers.health_probe_enabled`; od migracji 049 **domyślnie tylko u dostawców platformy** — u dostawców organizacji wyłączona, bo GOVai często nie ma dostępu sieciowego do ich zasobów, np. prywatny endpoint osiągalny tylko przez bramkę lokalną; organizacja włącza ją świadomie; co `health_probe_interval_s`, domyślnie 300 s) — najtańsze
  wiarygodne wywołanie z poświadczeniem dostawcy, bez tokenów generacji: `GET …/models` (OpenAI-compatible, Azure,
  DeepSeek, vLLM/custom), `GET /v1/models` (Anthropic), `GET /v1beta/models` (Google), `GET /api/tags` (Ollama/Bielik).
  2xx = ok; 401/403 = `unauthorized` (osiągalny, ale bezużyteczny → porażka); timeout / 5xx / brak połączenia = porażka.
  Treść odpowiedzi nie jest zapisywana; klucze nie trafiają do logów.
  Koszt: sonda nie generuje tokenów, więc nie pojawia się na fakturze dostawcy; to ok. 288 zapytań na dobę na dostawcę
  (interwał 300 s), u części dostawców liczonych do limitu zapytań na minutę. Lista modeli odpowiada także przy
  niedziałającym generowaniu (np. wyczerpany limit wdrożenia Azure), dlatego ocena z ruchu zostaje uzupełnieniem.
  Wyłączenie per dostawca: `PATCH /providers/{id}/probe` albo przełącznik w panelu.
- **Ruch** (bez sondy) — odsetek `llm_error` wśród wywołań dostawcy z ostatnich 15 min ≥ `providers.traffic_error_ratio`
  (domyślnie 0,5) przy ≥ 5 wywołaniach = porażka; mniej ruchu = brak oceny.

**Histereza** (`auto_health`, domyślnie włączone): 3 kolejne porażki → `is_healthy = false` (bramka omija dostawcę
przy wyborze — `get_providers_for_sensitivity` filtruje `is_healthy`), 2 kolejne sukcesy → `true`. Każda zmiana →
wpis w historii, powiadomienie `provider.health` (odnawialne: to samo powiadomienie wraca jako nieprzeczytane z nową
treścią) do `providers.manage` ∪ `gateways.manage`, e-mail w języku odbiorcy. Pętla w API (`PROVIDER_HEALTH_INTERVAL_SECONDS`,
domyślnie 300) obsługuje wszystkich dostawców organizacji i dostawców platformy; `POST /providers/platform/health/run`
(super-admin) wymusza przebieg. Z panelu: „Sprawdź teraz” (`POST /providers/{id}/probe`), historia
(`GET /providers/{id}/health-history`), ustawienia (`PATCH /providers/{id}/probe`).

**Test przełączenia** (`POST /providers/{id}/failover-test`): dla każdego aktywnego agenta organizacji bramka liczy
(dry-run `POST /internal/failover-plan`, bez ruchu) dostawcę pierwotnego przy poziomie wrażliwości `internal`
i co przejmie ruch bez wskazanego dostawcy: `covered` (dostawca/model zapasowy), `uncovered` (brak alternatywy
albo `failover_disabled`), `unaffected`, `no_provider`. Wynik w `provider_failover_tests`; panel pokazuje
agentów bez planu awaryjnego. KRI `providers_without_failover` — do dodania w katalogu domyślnym, gdy etap 2a
(incydenty i KRI, PR #105) będzie na `develop`.

## 3. Odporność bramki (`gateway/resilience.py`)

Wspólny kod bramki hostowanej i Local Gateway; parametry z `app_settings` (kategoria `gateway`, nadpisywalne per
organizacja): `gateway.retry_max` (2), `gateway.retry_base_ms` (300), `gateway.breaker_failures` (5),
`gateway.breaker_window_s` (60), `gateway.breaker_open_s` (30).

1. **Plan prób** (`attempt_plan`): wybrany dostawca → (gdy `agents.failover_allowed`, domyślnie `true`) inni dostawcy
   z listy dla poziomu wrażliwości z **tym samym modelem** → inne modele z listy dozwolonych agenta (kolejność
   `allowed_models`). Nigdy model spoza listy agenta, nigdy dostawca spoza poziomu wrażliwości (filtr robi selektor).
   Dostawcy z otwartym wyłącznikiem lądują na końcu planu.
2. **Ponowienia**: błędy przejściowe (429, 5xx, 408/409/425, timeout, błąd połączenia) → do `retry_max` ponowień
   z wykładniczym odczekaniem u tego samego dostawcy. Błędy trwałe (400/401/403/404/413/422 — zły klucz, odrzucone
   parametry) kończą od razu, bez przełączenia: inny dostawca dostałby ten sam błąd, a próba maskowałaby błąd konfiguracji.
3. **Wyłącznik obwodu** per dostawca w pamięci procesu: `breaker_failures` porażek w `breaker_window_s` → otwarty
   na `breaker_open_s`, potem jedna próba (half-open); sukces zamyka, porażka otwiera ponownie. Dostawca z otwartym
   wyłącznikiem jest pomijany, gdy dalej w planie jest alternatywa; jako ostatnia deska ratunku dostaje jedną próbę.
4. **Przełączenie**: po wyczerpaniu ponowień albo przy otwartym wyłączniku — kolejna pozycja planu. Odpowiedź
   niesie nagłówek `X-GovAI-Provider` z nazwą dostawcy, który faktycznie odpowiedział.
5. **Audyt**: `call_completed` dostaje `metadata.resilience` (`retries`, `attempts`, `failover_from`, `model_used`);
   przełączenie to dodatkowo osobne zdarzenie `provider_failover` (`policy_result = allowed`, metadane from/to/attempts) —
   do KRI, osi czasu i zdarzeń z Local Gateway (`/edge/v1` przyjmuje `provider_failover`). `llm_error` niesie listę prób.
   Strumień: ponowienia i przełączenie działają do pierwszego fragmentu (nawiązanie połączenia); błąd w trakcie
   strumienia jest raportowany jak dotąd.

Local Gateway: ten sam kod — nowe wydanie **lgw-v0.3.0** (`GATEWAY_VERSION` 0.3.0; panel Bramki oznacza starsze
jako nieaktualne; Adam taguje `lgw-v0.3.0` → `release-lgw.yml`). Parametry trafiają do LGW w migawce parametrów pakietu.

## 4. Oś czasu wywołań

`GET /audit/trace/{call_id}` i `GET /audit/trace?task_id=` (nagłówek `X-Task-ID` od klienta, kolumna
`audit_log.task_id`) zwracają skorelowane kroki posortowane w czasie: `pii` (encje, akcje profilu, tryb cienia),
`tools_declared` (nazwy narzędzi z `tools` żądania), `policy`, `attempt` (próby u dostawców z planu), `failover`,
`event` (wynik, dostawca, model, opóźnienie, koszt, dialekt, strumień), `tool_calls` (nazwy narzędzi wywołanych
przez model w odpowiedzi), `oversight` (sprawy nadzoru po `task_id`), `incidents` (gdy istnieje tabela incydentów
z etapu 2a, po `source_ref = call_id`). Bramka loguje **tylko nazwy** narzędzi (bez argumentów — mogą zawierać dane),
a wykonanie narzędzia dzieje się poza nią, więc kroki narzędzi mają `verified: false` i etykietę **„obserwowane”**
(uwaga Ricardo: egzekwować tylko tam, gdzie integracja faktycznie kontroluje akcję; resztę oznaczać jako obserwowane).
Panel: Dziennik audytu → szczegóły wpisu → „Pokaż oś czasu” (zakres: wywołanie / zadanie).

## Tabele (045)

| Tabela | Zakres | Uwagi |
|---|---|---|
| `policy_test_cases` | organizacja (RLS) | FK `(tenant_id, agent_id)` → agents; ostatni wynik i kroki (bez treści) |
| `policy_simulations` | organizacja (RLS) | dziennik użycia symulatora, tylko dopisywany |
| `provider_health_checks` | organizacja (RLS) | historia sprawdzeń (30 dni), `source` probe/traffic/manual |
| `provider_failover_tests` | organizacja (RLS) | wynik planu per agent (JSONB) |
| `providers.*` | — | `health_probe_enabled`, `health_probe_interval_s`, `auto_health`, liczniki histerezy, `last_probe_*` |
| `agents.failover_allowed` | — | domyślnie `true`; w pakiecie LGW i w `AgentRecord` bramki |

Testy: `gateway/tests/test_resilience.py` (plan, ponowienia, wyłącznik, przełączenie), `gateway/tests/test_simulate_api.py`
(symulator bez dostawcy i audytu, przełączenie na ścieżce HTTP, nagłówek, narzędzia w audycie, plan przełączenia),
`tests/isolation/test_simulator_providers.py` (symulacja bez audytu, przypadki testowe, histereza sondy i powrót
z ruchu, powiadomienia, test przełączenia, flaga agenta, oś czasu, izolacja), `test_rls.py` (INSERT z cudzym `tenant_id`).
