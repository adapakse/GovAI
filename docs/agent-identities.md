# Tożsamości agentów (etap 3b, migracja 051)

Ricardo „Access differentiation”: *identity, permitted actions, monitoring coverage, activity traces*; CTO-04
„least privilege and approval history”. Etap 3a (`docs/tool-permissions.md`) dał uprawnienia narzędzi — 3b daje
**tożsamość agenta**: kim agent jest dla bramki i audytu, jakie ma efektywne uprawnienia i kto je rozszerzał.

## Model

**Tożsamość agenta = agent + jego poświadczenia.** Agent pozostaje techniczną tożsamością w bramce (klucze, modele,
profil PII, narzędzia, budżet — patrz „System AI a agent” w planie); poświadczenia to sposoby, w jakie aplikacja
udowadnia, że działa jako ten agent.

| Typ poświadczenia | Gdzie | Egzekwowane w bramce |
|---|---|---|
| `api_key` | istniejące `api_keys` + kolumny metadanych (051) | **tak** (jak dotąd) |
| `client_certificate` | `agent_credentials` — odcisk SHA-256 | nie — rejestr (etap 3d: mTLS) |
| `workload_identity` | `agent_credentials` — `issuer`, `subject`, `audience` (np. Entra Workload ID) | nie — rejestr (etap 3d: weryfikacja tokenów) |

Sekrety kluczy nie są kopiowane: `api_keys` dostaje tylko metadane poświadczenia — właściciel techniczny
(`owner_user_id`, domyślnie twórca; migracja przypisała twórców istniejącym kluczom), środowisko (`dev|test|prod`),
rotacja (`rotated_from_id`, `rotated_at`), unieważnienie i zawieszenie (`revoked_at/by`, `suspended_at`) oraz
`approval_status` (`approved | pending | rejected`). Status poświadczenia w API jest wyliczany:
`active, rotating` (stary klucz w okresie nakładania), `pending`, `suspended`, `rotated`, `expired`, `revoked`, `rejected`.

Klucz może prowadzić do agenta na trzy sposoby i wszystkie są widoczne w mapowaniu dostępu:
klucz przypisany do agenta, klucz innego agenta kierujący ruch regułą funkcji (E8.7, `direct = false`) oraz
klucz bez agenta (`shared_keys` — może wywołać każdego agenta organizacji; ustalenie najmniejszych uprawnień).

## Mapowanie uprawnień — `GET /agents/{id}/access`

Jedna struktura z **efektywnymi uprawnieniami**: etap cyklu życia i system AI, właściciel techniczny, modele (dozwolone,
domyślny, używane w 30 dniach, nieużywane), dostawcy obsługujący te modele z ich maksymalnym poziomem wrażliwości,
maksymalny poziom wrażliwości danych, tryb i profil PII, nadzór człowieka, polityka narzędzi (tryb 3a, liczba pozycji,
zapis/wykonanie), budżet, reguły funkcji, wszystkie poświadczenia (bez sekretów), klucze wspólne, oczekujące wnioski
i **ustalenia najmniejszych uprawnień**:

| Kod | Waga | Sugestia |
|---|---|---|
| `privileged_without_oversight` — agent produkcyjny z dostępem do danych `privileged` bez nadzoru człowieka | critical | włącz nadzór |
| `key_unused` — aktywny klucz nieużywany > 30 dni | major | unieważnij |
| `key_overdue_rotation` — klucz starszy niż `access.key_max_age_days` bez rotacji | major | rotuj |
| `key_shared_all_agents` — klucz bez przypisanego agenta | major | przypisz agenta |
| `tools_write_execute_monitor` — narzędzia zapisu/wykonania, a polityka narzędzi tylko w trybie monitor | major | enforce |
| `agent_no_owner` — agent bez właściciela technicznego i kontaktu technicznego | major | wskaż właściciela |
| `key_no_expiry`, `key_no_owner`, `model_unused` (dozwolony model nieużywany 30 dni) | minor | — |

Widok zbiorczy CTO: `GET /access/overview` (strona `/access`) — agenci według najpoważniejszego ustalenia, klucze do
rotacji, klucze wspólne, wnioski do decyzji. Blok `access` w widoku CTO i w pakietach (KPI i sekcja PDF — same liczby).

## Rozszerzenie dostępu przez wniosek, zawężenie natychmiast

Ustawienie organizacji `access.require_approval`: `production` (domyślnie — agenci systemów w etapie produkcja
**w organizacji, która egzekwuje cykl życia** (`tenants.lifecycle_enforced`, 034); systemy sprzed cyklu życia dostały
etap `production` z migracji, więc bez egzekwowania etap nie jest decyzją i wymóg objąłby każdego agenta), `always`,
`never`. Gdy obejmuje agenta, **rozszerzenie** dostępu idzie przez wniosek
(`access_change_requests`) zatwierdzany przez osobę z `tools.approve` inną niż autor (maker–checker, jak 3a i cykl
życia; `allow_self_approval` organizacji demo wyłącza):

