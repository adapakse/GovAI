# Aktualizacja przepisów — wersjonowany katalog wymagań (krok 1h, części 1–3)

Katalog wymagań AI Act jest obiektem wersjonowanym per jurysdykcja (migracja 040). Projekt i decyzje:
dokument planu, zakładka „Aktualizacja przepisów” (19–20.12.2026). Ta część wdraża sekcje 1–2 koncepcji:
źródła prawa z dokumentami, wydania katalogu, reguła widoczności, publikacja z bramką prawną i przeniesieniem
deklaracji. Część 2 (migracja 041, sekcja na końcu) wdraża sekcje 4–5: migawki oceny, różnice per system, zadania naprawcze,
skrzynkę powiadomień i okno zapowiedzi. Część 3 (migracja 042, dwie ostatnie sekcje) wdraża sekcję 3 i „Projekt promptów”:
raport wpływu zmiany, ekstrakcję różnicy katalogu z tekstu aktu (Prompt A) i przemapowanie systemów (Prompt B) — oba za bramką
przeglądu człowieka.

## Model

| Obiekt | Gdzie | Co |
|---|---|---|
| `catalog_releases` | platforma (bez `tenant_id`) | wydanie: `jurisdiction`, `version`, `status` draft → in_review → published → superseded, `prepared_by`, `reviewed_by`, `published_at`, `effective_from`, `source_ids` |
| `ai_act_requirements` (rozszerzenie) | jak dotąd | `release_id`, `source_id`, `jurisdiction`, `requirement_key` (stały klucz między wydaniami, np. `eu.art_9`), `applies_when` JSONB, `effective_from/to`, `change_kind`, `supersedes_id`, `refines_requirement_id` + `relation_kind` (nakładka krajowa), `addressee`, `informative`, `quote` |
| `legal_documents` | platforma | wgrany tekst aktu dla `legal_sources` (plik w bazie albo w Blobie pod `platform/…`, ten sam magazyn co dowody) |
| `system_obligations.needs_revalidation` | organizacja | deklaracja odnosiła się do poprzedniej treści wymagania |

Wydanie zawiera **tylko różnicę** względem poprzedniego (pozycje nowe, zmienione, złagodzone, wycofane,
z przesuniętym terminem, redakcyjne); wymagania niezmienione pozostają z wcześniejszych wydań.
Dotychczasowy katalog = **EU/1.0** (published). **EU/2.0** (AI Act po Digital Omnibus 2026/1744) jest
zaseedowane jako `in_review` z prawdziwymi zmianami (daty zał. III → 2.12.2027, zał. I → 2.8.2028, okres
przejściowy art. 50, nowy zakaz art. 5 od 2.12.2026, zawężenie art. 6, uproszczenia art. 11/63, art. 4a,
pozycje informacyjne art. 57/60a i 75a–77) — pole `quote` do uzupełnienia przez kancelarię przed publikacją.
Katalog PL/1.0 (ustawa z 3.07.2026) przygotowuje kancelaria w panelu: pozycje z `jurisdiction = 'PL'`,
`relation_kind = 'refines'` i `refines_requirement_id` wskazującym wymaganie unijne.

## Reguła widoczności (jedno miejsce: `compliance_repository.list_requirements`)

Organizacja widzi wymaganie, gdy: jest jej własne (bez wydania) **albo** pochodzi z wydania `published` /
`superseded`; jego jurysdykcja to EU **lub** jedna z jurysdykcji organizacji (`tenants.jurisdictions`, ustawiane
przez super-admina — dodatek bezpłatny) albo systemu (`ai_systems.jurisdictions`, przekazywane jawnie przez obowiązki
systemu); `effective_to` nie minęło. Wymaganie z `effective_from` w przyszłości jest widoczne z flagą `upcoming`.
Reguły `applies_when` poza poziomem ryzyka (`high_risk_basis`, `ai_act_role`) ocenia `services/catalog.applies_to_system`
tylko tam, gdzie paszport systemu ma te pola. Pozycje `informative` nie mają deklaracji i nie liczą się jako luki.
Ocena agentów, raporty PDF i panel „Polityki” idą przez tę samą funkcję.

