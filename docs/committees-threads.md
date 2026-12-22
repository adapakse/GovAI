# Ład: wątki opinii i pytań, decyzje, zobowiązania, komitety (etap 2c, migracja 047)

Plan przebudowy (propozycja Ricardo): „Opinie i pytania” (CRO-02, BOARD-01/04/05), „Centrum decyzji” (CEO-04),
„Zarząd i rada” (BOARD-01–07). Rada ma dostęp tylko do odczytu, plus pytania i zobowiązania; formalne uchwały
zostają poza GOVai.

## Wątki przy obiektach

Wątek (`threads`) wisi przy dowolnym obiekcie organizacji: `ai_system`, `risk`, `incident`, `obligation`, `evidence`,
`lifecycle_request`, `snapshot`, `kri_breach`, `remediation_action`, `decision`, `committee`. Obowiązek ma identyfikator
(`obligation_id` w `GET /ai-systems/{id}/obligations`) dopiero po deklaracji — wcześniej panel nie pokazuje przy nim wątków. API sprawdza, że obiekt
istnieje w organizacji użytkownika (RLS), i zapisuje system, którego dotyczy (filtr mandatu komitetu).

| Rodzaj | Kto zakłada | Uwagi |
|---|---|---|
| `comment`, `challenge` | `threads.post` | zastrzeżenie = CRO-02 „Challenge assessment” |
| `question` | `threads.post`; rada — `board.question` | pytanie osoby z `board.question` bez `threads.post` = **pytanie rady** (`is_board_question`), adresat domyślnie zarząd (`decisions.record`) |
| `independent_opinion` | `threads.independent_opinion` (audyt wewnętrzny, compliance, CRO) | stanowisko `concur` / `qualified` / `dissent`; **nie zmienia** oceny obiektu — wyświetla się obok |

Adresat: uprawnienie (`addressed_to`, np. `decisions.record` = zarząd, `risk.assess` = CRO), konkretny użytkownik
albo komitet. Termin (`due_date`) — po terminie adresaci dostają przypomnienie raz.

**Niezmienność.** Posty (`thread_posts`) są tylko dopisywane: rola aplikacji nie ma UPDATE ani DELETE; poprawka to
nowy post. Każdy post zapisuje uprawnienie, w którym autor pisał (`author_role_snapshot`), jak decyzja w cyklu
życia. Wątku nie da się usunąć (trigger); wyjątek to jawny reset danych demo (`app.audit_purge`, jak `audit_log`).

**Status.** `open` → `answered` (odpowiedź kogoś innego niż autor) → `closed`. Zamyka autor albo adresat; pytanie
rady zamyka wyłącznie rada (`board.question`) i dopiero po odpowiedzi.

**Rada tylko czyta.** Rola rady ma `board.read` i `board.question`. Każdy zapis poza pytaniami (decyzje, ryzyka,
incydenty, komitety, komentarze) zwraca 403 — sprawdzają to testy izolacji.

## Rejestr decyzji i zobowiązania

`decisions` — decyzje zarządcze poza cyklem życia systemów: tytuł, kontekst, rekomendacja, alternatywy, organ
(`management` / `risk_committee` / `board` / `audit_committee`), data, wynik (`approved` / `rejected` / `deferred`),
uzasadnienie, powiązane obiekty, źródło (wątek, incydent, wydanie katalogu, naruszenie KRI). Zapisuje
`decisions.record`. Decyzji nie da się edytować: korekta to nowa decyzja z `supersedes_id` (stara zostaje
w rejestrze jako „zastąpiona”; drugiej korekty tej samej decyzji API nie przyjmie). Widok „Decyzje” pokazuje
obok decyzje z cyklu życia (`approval_requests`) — z tej samej bazy, bez kopiowania.

> Rejestr decyzji w GOVai nie zastępuje uchwał organów; formalne uchwały pozostają w dokumentacji spółki.
> (Dopisek w panelu, w widoku komitetu i w PDF każdego pakietu z blokiem ładu.)

`commitments` — zobowiązania z decyzji albo z wątku (np. odpowiedź zarządu na pytanie rady): właściciel, termin,
status `open` / `in_progress` / `done` / `cancelled`, dowód i notatka przy zamknięciu, powiązane działanie naprawcze.
Tworzy `decisions.record` albo `remediation.manage`; status zmienia właściciel albo `decisions.record`.
Zaległe zobowiązania liczy KRI `commitments_overdue` (katalog domyślny, próg 1 / 3). Migracja 047 uzupełnia go — razem
z `providers_without_failover` z 045, któremu tego zabrakło — organizacjom z już posianym zestawem; nazwy domyślnych KRI
zapisują się w języku domyślnym organizacji (wcześniej zawsze po polsku).

## Komitety