| Rozszerzenie | Skąd | Co robi wniosek |
|---|---|---|
| nowy klucz API agenta | `POST /auth/api-keys` z `agent_id` | klucz powstaje **nieaktywny** (`pending`); sekret widzi tylko wnioskodawca; bramka: 401 `credential_pending_approval`; akceptacja aktywuje |
| reaktywacja zawieszonego klucza | `POST /auth/api-keys/{id}/reactivate` | jak wyżej |
| nowe modele / nowy model domyślny | `PATCH /agents/{id}/registry` | dodawane modele czekają na akceptację; pozostałe pola zapisu wchodzą od razu; odpowiedź ma `pending_access_requests` |
| łagodniejszy tryb PII (`block → mask → audit`) | `PATCH /agents/{id}/registry` | jak wyżej |

**Zawężenie działa natychmiast, bez wniosku** (bezpieczeństwo): unieważnienie (`DELETE /auth/api-keys/{id}`) i
zawieszenie klucza, unieważnienie poświadczenia, usunięcie modeli, ostrzejszy tryb PII. Rotacja nie rozszerza dostępu
(ten sam agent i zakres), więc nie wymaga wniosku.

Uprawnienia: zarządzanie poświadczeniami — `api_keys.manage`; decyzje we wnioskach — `tools.approve` (to samo, co
w 3a — jeden zatwierdzający dostęp bramki); odczyt dostępu — `api_keys.manage`, `tools.manage`, `tools.approve`,
`agents.gateway_settings` lub `gateways.manage`. Nowych uprawnień w katalogu nie ma.

## Rotacja kluczy

`POST /auth/api-keys/{id}/rotate` — nowy klucz z tymi samymi atrybutami (agent, etykiety, pilot, właściciel,
środowisko); sekret zwracany raz. Stary klucz dostaje `rotated_at` i `expires_at = teraz + access.rotation_overlap_hours`
(domyślnie 24 h, nie dłużej niż dotychczasowe wygaśnięcie). Po okresie nakładania bramka hostowana zwraca
**401 `credential_rotated`** z komunikatem „użyj nowego klucza”. Bramka lokalna dostaje w pakiecie klucz z nową datą
`expires_at` i odrzuca go po tej dacie jak każdy wygasły — z ogólnym `invalid_api_key` (**nowe wydanie LGW nie jest
potrzebne**; kod `credential_rotated` tylko w bramce hostowanej).

Przypomnienia: klucz aktywny starszy niż `access.key_max_age_days` (domyślnie 180) bez rotacji → KRI
`keys_overdue_rotation` (katalog domyślny + uzupełnienie istniejących organizacji) i jedno powiadomienie
`access.key_rotation` na klucz dla właściciela technicznego (pętla KRI). **Klucze nie wygasają automatycznie.**

## Ślad aktywności i historia

* Bramka zapisuje id klucza (nie sekret) w `audit_log.metadata.attribution.api_key_id` (od E8.2); 051 dodaje indeks,
  filtr `GET /audit?credential_id=` i sekcję `credentials` w osi czasu wywołania (`/audit/trace/...`).
* `GET /agents/{id}/access/activity` — wywołania per poświadczenie i bramka (hostowana / nazwa LGW), 30 dni.
* `GET /agents/{id}/access/history` — **historia dostępu**: dziennik `access_events` (tylko dopisywany: wydanie,
  rotacja, unieważnienie, zawieszenie klucza, poświadczenia, modele, PII, wnioski) ∪ wnioski polityki narzędzi (050)
  ∪ wnioski cyklu życia systemu (034) — bez kopiowania danych z tamtych tabel.

## Co czeka na etap 3d

Weryfikacja w bramce poświadczeń `workload_identity` (token OIDC od IdP klienta: wystawca, podmiot, odbiorca — np.
Entra Workload ID zamiast klucza współdzielonego) i `client_certificate` (mTLS na brzegu); synchronizacja właścicieli
i ról z IdP; eksport śladu dostępu do SIEM.

## Zgodność wsteczna

Istniejące klucze zostają aktywne i zatwierdzone (`approval_status = approved`), nic nie wygasa; wymóg akceptacji
dotyczy tylko **nowych** rozszerzeń i domyślnie tylko organizacji egzekwujących cykl życia. Organizacje bez
egzekwowania (dziś wszystkie produkcyjne, w tym Worktrips) pracują jak dotąd; włączenie wymogu bez cyklu życia:
`access.require_approval = always`.