### Profil prawny organizacji (migracja 055)

Część obowiązków zależy od tego, **kim jest organizacja**, a nie od systemu (zgłoszenie kancelarii, memorandum
31.12.2026, sekcje 3.2 i 6). Trzy pola w `tenants` (to nie `tenants.profile` — ten steruje szablonami ról):

| Pole | Wartości | Po co |
|---|---|---|
| `entity_type` | `public_authority` (organ publiczny), `body_governed_by_public_law` (podmiot prawa publicznego), `union_body` (instytucja, organ lub jednostka UE), `private_public_service` (podmiot prywatny świadczący usługi publiczne), `private`; NULL = nieustalony | art. 26 ust. 8 — rejestracja w bazie UE: organy publiczne i instytucje/organy/jednostki UE (art. 49 ust. 3 dodaje osoby działające w ich imieniu); **nie** obejmuje podmiotów prywatnych świadczących usługi publiczne ani banków jako takich. Art. 27 — FRIA: podmioty prawa publicznego i podmioty prywatne świadczące usługi publiczne (organ publiczny traktujemy jako podmiot prawa publicznego). Rozporządzenie nie definiuje „organu publicznego” — przypadki graniczne wymagają oceny indywidualnej (dopisek w panelu). |
| `financial_institution` | bool, domyślnie false | art. 26 ust. 5 i 6 (obowiązki spełniane w ramach prawa usług finansowych) |
| `org_size` | `sme`, `small_mid_cap`, `large`; NULL = nieustalona | złagodzenia art. 11 i 63 dla MŚP i small mid-caps (Omnibus) |

Ustawiają je: super-admin (`PATCH /platform/tenants/{id}`, wpis `tenant.legal_profile` w `platform_audit_log`) i sama
organizacja (`GET/PATCH /organization/profile`, uprawnienie `settings.edit`, funkcja `set_tenant_legal_profile` —
SECURITY DEFINER, bo `tenants` jest dla roli aplikacji tylko do odczytu). Każda zmiana trafia do historii ustawień
organizacji (`app_settings_audit`, klucze `organization.*`). Pole pominięte w PATCH = bez zmian, `null` = wyczyszczenie.

Nowe klucze `applies_when` (walidowane przy dodawaniu pozycji wydania — literówka = 400 `invalid_org_rule`):

```json
{"entity_types": ["public_authority", "union_body"]}                 // np. art. 26 ust. 8
{"entity_types": ["public_authority", "body_governed_by_public_law", "private_public_service"]}   // np. art. 27
{"financial_institution": true}                                        // np. art. 26 ust. 5–6 (wariant dla banków)
{"org_sizes": ["sme", "small_mid_cap"]}                                // np. złagodzenia art. 11 / 63
```

Ocena w jednym miejscu: `services/catalog.applies_to_org` → `True` (dotyczy), `False` (nie dotyczy — wymaganie znika
z listy organizacji, obowiązków systemów, raportów i różnic wydań), `None` (**może dotyczyć** — typ albo wielkość
nieustalone: wymaganie zostaje widoczne z flagą `org_profile_unknown`, w panelu znaczek „może dotyczyć”; fail open jak
dla paszportu). Filtr działa w `compliance_repository.list_requirements`, więc obejmuje wszystkie miejsca, które z niej
korzystają; różnice wydań (`regulatory.item_applies`) i Prompt B dostają profil jawnie. `financial_institution` ma
wartość zawsze (false), więc reguła `financial_institution: true` u organizacji bez flagi daje „nie dotyczy”.

Treść wydań EU/1.0 i EU/2.0 **nie** została zmieniona — reguły dla art. 26 ust. 8 i art. 27 wejdą do katalogu po
odpowiedzi kancelarii (nowe wydanie). Istniejące organizacje mają profil pusty (NULL/false/NULL) — do uzupełnienia
(Worktrips, Gessel na PROD). Demo banku: `private` + instytucja finansowa + `large`.

