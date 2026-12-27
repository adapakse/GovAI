# Incydenty i wskaźniki ryzyka (KRI) — etap 2a „Dojrzałość kontroli”

Migracja `044_incidents_kri.sql`. Makiety Ricardo: CRO-04 *Risk appetite* (KRI z progami, naruszenia, trendy),
CRO-05 *Incident centre* (waga, skutek, przyczyna, eskalacja, dowód zamknięcia), CTO-06 *Security centre* (triaż alertów),
CTO-07 *Emergency controls* (containment), BOARD-03 (istotne incydenty w pakiecie rady).

## Incydenty

| Pole | Znaczenie |
|---|---|
| `number` / `seq` | numer w organizacji `INC-0001` (UNIQUE `(tenant_id, seq)`, nadawany w INSERT) |
| `severity` | `critical` / `major` / `minor` |
| `kind` | `security`, `pii`, `availability`, `compliance`, `model_behaviour`, `cost`, `other` |
| `status` | `open` → `investigating` → `contained` → `closed`; z każdego stanu otwartego także `rejected` |
| `system_id`, `agent_id` | opcjonalne powiązania (złożone FK `ON DELETE SET NULL (kolumna)`) |
| `source` / `source_ref` | `manual`, `kri_breach` (id naruszenia), `oversight`, `gateway_event` |
| `impact`, `affected_count`, `root_cause` | skutek, liczba dotkniętych, przyczyna źródłowa |
| `escalated_to` | `cro` albo `ceo` + data i kto eskalował |
| `closure_note`, `closure_evidence_id` | zamknięcie; dowód z biblioteki dowodów (`evidence`, aktualny, z systemu incydentu) |
| `contained_agent_id` | agent zawieszony z poziomu incydentu (do odwieszenia z tego samego miejsca) |

Historia w `incident_events` (`created`, `status`, `escalated`, `contained`, `released`, `updated`, `action`, `note`)
z użytkownikiem i notatką — to oś zdarzeń na karcie incydentu. Działania naprawcze (`remediation_actions.incident_id`,
`source = 'incident'`) powstają z incydentu i wymagają systemu AI.

**Reguły (`services/incidents.py`):**
- przejścia tylko ze słownika `TRANSITIONS`; po `closed`/`rejected` incydent jest niezmienny (PATCH → 409);
- zamknięcie `critical`/`major` wymaga `closure_evidence_id` (422 bez, 404 gdy dowód nie istnieje / należy do innego systemu);
- **maker–checker**: `critical` zamyka ktoś inny niż właściciel i zgłaszający (403); `tenants.allow_self_approval`
  (organizacja demo) wyłącza tę kontrolę — ta sama reguła co w cyklu życia;
- **containment**: `POST /incidents/{id}/contain {agent_id}` zawiesza agenta istniejącym mechanizmem (`agents.status =
  suspended`, bramka odrzuca ruch natychmiast), status incydentu → `contained`; `POST …/release` przywraca `active`;
- eskalacja `POST …/escalate {to: cro|ceo}` → powiadomienie dla `risk.assess` (CRO) albo `decisions.record` (zarząd).

**Uprawnienia** (migracja 044 rozszerza szablony ról; `seed_tenant_roles` dopisuje je istniejącym organizacjom):

| Uprawnienie | Kto (law_firm / bank) | Co |
|---|---|---|
| `incidents.manage` | partner, it_admin, compliance_officer / cto, compliance, cro | zgłaszanie, edycja, przejścia poza zamknięciem, eskalacja, containment, działania |
| `incidents.close` | partner, compliance_officer / cto, compliance, cro, ceo | `closed` / `rejected` |
| odczyt | `READ_PERMISSIONS` = zarządzający + `risk.assess`, `risk.accept`, `compliance.validate`, `gateways.manage`, `decisions.record`, `internal_audit.read`, `lifecycle.approve_technical` | lista, karta, oś zdarzeń |
| `kri.manage` | partner / cro | progi, własne KRI, wyłączanie |

**Powiadomienia** (tabela `notifications`, e-mail przez `mailer.py`): nowy incydent → `compliance.validate` zawsze,
`risk.assess` przy `major`/`critical`, `decisions.record` przy `critical`, `gateways.manage` dla rodzajów technicznych
(`security`, `availability`, `cost`, `model_behaviour`); eskalacja → rola docelowa. Jedno powiadomienie na użytkownika.

## KRI — wskaźniki ryzyka z progami

`kris`: kod + nazwa + kategoria (`technical` / `compliance` / `risk`) + zakres (`tenant` / `system` / `agent` z `scope_id`)
+ okno (`1h` / `24h` / `7d` / `30d`) + kierunek (`above` / `below`) + progi `warn_threshold` / `critical_threshold`
+ detektor anomalii (`anomaly_factor` k, `anomaly_windows` N) + `auto_incident` + `enabled`. Historia w `kri_values`,
naruszenia w `kri_breaches` (`kind` = `threshold` albo `anomaly`, `level`, `status` `open` → `acknowledged` → `resolved`,
`peak_value`, `incident_id`).