`committees`: nazwa, mandat (`risk`, `audit`, `ai_ethics`, `board`, `custom`), członkowie, przewodniczący,
częstotliwość, bloki widoku (`risks`, `incidents`, `kris`, `obligations`, `evidence`, `actions`, `regulatory`,
`gateway`, `decisions`, `opinions`) i filtr systemów (`all` / `high_risk`). Domyślne komitety posiewa baza przy
utworzeniu organizacji i zmianie profilu: bank — Komitet Ryzyka, Komitet Audytu, Rada Nadzorcza; kancelaria —
Zarząd kancelarii. Konfiguracja: `committees.manage` (partner, CEO, administrator organizacji banku).
Nazwy i częstotliwość domyślnych komitetów zapisuje się w języku domyślnym organizacji (`tenant_default_locale`:
ustawienie organizacji → ustawienie platformy → pl; słownik w migracji odpowiada `committee_defaults` w API i18n ×11).
Zmiana profilu przemianowuje komitety domyślne, których nazwy nikt nie zmienił (np. „Zarząd kancelarii” → „Rada Nadzorcza”).

Komitet widzi członek, przewodniczący albo osoba z `board.read`, `decisions.record` lub `committees.manage`.
Członek bez innych uprawnień widzi tylko swoje komitety (bez widoków ról).

**Widok komitetu** (`GET /committees/{id}/view`): bloki mandatu z tych samych zapytań co widoki ról; filtr
„tylko wysokie ryzyko” zawęża listy z `system_id` (agregaty liczbowe zostają dla organizacji) + pytania i wątki
adresowane do komitetu, decyzje organu komitetu, zobowiązania.

**Pakiet komitetu** = migawka (039) z `kind = 'committee'` i `committee_id`: zamrożony widok komitetu, wskaźniki,
różnica od **poprzedniego pakietu tego komitetu** (nie od pakietów innych komitetów), PDF z sekcjami „Pytania
i odpowiedzi”, „Opinie niezależne”, „Rejestr decyzji”, „Zobowiązania” i dopiskiem o uchwałach. Sporządza
przewodniczący albo osoba z `decisions.record` / `compliance.validate` / `risk.accept` / `committees.manage`.

## Widok rady (BOARD-01–07) i zarządu

Widok `board` dostał blok `governance`: pytania rady z ostatnią odpowiedzią i statusem, opinie niezależne
ze stanowiskiem, rejestr decyzji, otwarte zobowiązania z terminami, komitety z datą ostatniego pakietu.
Nadal bez list operacyjnych — widoczni są tylko autorzy pytań i opinii oraz właściciele zobowiązań (celowo).
Pod wskaźnikami rada ma „Zadaj pytanie” z tematem karty; pytanie wisi przy komitecie o mandacie rady i trafia
do zarządu. Widok `ceo` ma ten sam blok (pytania do zarządu, decyzje, zobowiązania).

KPI migawek: `board_questions_open`, `opinions_dissent`, `governance_decisions`, `commitments_open`,
`commitments_overdue`.

## Powiadomienia

Tabela `notifications` + e-mail w języku odbiorcy (wysyłka w pętli KRI, która od 047 wysyła zaległe e-maile
w każdym przebiegu — także z incydentów zgłaszanych w panelu):

| Zdarzenie | Odbiorcy | Rodzaj |
|---|---|---|
| nowy wątek | adresaci (uprawnienie, osoba, członkowie komitetu) | `thread.new` |
| odpowiedź | autor wątku i uczestnicy | `thread.reply` (raz na post) |
| termin minął | adresaci — raz na wątek | `thread.due` |
| zobowiązanie po terminie | właściciel i `decisions.record` — raz | `commitment.overdue` |

Przypomnienia liczy pętla KRI (`services.governance.remind_due`, `KRI_INTERVAL_SECONDS`) — bez osobnego zadania tła.

## API

| Ścieżka | Opis |
|---|---|
| `GET/POST /threads`, `GET /threads/mine`, `GET /threads/{id}`, `POST /threads/{id}/posts`, `POST /threads/{id}/close` | wątki |
| `GET/POST /decisions`, `GET /decisions/{id}` | rejestr decyzji (+ decyzje cyklu życia w `lifecycle`) |
| `GET/POST /commitments`, `PATCH /commitments/{id}` | zobowiązania |
| `GET/POST /committees`, `PATCH/DELETE /committees/{id}`, `GET /committees/{id}/view` | komitety |
| `GET/POST /committees/{id}/snapshots`, `GET …/{sid}`, `GET …/{sid}/pdf` | pakiety komitetu |

Testy: `tests/isolation/test_committees_threads.py`, `test_rls.py` (INSERT z cudzym `tenant_id` dla nowych tabel).