## Publikacja (`POST /platform/catalog/releases/{id}/publish`, `reviewed_by` wymagane)

Funkcja SQL `publish_catalog_release` (SECURITY DEFINER — jedyna operacja międzyorganizacyjna): poprzednie wydanie
jurysdykcji → `superseded`; pozycje wydania → aktywne; wiersze zastępowane → nieaktywne; deklaracje, powiązania
dowodów i działania przechodzą ze starego wiersza na nowy: `unchanged` / `editorial` / `date_shift` — 1:1 ze
statusami, `changed` / `relaxed` — z walidacją `pending` i `needs_revalidation = true`, `new` — nic (luka),
`withdrawn` — nic. Zapis w `platform_audit_log` (`catalog.release_publish`) z liczbą przeniesionych deklaracji.
Ponowna deklaracja albo walidacja kasuje `needs_revalidation`.

## API

- Platforma (super-admin, `platform_db`, `routers/catalog.py`): `GET/POST /platform/catalog/releases`,
  `GET/PATCH /releases/{id}`, `POST/PATCH/DELETE /releases/{id}/items[/{item_id}]` (tylko draft/in_review),
  `POST /releases/{id}/publish`; `GET/POST/PATCH /platform/catalog/sources[/{id}]`,
  `GET/POST /sources/{id}/documents` (multipart), `GET /documents/{id}/download`;
  `PATCH /platform/tenants/{id}` przyjmuje `jurisdictions`.
- Organizacja: `GET /compliance` zwraca dodatkowo `jurisdiction`, `release_version`, `effective_from/to`,
  `upcoming`, `change_kind`, `addressee`, `informative`; `GET /ai-systems/{id}/obligations` — te same pola
  per pozycja plus `needs_revalidation`, a w `summary`: `upcoming`, `needs_revalidation`, `informative`.

## Panel

`/platform/catalog`: lista wydań per jurysdykcja, szczegół z pozycjami (klucz, rodzaj zmiany, adresat, daty,
cytat), formularze wydania i pozycji, przejście szkic ↔ przegląd, „Opublikuj” z nazwiskiem recenzenta; źródła
prawa z wgrywaniem tekstu aktu i pobieraniem. Organizacje: plakietki wersji wydania, „nadchodzi od…”,
„do ponownej walidacji” i „informacyjne” w Politykach i w obowiązkach systemu; super-admin edytuje listę
jurysdykcji organizacji w panelu organizacji.

## Wdrożenie wydania w organizacjach, różnice i powiadomienia (041, część 2)

Publikacja wydania (część 1) przenosi deklaracje; **wdrożenie** w organizacjach robi zadanie tła w API
(`services/regulatory.py`, pętla co `CATALOG_ROLLOUT_INTERVAL_SECONDS`, domyślnie 300 s; 0 wyłącza; natychmiastowy
przebieg: `POST /platform/catalog/rollouts/run`). Dla każdego opublikowanego wydania i każdej organizacji z jego
jurysdykcją (EU = wszystkie; krajowe = `tenants.jurisdictions`), w kontekście organizacji i jednej transakcji:

1. **Migawka bazowa** — przy pierwszym kontakcie systemu z mechanizmem (także systemu dodanego później) zamrażamy jego ocenę wobec katalogu
   obowiązującego dziś (`compliance_snapshots`: pozycje z deklaracją, walidacją, `needs_revalidation`, `upcoming`;
   ocena ogólna compliant / gaps / upcoming_gaps / unknown).
2. **Okno zapowiedzi** — do `published_at + catalog.announce_days` (ustawienie organizacji, domyślnie 14 dni, 0 = od razu;
   kategoria „compliance” w Ustawieniach) wydanie ma status `announced` i Compliance dostaje tylko zapowiedź.