**Domyślny zestaw** (sieje pierwszy przebieg zadania tła, `is_default`, nie do usunięcia — tylko wyłączenie):

| Kod | Źródło | Okno | Ostrzeżenie / krytyczny | Auto-incydent |
|---|---|---|---|---|
| `blocked_ratio` (%) | `audit_log.policy_result = blocked` / wszystkie | 24h | 5 / 15 | tak (`security`) |
| `pii_detections` | suma `audit_log.pii_count` | 24h | 20 / 100 | tak (`pii`) |
| `cost_eur` | suma `audit_log.cost_eur` | 24h | 50 / 200 | nie |
| `error_ratio` (%) | `llm_error` / wszystkie | 24h | 5 / 20 | tak (`availability`) |
| `oversight_pending_age_h` | najstarsza sprawa `oversight_queue.pending` | — | 24 / 72 | nie |
| `actions_overdue` | `remediation_actions` po terminie | — | 1 / 5 | nie |
| `evidence_expired` | `evidence` aktualne po `valid_until` | — | 1 / 3 | nie |
| `high_risk_without_validation` | systemy wysokiego ryzyka w pilocie/produkcji z obowiązkiem bez walidacji | — | 1 / 2 | nie |

**Zadanie tła** (`services/kri.py`, `KRI_INTERVAL_SECONDS`, domyślnie 300; `POST /platform/kris/run` dla platformy i testów):
dla każdej aktywnej organizacji w jej kontekście: (1) seed domyślnych KRI, (2) wartość każdego włączonego wskaźnika
(`kri_repository.compute`), (3) status wobec progów, (4) **anomalia**: wartość > k × mediana z N poprzednich wartości
(domyślnie 3 × mediana z 7; tylko wskaźniki techniczne mają ją włączoną) — osobne naruszenie `kind = anomaly`,
(5) otwarcie / podbicie (`peak_value`, eskalacja warn → critical) / zamknięcie naruszeń, (6) powiadomienia: `risk.assess`
→ wszystkie nowe naruszenia, `gateways.manage` → techniczne, `decisions.record` → tylko `critical`; **jedno powiadomienie
na użytkownika i przebieg** (`object_type = kri_run`), (7) `auto_incident`: naruszenie `critical` → incydent
`source = kri_breach`, bez duplikatu, dopóki naruszenie trwa (`find_open_by_source`). Błąd jednej organizacji lub jednego
wskaźnika nie zatrzymuje pozostałych.

Triaż naruszenia: `acknowledge` → `resolve`; `POST /kris/breaches/{id}/incident` zakłada incydent ręcznie (409, gdy już trwa).

## Widoki ról i pakiety

`workspace_data.build` dodaje bloki `incidents` (otwarte wg wagi, krytyczne bez właściciela, średni czas zamknięcia 90 dni,
eskalowane, top 5) i `kris` (włączone, krytyczne, ostrzeżenia, naruszenia otwarte / 30 dni, lista poza normą):
CRO — oba w całości; CTO — incydenty techniczne + KRI techniczne; Compliance — incydenty `compliance` / `pii` + KRI
`compliance`; Zarząd — krytyczne + KRI krytyczne; Rada — tylko agregaty (incydenty istotne = `critical`/`major` w okresie,
naruszenia apetytu). Wskaźniki trafiają do migawek pakietów (`incidents_open`, `incidents_critical`, `incidents_material`,
`kri_breaches_open`, `kri_critical`) i do PDF pakietu (sekcje „Incydenty” i „Wskaźniki ryzyka poza normą”).

## Panel

`/incidents` (lista z filtrami, zgłoszenie), `/incidents/{id}` (karta: oś zdarzeń, zmiana statusu z dowodem zamknięcia,
eskalacja, containment z potwierdzeniem, działania), `/kris` („Apetyt na ryzyko” dla CRO i „Security centre” dla CTO to
jedna strona z filtrem kategorii: tabela z wartością, progami, statusem i miniaturą trendu; naruszenia do triażu;
własne KRI), sekcja „Incydenty” na karcie systemu AI, karty i panele w widokach ról, powiadomienia w skrzynce i dzwonku.
Dane demo banku Meridian: incydent zamknięty z dowodem (PII w promptach asystenta), incydent krytyczny w analizie
(sprawiedliwość modelu kredytowego, eskalowany) i otwarte naruszenie `blocked_ratio`; reset demo je usuwa.

Instrukcja użytkownika: do uzupełnienia po zakończeniu etapu 2 (odnotowane w HANDOFF).
