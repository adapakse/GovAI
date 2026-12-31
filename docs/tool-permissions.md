# Uprawnienia narzędzi agenta (etap 3a, migracja 050)

Ricardo CTO-04 „Access policy”: uprawnienia czytaj / pisz / wykonaj per narzędzie, najmniejsze uprawnienia,
historia akceptacji. Przykład z propozycji: asystent może czytać CRM i przygotować szkic e-maila, ale nie może
zmieniać danych klienta, wysyłać e-maili ani inicjować płatności.

## Co widzi bramka, a czego nie

Bramka widzi **deklaracje narzędzi** w żądaniu i **wywołania narzędzi przez model** w odpowiedzi. Nie widzi samego
wykonania akcji — dzieje się ono w aplikacji klienta. Dlatego każde narzędzie w audycie, osi czasu i panelu ma etykietę
**„obserwowane”** (`observed`), nie „zweryfikowane”. Egzekwowanie oznacza: model nie dostanie niedozwolonego narzędzia
i jego wywołanie nie wróci do aplikacji. Akcji wykonanej przez aplikację z pominięciem modelu bramka nie zablokuje.

Wszystkie dialekty (OpenAI Chat i Azure, Responses, Anthropic Messages, Gemini `functionDeclarations`) są sprowadzane
do kształtu wewnętrznego `tools[].function.name` przed oceną, więc polityka działa jednakowo dla każdego SDK.
Wbudowane narzędzia dostawców (web search, code interpreter) bramka odrzuca już wcześniej (dialekty).

## Model

| Obiekt | Zakres | Co zawiera |
|---|---|---|
| `agents.tool_policy_mode` | agent | `off` · `monitor` (**domyślnie**) · `enforce` |
| `agents.tool_default` | agent | `allow` · `deny` — decyzja dla narzędzia spoza polityki (`deny` ma sens w `enforce`) |
| `agents.tool_rules` | agent | migawka polityki dla bramki `{nazwa: {access, decision}}`, przeliczana przy akceptacji |
| `agent_tool_policies` | organizacja (RLS) | narzędzie, dostęp `read`/`write`/`execute`, decyzja `allow`/`deny`/`approval_required`, notatka, kto i kiedy zatwierdził |
| `tool_policy_changes` | organizacja (RLS) | wnioski o zmianę (pozycje, tryb, decyzja domyślna), stan sprzed zmiany, status `pending`/`approved`/`rejected`/`cancelled`; bez usuwania |

Migracja przenosi istniejące `agents.allowed_tools` (z rejestracji) do polityki jako `allow` / `read` z notatką
„z rejestracji” — bez akceptacji, więc pozycje zapisu/wykonania z tego źródła trafiają do wskaźnika „bez przeglądu”.

**Zgodność wsteczna:** wszyscy istniejący i nowi agenci startują w trybie `monitor` — bramka niczego nie blokuje,
tylko oznacza. Tryb `enforce` włącza się wyłącznie wnioskiem zaakceptowanym przez drugą osobę.

## Tryby w bramce

| Tryb | Żądanie | Odpowiedź z `tool_calls` | Audyt |
|---|---|---|---|
| `off` | bez zmian | bez zmian | — |
| `monitor` | bez zmian | bez zmian | `metadata.tool_policy` = `{mode, would_block, approval_required, unknown, observed}`, przy wywołaniu niedozwolonym `calls_not_allowed` |
| `enforce` | narzędzia `deny` (i spoza polityki przy `tool_default = deny`) **usunięte** przed modelem; nagłówek `X-GovAI-Tools-Removed`; gdy nie zostało żadne narzędzie — usunięte też `tool_choice` i `parallel_tool_calls`; `tool_choice` wymuszający usunięte narzędzie → **403 `tool_not_allowed`** | wywołanie narzędzia `deny` (model „wymyślił” nazwę albo narzędzie przyszło z historii) → **502 `tool_call_not_allowed`**; wywołanie narzędzia `approval_required` → **403 `tool_call_requires_approval`** | `metadata.tool_policy.removed`; odmowy jako osobne zdarzenia `tool_not_allowed` / `tool_call_not_allowed` |

Decyzje monitorowania i usunięcia są w metadanych wpisu wywołania, a nie osobnymi wierszami audytu — inaczej liczba
wywołań i wskaźniki (`blocked_ratio`, `error_ratio`, koszt) byłyby zawyżone. Osobne wiersze mają tylko odmowy.
W audycie są wyłącznie **nazwy** narzędzi, nigdy argumenty (mogą zawierać dane osobowe).