3. **Wdrożenie** — różnice per system (`compliance_deltas`) liczone deterministycznie z pozycji wydania
   (rodzaj zmiany × czy pozycja dotyczy systemu: jurysdykcja, poziom ryzyka, `applies_when`):
   `new` → **new_gap** + zadanie naprawcze (`remediation_actions`, źródło `gap`, właściciel = właściciel systemu,
   termin = `effective_from` albo dziś + `default_deadline_days`); `changed` → **changed_revalidate** (flagę
   `needs_revalidation` ustawiła publikacja); `relaxed` / `withdrawn` → informacja (luka znika); `date_shift` →
   przesunięcie terminu otwartych zadań; `changed` na art. 6 dla systemu wysokiego ryzyka → **classification_review**
   (tylko propozycja — poziom ryzyka nigdy automatycznie). Potem migawka systemu wobec nowego wydania i status `applied`.
   Wydanie bez zmian (same pozycje `unchanged`, np. EU/1.0) jest oznaczane jako wdrożone bez różnic i powiadomień.

Stan per organizacja: `catalog_release_rollouts` (UNIQUE na wydanie i organizację — idempotentność także przy kilku
replikach; `failed` z treścią błędu, ponowienie w kolejnym przebiegu albo z panelu platformy). Wszystkie zapisy mają
klucze unikalne, więc przebieg można powtarzać bez dublowania różnic, zadań i powiadomień.

**Powiadomienia** (`notifications`, jedno na użytkownika i wydanie, routing po uprawnieniach z 031):

| Odbiorca (uprawnienie) | Treść |
|---|---|
| `compliance.validate` | pełna lista zmian, systemy dotknięte, deklaracje do ponownej walidacji |
| `risk.assess` / `risk.accept` | nowe wymagania krytyczne dla systemów w produkcji, propozycje przeglądu klasyfikacji (tylko gdy występują) |
| `gateways.manage` | zmiany wymagań technicznych (klucze art. 12, 14, 15, 49) |
| właściciel systemu (`owner_user_id`) | jego systemy: nowe deklaracje do złożenia i terminy |
| `decisions.record` | podsumowanie tylko przy luce krytycznej albo propozycji zmiany klasyfikacji |

Użytkownik z kilkoma rolami dostaje jeden, najszerszy wariant. Kanały: skrzynka w panelu (`GET /notifications`,
`/unread-count`, `POST /{id}/read`, `/read-all`; dzwonek w menu) i e-mail przez `mailer.py` w języku odbiorcy
(`users.locale`), tylko gdy SMTP skonfigurowane (`sent_email_at`); treść e-maila zawiera metadane wydania i nazwy
systemów, nigdy treść deklaracji ani dowodów.

**API organizacji:** `GET /compliance/changes` (wydania wdrożone + różnice, filtr `system_id`/`release_id`),
`GET /ai-systems/{id}/compliance/changes` (różnice i migawki systemu). **Platforma:** `GET /platform/catalog/releases/{id}/rollouts`,
`POST .../rollouts/{tenant_id}/retry`, `POST /platform/catalog/rollouts/run` (audyt `catalog.rollout_run`).

**Panel:** „Zmiany przepisów” (`/compliance/changes`, link z widoku Compliance i z menu), sekcja „Zmiany przepisów”
w karcie systemu (ocena), „Powiadomienia” (`/notifications`) z licznikiem nieprzeczytanych w menu, stan wdrożeń per
organizacja przy opublikowanym wydaniu w `/platform/catalog` (z przyciskami „Ponów” i „Uruchom przebieg teraz”).

## Raport wpływu zmiany (042, część 3)

