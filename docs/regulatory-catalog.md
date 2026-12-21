# Aktualizacja przepisów — wersjonowany katalog wymagań (krok 1h, część 1)

Katalog wymagań AI Act jest obiektem wersjonowanym per jurysdykcja (migracja 040). Projekt i decyzje:
dokument planu, zakładka „Aktualizacja przepisów” (19–20.12.2026). Ta część wdraża sekcje 1–2 koncepcji:
źródła prawa z dokumentami, wydania katalogu, reguła widoczności, publikacja z bramką prawną i przeniesieniem
deklaracji. Migawki różnic per system, powiadomienia według ról, raport wpływu i ekstrakcja LLM (prompty A/B)
to kolejne PR-y kroku 1h.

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
