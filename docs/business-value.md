# Wartość biznesowa systemów AI (migracja 054)

Plan Ricardo: **CEO-02** (uzasadnienie biznesowe z walidacją Finansów), **CEO-03** (portfel: przyspiesz /
kontroluj / oceń ponownie / zatrzymaj), wskaźniki zarządu (**CEO-01**) i minimalnie **CEO-06** (grupowanie po
jednostkach organizacyjnych). Zasada przewodnia: **limity ryzyka wygrywają z wartością**.

## Model danych

| Tabela | Co |
|---|---|
| `value_cases` | uzasadnienie systemu AI, wersjonowane: `draft → submitted → validated \| rejected`. Zmiana zwalidowanego tworzy nową wersję (draft); zwalidowana obowiązuje do walidacji nowej. Horyzont 1–10 lat. |
| `value_benefit_lines` | korzyści roczne: `cash_savings`, `released_capacity` (opcjonalnie godziny rocznie), `additional_revenue`, `avoided_losses` |
| `value_cost_lines` | koszty: `licences`, `development`, `run_and_support`, `staff`, `infrastructure`, `other`; `one_off` albo `annual` |
| `value_actuals` | wyniki rzeczywiste per kwartał (`RRRR-Qn`), **osobno od szacunków**; każdy kwartał walidują Finanse, zwalidowany jest zamknięty |

Wszystkie tabele z `tenant_id`, RLS (`tenant_isolation`) i złożonym FK do `ai_systems` (`ON DELETE CASCADE` —
usunięcie systemu usuwa jego wartość). Jednostki organizacyjne to istniejące `org_units` (031) i
`ai_systems.org_unit_id`.

## Wskaźniki

W walucie organizacji (`value.currency`, domyślnie EUR):

- koszt roczny = koszty roczne + koszty jednorazowe / horyzont;
- wartość netto rocznie = korzyści − koszt roczny; ROI = netto / koszt roczny;
- zwrot (miesiące) = koszty jednorazowe / ((korzyści − koszty roczne) / 12);
- **koszt użycia modeli** z `audit_log.cost_eur` (90 dni × 365/90, przeliczony `value.eur_rate`) jest
  **informacyjny** — pokazany obok, nie wchodzi do zwalidowanych liczb; użytkownik go nie wpisuje.

## Walidacja (zasada dwóch osób)

Składa `value.manage` (szablony: partner kancelarii; bank — właściciel biznesowy), waliduje `value.validate`
(partner; bank — nowa rola **Finanse / kontroling** `finance`). Walidujący musi być inną osobą niż składający
(przypadek) albo zapisujący (kwartał) — chyba że organizacja demo ma `allow_self_approval`. Odrzucenie wymaga
uzasadnienia. Powiadomienia: `value.submitted` / `value.actual_submitted` dla walidujących, `value.decided` dla
składającego (e-mail `subject/body_value*`).

## Portfel i rekomendacja

Wysokie ryzyko systemu = otwarte ryzyko (poza `closed` i `accepted`) z wynikiem ≥ `value.risk_score_limit`
(domyślnie 15), otwarty incydent krytyczny albo otwarte krytyczne naruszenie KRI zakresu systemu lub jego agenta.
Wysoka wartość = zwalidowany przypadek z ROI ≥ `value.high_roi_pct` (domyślnie 100%).

| | ryzyko w limicie | ryzyko ponad limit |
|---|---|---|
| **wysoka wartość** | przyspiesz (`accelerate`) | kontroluj (`control`, flaga `risk_override`) |
| **niska / nieznana wartość** | oceń ponownie (`reassess`) | zatrzymaj (`stop`) |

System bez zwalidowanego przypadku ma wartość nieznaną. Odstępstwo od rekomendacji to **decyzja zarządu w
rejestrze decyzji** (047) powiązana z systemem — portfel pokazuje ostatnią; liczby się nie zmieniają.

## API

| Metoda | Ścieżka | Uprawnienie |
|---|---|---|
| GET | `/ai-systems/{id}/value` | odczyt wartości* |
| PUT | `/ai-systems/{id}/value` | `value.manage` (opcjonalnie `org_unit_id` + `set_org_unit`) |
| POST | `/ai-systems/{id}/value/submit` | `value.manage` |
| DELETE | `/ai-systems/{id}/value/draft` | `value.manage` |
| POST | `/ai-systems/{id}/value/actuals` | `value.manage` |
| POST | `/value/cases/{id}/decision`, `/value/actuals/{id}/decision` | `value.validate` |
| GET | `/value/validations` | `value.validate` albo `value.manage` |
| GET | `/value/portfolio` | odczyt wartości* |
| GET / POST | `/value/org-units` | odczyt* / `value.manage` |

\* odczyt: `value.manage`, `value.validate`, `decisions.record`, `risk.accept`, `risk.assess`, `internal_audit.read`.

## Widoki i pakiety

- Karta systemu AI: panel „Wartość biznesowa” (wersje, edycja, złożenie, walidacja, kwartały).
- Strona `/value`: wskaźniki, macierz portfela, tabela systemów z ostatnią decyzją, jednostki, kolejka walidacji.
- Widok **Zarządu**: blok `value` z listą systemów i rekomendacją, karta „Wartość netto AI rocznie”.
- Widok **Rady**: blok `value` tylko z sumami (bez nazw systemów).
- Migawki: wskaźniki `value_annual_net`, `value_realised_benefit`, `value_systems_without_case`,
  `value_risk_overrides`; PDF ma sekcję „Wartość biznesowa” z dopiskiem o limitach ryzyka.

## Ustawienia (organizacja może zmienić)

`value.currency`, `value.eur_rate`, `value.high_roi_pct`, `value.risk_score_limit` — kategoria „Wartość
biznesowa” w Parametrach.

## Demo banku

Konto `tomasz.kaminski@meridian-bank.example` (Finanse). Ocena kredytowa: 240 tys. korzyści rocznie, zwalidowana,
ale ryzyko 15 pkt i incydent krytyczny → „kontroluj”; dwa kwartały wyników (jeden zwalidowany, jeden czeka).
Asystent klienta: zwalidowany → „przyspiesz”. Wykrywanie nadużyć: szkic. Copilot i back-office bez przypadku.
Jednostki: Bankowość detaliczna, Operacje i IT, Bezpieczeństwo.