`GET /compliance/changes/releases/{release_id}/report.pdf` (każdy zalogowany użytkownik organizacji; 404, dopóki wydanie nie jest
w organizacji wdrożone) — `services/impact_report.py`. Liczony **wyłącznie z zamrożonych danych wdrożenia**: stan wdrożenia,
migawki oceny przed (ostatnia wcześniejsza migawka systemu) i po (migawka wobec wydania), różnice per system, zadania powiązane
z różnicami. Zawartość: wskaźniki przed/po (odsetek systemów bez luk, luki łącznie, deklaracje do ponownej walidacji),
podsumowanie, źródła prawa wydania, zestawienie zmian wydania (artykuł, rodzaj, adresat, data, cytat), systemy z różnicami,
nowe zadania. Teksty z i18n `regulatory.report.*`. Przycisk „Raport PDF” przy wdrożonym wydaniu na `/compliance/changes`.

Blok `regulatory` (ostatnie wdrożone wydanie: systemy dotknięte, nowe luki, do ponownej walidacji, propozycje przeglądu
klasyfikacji; zapowiedziane wydanie; propozycje modelu do rozpatrzenia) wchodzi do widoków Compliance i Rady
(`workspace_data.build`), do wskaźników migawki pakietu (`regulatory_systems_affected`, `regulatory_new_gaps`,
`regulatory_revalidate`) i do PDF pakietu (sekcja „Zmiany przepisów”) — czyli do pakietów komitetu (CRO-08 / COMP-08).

## Prompty A i B (042, część 3)

Wspólne zasady: oba zwracają JSON według stałego schematu, oba mają zakaz twierdzeń bez cytatu i oba są **propozycją** —
nic nie trafia do katalogu ani do organizacji bez decyzji człowieka. Model: ten sam klient co klasyfikator
(`services/llm_client.anthropic_client`, klucz platformy; organizacja z własnym providerem Anthropic używa swojego), nazwa
z ustawienia `models.classifier_model`. Kod: `services/regulatory_llm.py`, SQL: `repositories/regulatory_llm_repository.py`.

**Tryb zastępczy `LLM_FAKE=1`** (testy izolacji, CI — `.github/workflows/ci.yml` ustawia go w `.env`; produkcja: 0): odpowiedź
modelu jest czytana z wejścia promptu — blok `FAKE_LLM_RESPONSE: … END_FAKE_LLM_RESPONSE` w treści dokumentu (Prompt A; blok jest
usuwany z tekstu przed weryfikacją cytatów) albo w opisie systemu (Prompt B). Bez bloku model zastępczy zwraca pustą listę.
Testy sterują odpowiedzią, a walidacja cytatów, reguł i przeglądu działa na prawdziwym kodzie (`tests/isolation/test_regulatory_llm.py`).

### Prompt A — różnica katalogu (platforma)

`POST /platform/catalog/sources/{source_id}/documents/{doc_id}/extract` `{release_id, base_release_id?}` (super-admin; wydanie
docelowe w szkicu/przeglądzie; baza domyślnie = ostatnie opublikowane wydanie jurysdykcji). Tekst dokumentu (PDF przez `pypdf`,
HTML bez znaczników, tekst wprost) dzielony na artykuły (`Artykuł n` / `Art. n` / `Article n`, fragmenty do 12 000 znaków,
najwyżej 60). Model dostaje poprzednie wydanie (klucz, artykuł, tytuł, ryzyko, adresat, reguły, data, treść) i fragment aktu.

Schemat pozycji: `requirement_key` (null dla nowej), `change_kind` (changed | relaxed | withdrawn | date_shift | new | editorial —
`unchanged` nie jest wypisywane), `article_ref`, `quote`, `addressee`, `applies_when`, `effective_from/to`, `confidence`, `note`,
dla `new` także `requirement_title`, `requirement_text`, `risk_level`.

Kontrola automatyczna (`validate_extraction_item`): cytat musi wystąpić w tekście fragmentu (dopasowanie znakowe po normalizacji
białych znaków, cudzysłowów i myślników, min. 12 znaków), artykuł musi wystąpić w tekście, schemat (rodzaj zmiany, klucz) poprawny,
a zmiana „istniejącego” wymagania musi wskazywać klucz z wydania bazowego. Pozycje odrzucone są liczone (`rejected_no_quote`,
`rejected_schema`), duplikaty (klucz/artykuł × rodzaj) pomijane, błąd modelu dla jednego fragmentu nie zatrzymuje reszty
(`model_errors`). Wynik: `catalog_extractions` + `catalog_extraction_items` (status `proposed`), audyt `catalog.extraction_run`.

