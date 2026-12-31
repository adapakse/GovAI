# Widoki ról i dane demo banku (krok 1g, migracja 038)

## Widoki ról (`/workspace/{kind}`)

Strona startowa roli — zestaw wskaźników i list liczonych z rejestru systemów, akceptacji, oceny (037), dowodów,
działań, ryzyk i audytu (`api/repositories/workspace_repository.py`). Pięć widoków z propozycji Ricardo:

| Widok | Dla kogo | Uprawnienie otwierające (którekolwiek) | Co pokazuje |
|---|---|---|---|
| `cro` Risk Intelligence | CRO | `risk.assess`, `risk.accept`, `lifecycle.approve_risk` | mapa ryzyk (P×W), najwyższe ryzyka, wnioski przy bramce `risk`, działania, obowiązki systemów |
| `compliance` Regulatory Assurance | compliance | `compliance.validate`, `lifecycle.approve_classification` | deklaracje/walidacje per system, dowody do recenzji i wygasające, wnioski przy bramce `classification`, zaległe przeglądy rejestru |
| `cto` AI Control Centre | CTO / IT | `gateways.manage`, `lifecycle.approve_technical`, `providers.manage`, `agents.gateway_settings` | ruch i blokady z audytu (7 dni), agenci, bramki lokalne (wersja, kontakt), wnioski przy bramce `technical` |
| `ceo` Executive Intelligence | zarząd, Komitet Ryzyka | `risk.accept`, `decisions.record` | wnioski o produkcję, najwyższe ryzyka, działania, obowiązki, koszty 30 dni, decyzje z 90 dni |
| `board` Governance Oversight | rada, audyt wewnętrzny | `board.read`, `internal_audit.read` | wyłącznie agregaty (bez list z nazwiskami i treścią) + decyzje z 90 dni |

Dostęp wynika z uprawnień, nie z nazwy roli — partner kancelarii z kompletem uprawnień widzi cztery widoki
(bez rady) i przełącza się między nimi w menu „Widoki ról" (decyzja 18.12: jedna osoba, wiele ról, przełączanie
do testów). `GET /auth/me` zwraca `roles` (kody z `user_roles`) i `workspaces` (dostępne widoki);
`GET /workspace` → `{available: [...]}`. Panel: `frontend/app/workspace/[kind]/page.tsx`, namespace i18n `workspace`.

Kworum bramek akceptacji (decyzja 21.12): jedna decyzja członka wystarcza (`min_approvals = 1` w szablonie),
organizacja podnosi próg w `PUT /ai-systems/lifecycle/templates/{risk}/{stage}`.

## Profil organizacji i dane demo banku (super-admin)

`PATCH /platform/tenants/{id}` przyjmuje `profile` (`law_firm` | `bank` | `enterprise`) i `is_demo`. Zmiana profilu
dopisuje role szablonu (trigger 031) i **przebudowuje szablony bramek akceptacji** (trigger 038; wnioski niosą
migawkę bramek, więc stare wnioski nie tracą kontekstu).

`POST /platform/tenants/{id}/demo/bank` — posiew zestawu „Meridian Bank" (scenariusz Ricardo przyjęty 21.12) w
organizacji demonstracyjnej o profilu bank; `DELETE` usuwa posiane obiekty (`tenants.demo_dataset = 'bank'`):

- 9 kont ról bankowych (`@meridian-bank.example`: właściciel biznesowy, CTO, compliance, CRO, CEO, Komitet Ryzyka,
  rada, audyt wewnętrzny, Finanse) — hasła generowane przy posiewie i zwracane **tylko w odpowiedzi** (panel pokazuje je raz);
- 5 systemów AI z agentami: ocena zdolności kredytowej (wysokie, produkcja), asystent obsługi klienta (ograniczone,
  produkcja), Copilot pracowniczy (minimalne, pilot), wykrywanie nadużyć (wysokie, w ocenie — wniosek o pilota
  z zatwierdzoną bramką klasyfikacji), autonomiczny agent back-office (ograniczone, zgłoszony);