Dlaczego **502** dla wywołania niedozwolonego: żądanie klienta było poprawne, a nieprawidłowa jest odpowiedź modelu
(dostawcy) — to błąd „po stronie upstream”, nie klienta.

**Strumień (SSE):** nagłówki 200 idą przed treścią, więc wywołań narzędzi w odpowiedzi strumieniowej bramka nie
zablokuje — tylko oznacza (`calls_not_allowed`, `tool_calls_unenforced_stream: true`). Usuwanie narzędzi z żądania
działa także dla strumienia, więc model i tak nie dostaje narzędzi `deny`.

**`approval_required`:** na razie blokada z kodem `tool_call_requires_approval`. Kierowanie takiej odpowiedzi do
kolejki nadzoru człowieka (zatwierdzenie konkretnego wywołania przed przekazaniem aplikacji) to kolejny krok —
dzisiejszy nadzór działa na żądaniach, nie na odpowiedziach modelu.

## Wnioski i akceptacja (maker–checker)

- `POST /agents/{id}/tools/changes` (`tools.manage`) — `{set: [{tool_name, access, decision, note}], remove: [...],
  mode, default, note}`; zapisuje wniosek ze stanem sprzed zmiany. Nic nie zmienia się w ruchu przed akceptacją.
- `POST /tools/changes/{id}/approve` (`tools.approve`) — osoba inna niż autor (organizacja demo z
  `allow_self_approval` wyłącza tę kontrolę, jak w cyklu życia). Akceptacja w jednej transakcji: pozycje, tryb,
  decyzja domyślna, migawka `agents.tool_rules`; bramka hostowana widzi zmianę od razu, bramki lokalne po pobraniu pakietu.
- `POST /tools/changes/{id}/reject` (`tools.approve`), `POST /tools/changes/{id}/cancel` (autor).
- `GET /agents/{id}/tools` — polityka, tryb, oczekujące wnioski i historia, bramki lokalne < 0.4.0.
- `GET /agents/{id}/tools/observed` — narzędzia z ruchu (30 dni: deklaracje, wywołania, ostatnie użycie, czy w polityce)
  i „byłoby zablokowane” (7 dni, z metadanych monitorowania) — podstawa przed przełączeniem na `enforce`.
- `GET /tools/overview` — widok zbiorczy CTO: agenci według trybu, oczekujące wnioski, narzędzia bez przeglądu.

Uprawnienia: `tools.manage` — partner, administrator IT, CTO banku; `tools.approve` — partner, administrator IT,
compliance officer, CTO i CRO banku.

## Panel

- Strona agenta → zakładka **„Narzędzia”**: tryb z wyjaśnieniem, polityka, narzędzia obserwowane z licznikiem
  „byłoby zablokowane”, przycisk „Utwórz politykę z obserwacji” (wniosek ze wszystkimi obserwowanymi narzędziami jako
  `allow`/`read` do przeglądu), formularz wniosku z ostrzeżeniem przy przełączaniu na `enforce`, historia akceptacji.
- **„Uprawnienia narzędzi”** (`/tools`) — widok zbiorczy.
- Symulator polityk: krok „Narzędzia” — co zostałoby usunięte w trybie `enforce`, także dla polityki roboczej
  (`overrides.tool_policy`).
- Strona „Bramki”: przy agentach w `enforce` minimalna wersja bramki lokalnej to 0.4.0.

## Wskaźnik ryzyka

`tools_unreviewed_write_execute` (okno 7 dni, próg 1 / 5): narzędzia wywoływane przez modele bez wpisu w polityce
(dostęp nieznany — mogą zapisywać lub wykonywać) oraz pozycje `write`/`execute` z decyzją `allow` bez akceptacji.
Dodany do katalogu domyślnego i do organizacji z już posianym zestawem (migracja 050).

## Local Gateway ≥ 0.4.0

Pakiet konfiguracji niesie `tool_policy_mode`, `tool_default` i `tool_rules` agenta. Bramka 0.4.0 egzekwuje politykę
tym samym kodem co hostowana; starsze bramki ignorują pola (zachowują się jak `off`). Zdarzenia `tool_not_allowed`
i `tool_call_not_allowed` z bramek lokalnych przyjmuje `/edge/v1`.