Przegląd prawny (`POST /platform/catalog/extractions/{id}/items/{item_id}/review` `{status: accepted|edited|rejected, note, poprawki}`):
przyjęcie (także z poprawkami) tworzy pozycję wydania tym samym mechanizmem co ręczny formularz (klucz z artykułu, `supersedes_id`
dla zmian istniejących, dziedziczenie brakujących pól z zastępowanego wiersza, 409 przy duplikacie klucza); odrzucenie zostawia
ślad z powodem; druga decyzja → 409. Miara jakości: odsetek pozycji przyjętych bez poprawki (w `stats` ekstrakcji i w panelu).
Publikacja wydania bez zmian (bramka z części 1). Panel: sekcja „Ekstrakcja różnicy katalogu” w szczególe wydania
(`components/ExtractionPanel.tsx`): dokument źródła, wydanie bazowe, lista ekstrakcji ze statystykami, pozycje obok cytatu
z przyciskami przyjmij / popraw i przyjmij / odrzuć.

### Prompt B — przemapowanie systemu (organizacja)

Uruchamiane tylko, gdy organizacja włączyła ustawienie `catalog.llm_remap` (kategoria „compliance”, domyślnie wyłączone —
paszport systemu idzie do zasobu modelu platformy, więc włączenie jest świadomą zgodą administratora). Po wdrożeniu wydania
(`process_release_for_tenant`) rollout dostaje `remap_status = pending` (albo `skipped`); kolejkę obsługuje `run_remaps` w tym samym
przebiegu zadania tła, najwyżej `catalog.llm_max_systems` systemów na organizację i przebieg (reszta w kolejnym). Błąd modelu
nie cofa wdrożenia — część deterministyczna z części 2 jest źródłem prawdy; nieudany system dostaje propozycję z `error`
i jest ponawiany.

Wejście: pozycje wydania (różnica), **część deterministyczna** (pozycje, które według `item_applies` dotyczą systemu), paszport
(pola `ai_systems`, klasyfikacja, jurysdykcje, bieżące deklaracje, **tylko metadane** dowodów). Wyjście per pozycja: `applies`
(true | false | unknown) z `reason` cytującym paszport, `declaration_action` (keep | revalidate | new_gap | closed),
`risk_review_suggested` + powód (nigdy nowy poziom ryzyka), `actions` (`owner_role` it | business | compliance, tytuł, termin =
`effective_from`), `confidence`. Scalanie (`enforce_rules`): reguła „dotyczy” jest nienaruszalna (model mówiący „nie dotyczy”
zostaje nadpisany i oznaczony `overridden`), brak pozycji od modelu = `unknown` z pewnością `low`. Wynik: `compliance_remap_suggestions`
(RLS, jedna propozycja na system × wydanie).

Przegląd Compliance (`compliance.validate`): `GET /compliance/remap`, `GET /ai-systems/{id}/compliance/remap`,
`POST /compliance/remap/{id}/apply` `{min_confidence: high (domyślnie, hurtowo) | requirement_keys: [...], note}` — przyjęte pozycje
tworzą zadania naprawcze z działań modelu (źródło `gap`, właściciel = właściciel systemu) i wpis `classification_review` w różnicach
systemu, gdy model sugeruje przegląd; `POST /compliance/remap/{id}/dismiss` `{note}`. Pozostałe pozycje liczą się jako zmienione
przez człowieka (`stats.human_change_rate` — miara jakości promptu). Panel: `components/RemapPanel.tsx` na `/compliance/changes`
(pozycje z pewnością, regułą, nadpisaniem, działaniami; przyjmij wysokie / przyjmij zaznaczone / odrzuć z uwagą);
stan kolejki (`remap_status`) przy wdrożeniach w `/platform/catalog`.