- deklaracje obowiązków (część zwalidowana), 3 dowody (jeden do recenzji, jeden wygasający), 4 działania (jedno po
  terminie, jedno zamknięte), 6 ryzyk (jedno zaakceptowane przez CEO); organizacja z egzekwowaniem etapów
  i `allow_self_approval` (demo).

Agenci demo nie mają ruchu przez bramkę (brak klucza API i dostawcy) — pulpit operacyjny i dziennik są puste;
pakiety demo ruchu z LGW to osobny zestaw (instrukcja użytkownika).

## Złożone klucze obce — reguła

`ON DELETE SET NULL` na kluczu złożonym `(tenant_id, x_id)` zeruje **obie** kolumny, więc usunięcie obiektu
nadrzędnego próbowało wyzerować `tenant_id` (NOT NULL) — błąd ujawniony przez posiew demo (właściciel systemu).
Migracja 038 poprawia FK z 032 i 037 na `ON DELETE SET NULL (x_id)` (PostgreSQL ≥ 15). Każdy nowy złożony FK
z `SET NULL` musi wskazywać listę kolumn.

## Migawki pakietów (039)

Migawka to zamrożony stan widoku roli z datą: pełne dane widoku (`payload` — dokładnie to, co rola widzi
na ekranie, liczone tą samą funkcją `services/workspace_data.build`), płaskie wskaźniki (`kpis`) i różnica
względem poprzedniej migawki tego samego rodzaju (`diff`: poprzednio / teraz / zmiana, `previous_id`).
Służy komitetom i radzie jako materiał na posiedzenie i jako dowód „co wiedzieliśmy w dniu X” — dlatego tabela
`snapshots` jest **tylko dopisywana** (rola aplikacji nie ma UPDATE ani DELETE), a PDF jest liczony z zapisanego
payloadu, nie ze stanu bieżącego.

| Wywołanie | Kto |
|---|---|
| `GET /workspace/{kind}/snapshots` — lista (bez payloadu) + `can_create` | kto otwiera widok **albo** sporządza pakiet |
| `POST /workspace/{kind}/snapshots` `{title?, period_days?}` | kto otwiera widok; dla `board` — `decisions.record`, `compliance.validate` lub `risk.accept` (rada czyta, nie sporządza) |
| `GET /workspace/{kind}/snapshots/{id}` — pełna migawka | jak lista |
| `GET /workspace/{kind}/snapshots/{id}/pdf` — pakiet PDF (`services/snapshot_pdf.py`, i18n `snapshots.*`) | jak lista |

W panelu: nagłówek widoku ma pole tytułu i przycisk „Zapisz migawkę”; na dole widoku panel „Migawki pakietu”
z datą, autorem, liczbą zmienionych wskaźników i przyciskiem PDF. Pakiet rady zawiera wyłącznie agregaty
(bez nazwisk i treści działań), tak jak sam widok rady.

## Wartość biznesowa w widokach zarządu i rady (054)

Widok `ceo` ma blok `value`: wartość netto rocznie ze zwalidowanych przypadków, zrealizowane korzyści, systemy bez
uzasadnienia, liczby rekomendacji (przyspiesz / kontroluj / oceń ponownie / zatrzymaj) i systemy z wysoką wartością
zablokowaną limitem ryzyka; lista systemów z rekomendacją. Widok `board` — te same sumy bez nazw systemów. Posiew
banku dodaje przypadki wartości, kwartały i jednostki organizacyjne. Szczegóły: `docs/business-value.md`.

## Ład w widokach rady i zarządu (047)

Widoki `board` i `ceo` mają blok `governance`: pytania rady z odpowiedziami i statusem, opinie niezależne ze
stanowiskiem (zgoda / z zastrzeżeniami / sprzeciw), rejestr decyzji, otwarte zobowiązania z terminami, a w widoku
rady także komitety z datą ostatniego pakietu. W widoku rady pod wskaźnikami jest „Zadaj pytanie” z tematem karty
(pytanie trafia do zarządu). Migawki obu widoków niosą ten blok, a PDF ma sekcję „Ład” z dopiskiem, że rejestr
decyzji nie zastępuje uchwał organów.

Pakiety komitetów to migawki `kind = committee` z `committee_id` — porównanie z poprzednim pakietem tego samego
komitetu. Szczegóły: `docs/committees-threads.md`.
